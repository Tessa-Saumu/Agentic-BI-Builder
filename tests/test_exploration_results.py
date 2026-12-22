"""Full result storage: completeness, previews, integrity and restart."""
import pytest

from exploration.errors import NotFound, ResultCorrupt, SourceChanged
from exploration.ingestion import IngestionService
from exploration.models import (Analysis, ColumnOperand, ExecutedQuery, FieldRef, Metric,
                                ResultColumn, VisualizationRef)
from exploration.repository import SqliteExplorationRepository
from exploration.results import ResultStore

SQL = "SELECT n FROM data ORDER BY n DESC"
COLUMNS = (ResultColumn(name="n", type="integer"),)


def stack(root):
    repo = SqliteExplorationRepository(root / "exploration.db")
    results = ResultStore(root)
    return IngestionService(root, repo, results), results, repo


@pytest.fixture
def loaded(tmp_path):
    content = "n\n" + "".join(f"{i}\n" for i in range(100))
    return stack(tmp_path)[0].ingest("s1", "n.csv", content.encode())


def save(results, loaded, sql=SQL):
    _, rows = loaded.data.query(sql)
    return results.save("s1", loaded.dataset, sql, (), COLUMNS, rows)


def test_100_rows_stay_100_after_restart_while_preview_is_20(tmp_path, loaded):
    reference = save(ResultStore(tmp_path), loaded)

    ingest, results, _ = stack(tmp_path)
    dataset = ingest.load("s1").dataset

    assert reference.row_count == 100 and reference.columns == COLUMNS
    assert reference.source_fingerprint == dataset.source_fingerprint
    assert results.rows("s1", reference, dataset) == tuple((i,) for i in range(99, -1, -1))
    assert results.preview("s1", reference, dataset) == tuple((i,) for i in range(99, 79, -1))
    assert results.page("s1", reference, dataset, 95, 10) == tuple((i,) for i in range(4, -1, -1))


def test_table_is_read_in_pages_in_file_order(loaded):
    pages = [row for offset in (0, 40, 80) for row in loaded.data.page("data", offset, 40)]

    assert pages == [(i,) for i in range(100)]


def test_empty_result(tmp_path, loaded):
    results = ResultStore(tmp_path)
    reference = save(results, loaded, "SELECT n FROM data WHERE n < 0")

    assert reference.row_count == 0
    assert results.rows("s1", reference, loaded.dataset) == ()


def test_source_mismatch_corruption_and_isolation(tmp_path, loaded):
    results = ResultStore(tmp_path)
    reference = save(results, loaded)

    with pytest.raises(SourceChanged):
        results.rows("s1", reference,
                     loaded.dataset.model_copy(update={"source_fingerprint": "other"}))
    with pytest.raises(NotFound):
        results.rows("s2", reference, loaded.dataset)
    next(tmp_path.glob("sessions/*/results/*.jsonl")).write_bytes(b"[1]\n")
    with pytest.raises(ResultCorrupt):
        results.rows("s1", reference, loaded.dataset)


@pytest.mark.parametrize("row", [("x",), (float("nan"),), (1, 2)])
def test_rows_must_match_the_schema(tmp_path, loaded, row):
    with pytest.raises(ValueError):
        ResultStore(tmp_path).save("s1", loaded.dataset, SQL, (), COLUMNS, [row])


def test_cleanup_keeps_what_history_depends_on(tmp_path, loaded):
    ingest, results, repo = stack(tmp_path)
    kept, orphan = save(results, loaded), save(results, loaded)
    repo.add_analysis("s1", Analysis(
        analysis_id="a1", session_id="s1", dataset_id=loaded.dataset.dataset_id,
        dataset_version=1, query=ExecutedQuery(sql=SQL), result=kept,
        visualization=VisualizationRef(type="table"),
        metrics=(Metric(id="m", name="Rows", kind="count", grain="row",
                        expression=ColumnOperand(field=FieldRef(table="data", column="n"))),),
    ), "All", request_id="r", expected_revision=0)

    ingest.cleanup("s1")

    assert not loaded.data.path.exists() and loaded.source_path.is_file()
    assert len(results.rows("s1", kept, loaded.dataset)) == 100
    with pytest.raises(NotFound):
        results.rows("s1", orphan, loaded.dataset)
    assert ingest.load("s1").data.page("data", 0, 1) == [(0,)]
