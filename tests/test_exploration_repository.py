"""SQLite repository: restart, branching, retries, rollback and isolation."""
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from exploration.errors import (Conflict, InvalidParent, NotFound, SchemaVersionError,
                                SourceChanged, SourceMissing, StaleRevision)
from exploration.fingerprint import file_fingerprint
from exploration.models import (Analysis, ColumnOperand, ColumnSchema, DatasetState,
                                ExecutedQuery, FieldRef, Filter, Metric, ResultColumn,
                                ResultReference, StateTransition, TableSchema,
                                VisualizationRef)
from exploration.repository import SqliteExplorationRepository

ROOT = Path(__file__).resolve().parents[1]
COUNTRY = FieldRef(table="data", column="country")


def dataset(fingerprint="abc"):
    return DatasetState(dataset_id="d1", source_fingerprint=fingerprint, tables=(
        TableSchema(name="data", columns=(ColumnSchema(name="country", type="string"),)),))


def analysis(analysis_id, parent=None, country=None, session="s1", fingerprint="abc"):
    filters = (Filter(field=COUNTRY, op="eq", value=country),) if country else ()
    return Analysis(
        analysis_id=analysis_id, session_id=session, dataset_id="d1", dataset_version=1,
        parent_id=parent, filters=filters,
        metrics=(Metric(id="m", name="Rows", kind="count", grain="row",
                        expression=ColumnOperand(field=COUNTRY)),),
        query=ExecutedQuery(sql="SELECT 1"),
        result=ResultReference(
            result_id=f"r-{analysis_id}", dataset_id="d1", dataset_version=1,
            source_fingerprint=fingerprint, query_hash="h", checksum="c", row_count=1,
            columns=(ResultColumn(name="n", type="integer"),)),
        visualization=VisualizationRef(type="kpi"))


def add(repo, item, request_id=None, revision=None):
    if revision is None:
        revision = repo.get_session(item.session_id).revision
    return repo.add_analysis(
        item.session_id, item, "Rows", request_id=request_id or f"req-{item.analysis_id}",
        expected_revision=revision)


@pytest.fixture
def path(tmp_path):
    return tmp_path / "exploration.db"


@pytest.fixture
def repo(path):
    repo = SqliteExplorationRepository(path)
    repo.create_session("s1", dataset())
    add(repo, analysis("a1"))
    return repo


def test_restart_recovers_branches_saved_set_and_selection(path):
    script = """
import sys
sys.path.insert(0, 'tests')
from test_exploration_repository import *
repo = SqliteExplorationRepository(sys.argv[1])
repo.create_session("s1", dataset())
add(repo, analysis("a1"))
add(repo, analysis("uk", "a1", "UK"))
add(repo, analysis("de", "a1", "DE"))
repo.pin("s1", "uk")
repo.rename("s1", "de", "Germany")
repo.select("s1", "uk", expected_revision=3)
"""
    subprocess.run([sys.executable, "-c", script, str(path)], cwd=ROOT, check=True)

    session = SqliteExplorationRepository(path).get_session("s1")

    assert [(a.analysis_id, a.parent_id) for a in session.analyses] == [
        ("a1", None), ("uk", "a1"), ("de", "a1")]
    assert session.analyses[2].filters[0].value == "DE"
    assert session.analyses[2].result.result_id == "r-de"
    assert [k for k, m in session.meta.items() if m.saved] == ["uk"]
    assert session.meta["de"].title == "Germany"
    assert session.current_analysis_id == "uk" and session.revision == 4
    assert session.dataset == dataset().model_copy(
        update={"created_at": session.dataset.created_at})


def test_retried_request_returns_the_existing_child(repo):
    first = add(repo, analysis("uk", "a1", "UK"), request_id="r1", revision=1)
    again = add(repo, analysis("uk-retry", "a1", "UK"), request_id="r1", revision=1)

    assert again == first
    assert len(repo.get_session("s1").analyses) == 2
    with pytest.raises(Conflict):
        add(repo, analysis("other", "uk"), request_id="r1")


def test_concurrent_retries_create_one_child(repo):
    with ThreadPoolExecutor(max_workers=6) as pool:
        ids = set(pool.map(
            lambda i: add(repo, analysis(f"c{i}", "a1"), request_id="r", revision=1).analysis_id,
            range(12)))

    assert len(ids) == 1 and len(repo.get_session("s1").analyses) == 2


def test_stale_revision_cannot_overwrite_the_selection(repo):
    add(repo, analysis("uk", "a1", "UK"))

    with pytest.raises(StaleRevision):
        add(repo, analysis("de", "a1", "DE"), revision=1)
    with pytest.raises(StaleRevision):
        repo.select("s1", "a1", expected_revision=1)

    session = repo.get_session("s1")
    assert session.current_analysis_id == "uk" and len(session.analyses) == 2


