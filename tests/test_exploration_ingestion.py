"""CSV ingestion: validation, typing, isolation, restart and cleanup."""
import pytest

from exploration.csv_reader import convert_column
from exploration.errors import (Conflict, IngestionError, NotFound, SourceChanged,
                                SourceMissing)
from exploration.ingestion import IngestionService
from exploration.repository import SqliteExplorationRepository
from exploration.results import ResultStore
from exploration.settings import Limits

CSV = b"id,name,amount,when,flag\n1,NA,1.50,2026-01-02,true\n2, pad ,,2026-02-03 10:30,False\n"


def service(root, limits=Limits()):
    repo = SqliteExplorationRepository(root / "exploration.db")
    return IngestionService(root, repo, ResultStore(root, limits), limits), repo


def test_types_nulls_and_text_are_preserved(tmp_path):
    ingest, repo = service(tmp_path)

    loaded = ingest.ingest("s1", "my sales.csv", CSV)

    assert {c.name: c.type for c in loaded.dataset.tables[0].columns} == {
        "id": "integer", "name": "string", "amount": "float", "when": "datetime",
        "flag": "boolean"}
    assert loaded.data.page("data", 0, 10) == [
        (1, "NA", 1.5, "2026-01-02", 1), (2, " pad ", None, "2026-02-03 10:30:00", 0)]
    amount, when = loaded.profile.columns["amount"], loaded.profile.columns["when"]
    assert (amount.null_count, amount.min_value) == (1, 1.5)
    assert (when.min_value, when.max_value) == ("2026-01-02", "2026-02-03 10:30:00")
    assert loaded.original_name == "my sales.csv" and loaded.source_path.read_bytes() == CSV
    assert repo.get_session("s1").dataset == loaded.dataset


@pytest.mark.parametrize("values", [
    ["1", "x"], ["007"], ["9223372036854775808"], ["1,5"], [" 5"], ["NaN"],
    ["0.10000000000000000001"], ["02/03/2026"], ["2026-13-01"], ["2026-01-01", "soon"],
    ["2026-01-01T10:00:00Z"],
])
def test_ambiguous_or_lossy_values_stay_strings(tmp_path, values):
    ingest, _ = service(tmp_path)
    content = "v\n" + "".join(f'"{v}"\n' for v in values)

    loaded = ingest.ingest("s1", "v.csv", content.encode())

    assert loaded.dataset.tables[0].columns[0].type == "string"
    assert [row[0] for row in loaded.data.page("data", 0, 10)] == values


@pytest.mark.parametrize("name,content,message", [
    ("a.xlsx", b"a\n1\n", "unsupported"),
    ("../a.csv", b"a\n1\n", "unsafe"),
    ("", b"a\n1\n", "unsafe"),
    ("a.csv", b"", "empty"),
    ("a.csv", b"a,\n1,2\n", "needs a name"),
    ("a.csv", b"a, A\n1,2\n", "ambiguous column"),
    ("a.csv", b"a,b\n1,2,3\n", "line 2 has 3 fields"),
    ("a.csv", b"a,b\n1\n", "line 2 has 1 fields"),
    ("a.csv", b'a\n"open\n', "malformed CSV"),
    ("a.csv", b"a\n\xff\xfe\n", "UTF-8"),
    ("a.csv", b"a\n\x00\n", "NUL|malformed"),
    ("a.csv", b"a\n1\n2\n3\n", "more than 2 rows"),
    ("a.csv", b"a,b,c\n", "more than 2 columns"),
    ("a.csv", b"a\n" + b"1" * 100, "larger than"),
])
def test_invalid_upload_leaves_nothing(tmp_path, name, content, message):
    ingest, repo = service(tmp_path, Limits(max_bytes=64, max_rows=2, max_columns=2))

    with pytest.raises(IngestionError, match=message):
        ingest.ingest("s1", name, content)

    assert repo.list_sessions() == ()
    assert list(tmp_path.glob("sessions/*")) == []


def test_failed_session_creation_leaves_nothing(tmp_path, monkeypatch):
    ingest, repo = service(tmp_path)

    def fail(*args):
        raise OSError("disk full")

    monkeypatch.setattr(repo, "create_session", fail)
    with pytest.raises(OSError):
        ingest.ingest("s1", "a.csv", CSV)
    assert list(tmp_path.glob("sessions/*")) == []


def test_header_only_and_single_column_blank_values(tmp_path):
    ingest, _ = service(tmp_path)

    empty = ingest.ingest("s1", "e.csv", b"\xef\xbb\xbfa,b\n")
    blanks = ingest.ingest("s2", "b.csv", b"a\n\n1\n")

    assert empty.profile.row_count == 0 and empty.profile.columns["a"].is_all_null
    assert empty.data.page("data", 0, 5) == []
    assert blanks.profile.columns["a"].null_count == 1


def test_same_file_name_is_isolated_between_sessions(tmp_path):
    ingest, _ = service(tmp_path)

    one = ingest.ingest("s1", "sales.csv", b"a\n1\n")
    two = ingest.ingest("s2", "sales.csv", b"a\n2\n")

    assert one.data.page("data", 0, 5) == [(1,)] and two.data.page("data", 0, 5) == [(2,)]
    assert one.dataset.source_fingerprint != two.dataset.source_fingerprint
    with pytest.raises(Conflict):
        ingest.ingest("s1", "sales.csv", b"a\n3\n")
    with pytest.raises(ValueError):
        ingest.ingest("../x", "sales.csv", b"a\n1\n")


def test_restart_reconstructs_from_the_retained_source(tmp_path):
    first = service(tmp_path)[0].ingest("s1", "a.csv", CSV)
    first.data.path.unlink()

    loaded = service(tmp_path)[0].load("s1")

    assert loaded.dataset == first.dataset and loaded.profile == first.profile
    assert loaded.data.page("data", 0, 10)[0][:2] == (1, "NA")


def test_changed_or_missing_source_is_reported(tmp_path):
    loaded = service(tmp_path)[0].ingest("s1", "a.csv", CSV)
    loaded.source_path.write_bytes(b"id\n9\n")
    with pytest.raises(SourceChanged):
        service(tmp_path)[0].load("s1")
    loaded.source_path.unlink()
    with pytest.raises(SourceMissing):
        service(tmp_path)[0].load("s1")
    with pytest.raises(NotFound):
        service(tmp_path)[0].load("unknown")


def test_dates_written_differently_sort_and_group_as_time():
    kind, values = convert_column([
        "2026-01-01T09:00", "2026-01-01 23:00", "2026-01-01 09:00:00",
        "2026-01-02 00:00", "2026-01-02", "2026-01-01T09:00:00.500", ""])
    assert kind == "datetime"
    assert values == [
        "2026-01-01 09:00:00", "2026-01-01 23:00:00", "2026-01-01 09:00:00",
        "2026-01-02", "2026-01-02", "2026-01-01 09:00:00.500000", None]
    present = [v for v in values if v]
    assert max(present) == "2026-01-02" and min(present) == "2026-01-01 09:00:00"