@pytest.mark.parametrize("item,error", [
    (analysis("x", "missing"), InvalidParent),
    (analysis("x", "x2"), InvalidParent),
    (analysis("a1"), Conflict),
    (analysis("x", "a1", fingerprint="other"), Conflict),
])
def test_invalid_children_are_rejected(repo, item, error):
    with pytest.raises(error):
        add(repo, item, request_id="new")
    assert repo.get_session("s1").revision == 1


def test_parent_from_another_session_is_invalid(repo):
    repo.create_session("s2", dataset())
    with pytest.raises(InvalidParent):
        add(repo, analysis("x", "a1", session="s2"))


def test_failed_child_transaction_leaves_nothing(repo, path):
    conn = sqlite3.connect(path)
    conn.execute("CREATE TRIGGER boom BEFORE UPDATE ON sessions "
                 "BEGIN SELECT RAISE(ABORT, 'boom'); END")
    conn.commit()
    conn.close()

    with pytest.raises(sqlite3.IntegrityError, match="boom"):
        add(repo, analysis("uk", "a1", "UK"))

    session = repo.get_session("s1")
    assert [a.analysis_id for a in session.analyses] == ["a1"]
    assert session.current_analysis_id == "a1" and session.revision == 1
    with pytest.raises(NotFound):
        repo.get_run("s1", "req-uk")


def test_rename_and_unpin_change_only_metadata(repo):
    before = repo.get_session("s1")
    repo.pin("s1", "a1")
    repo.rename("s1", "a1", "Renamed")
    repo.unpin("s1", "a1")
    after = repo.get_session("s1")

    assert after.analyses == before.analyses and after.revision == before.revision
    assert after.meta["a1"].title == "Renamed" and not after.meta["a1"].saved


def test_payloads_cannot_be_updated(repo, path):
    conn = sqlite3.connect(path)
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        conn.execute("UPDATE analyses SET payload = '{}'")
    conn.close()


def test_another_session_cannot_read_or_mutate(repo):
    repo.create_session("s2", dataset())
    for call in (lambda: repo.get_analysis("s2", "a1"),
                 lambda: repo.select("s2", "a1", expected_revision=0),
                 lambda: repo.rename("s2", "a1", "x"),
                 lambda: repo.pin("s2", "a1"),
                 lambda: repo.unpin("s2", "a1"),
                 lambda: repo.get_run("s2", "req-a1"),
                 lambda: repo.update_run("s2", "req-a1", "failed", "x")):
        with pytest.raises(NotFound):
            call()
    with pytest.raises(Conflict):
        repo.add_analysis("s2", analysis("x"), "t", request_id="r", expected_revision=0)
    assert repo.get_session("s1").meta["a1"].title == "Rows"
    assert repo.get_session("s2").analyses == ()
    assert repo.list_sessions() == ("s1", "s2")


def test_missing_or_duplicate_session(repo):
    with pytest.raises(NotFound):
        repo.get_session("nope")
    with pytest.raises(Conflict):
        repo.create_session("s1", dataset())


def run(request_id, revision=1, parent="a1"):
    return StateTransition(transition_id=f"t-{request_id}", request_id=request_id,
                           session_id="s1", parent_id=parent, expected_revision=revision)


def test_run_lifecycle_and_restart_reconciliation(repo, path):
    assert repo.begin_run("s1", run("r1")) == repo.begin_run("s1", run("r1"))
    repo.update_run("s1", "r1", "running")
    add(repo, analysis("uk", "a1", "UK"), request_id="r1")
    assert repo.get_run("s1", "r1").analysis_id == "uk"
    repo.begin_run("s1", run("r2", revision=2))

    restarted = SqliteExplorationRepository(path)

    assert restarted.fail_interrupted("s1", "interrupted by restart") == 1
    assert [r.status for r in restarted.list_runs("s1")] == ["succeeded", "succeeded", "failed"]
    with pytest.raises(Conflict):
        add(restarted, analysis("late", "a1"), request_id="r2")
    with pytest.raises(Conflict):
        restarted.update_run("s1", "r2", "running")


def test_invalid_runs(repo):
    with pytest.raises(StaleRevision):
        repo.begin_run("s1", run("r", revision=0))
    with pytest.raises(InvalidParent):
        repo.begin_run("s1", run("r", parent="missing"))
    repo.begin_run("s1", run("r"))
    with pytest.raises(Conflict):
        repo.update_run("s1", "r", "succeeded")


def test_source_is_checked_explicitly(tmp_path, path):
    source = tmp_path / "source.csv"
    source.write_text("country\nUK\n")
    repo = SqliteExplorationRepository(path)
    repo.create_session("s1", dataset(file_fingerprint(source)), source)
    repo.check_source("s1")

    source.write_text("country\nDE\n")
    with pytest.raises(SourceChanged):
        repo.check_source("s1")
    source.unlink()
    with pytest.raises(SourceMissing):
        repo.check_source("s1")


def test_schema_version_is_set_and_newer_is_refused(repo, path):
    conn = sqlite3.connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
    conn.execute("PRAGMA user_version = 99")
    conn.close()
    with pytest.raises(SchemaVersionError):
        SqliteExplorationRepository(path)
