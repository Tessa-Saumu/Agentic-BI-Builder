"""Initial analyses end to end with real storage; no live provider."""
import csv
import subprocess
import sys
from pathlib import Path

import pytest

import agent.llm_client as llm_client
from agent.models import DomainHypothesis
from exploration.heuristics import fallback_proposer
from exploration.ingestion import IngestionService
from exploration.initial import InitialAnalysisService
from exploration.proposals import Candidate, Proposal, llm_proposer
from exploration.repository import SqliteExplorationRepository
from exploration.results import ResultStore
from exploration.visualization import from_ref, validate_spec

ROOT = Path(__file__).resolve().parents[1]
SALES = (b"order_id,order_date,region,quantity,unit_price\n"
         b"A,2026-01-05,north,2,10\nA,2026-01-05,north,1,20\n"
         b"B,2026-02-01,south,3,10\n,2026-02-02,south,1,100\n")
HR = (b"EmployeeNumber,Department,Attrition,Age,MonthlyIncome\n"
      b"1,Sales,Yes,41,5000\n2,Research,No,49,6000\n3,Sales,No,30,4000\n")


def run(root, content, proposer=fallback_proposer):
    repo = SqliteExplorationRepository(root / "e.db")
    results = ResultStore(root)
    ingestion = IngestionService(root, repo, results)
    ingestion.ingest("s1", "d.csv", content)
    service = InitialAnalysisService(proposer, repo, ingestion, results)
    return service, repo, results


def rows_by_title(outcome, repo, results):
    session = repo.get_session("s1")
    return {session.meta[a.analysis_id].title: results.rows("s1", a.result, session.dataset)
            for a in outcome.analyses}


def assert_complete_roots(outcome, repo, results):
    session = repo.get_session("s1")
    assert [a.analysis_id for a in session.analyses] == [
        a.analysis_id for a in outcome.analyses]
    for analysis in session.analyses:
        rows = results.rows("s1", analysis.result, session.dataset)
        assert analysis.parent_id is None and len(rows) == analysis.result.row_count
        validate_spec(from_ref(analysis.visualization), analysis.result.columns, rows)


def candidate(**changes):
    values = dict(title="T", metric_name="Value", metric="sum", column="quantity",
                  times_column=None, denominator_column=None, dimension=None,
                  bucket="none", chart="kpi")
    return Candidate(**{**values, **changes})


def proposing(*candidates):
    domain = DomainHypothesis(domain="test", confidence=1, reasoning="r")
    return lambda profile: Proposal(domain_hypothesis=domain, candidates=list(candidates))


def test_sales_gives_revenue_orders_and_average_order_value(tmp_path):
    service, repo, results = run(tmp_path, SALES)

    outcome = service.generate("s1")

    rows = rows_by_title(outcome, repo, results)
    assert rows["Revenue by month"] == (("2026-01", 40), ("2026-02", 130))
    assert rows["Orders by month"] == (("2026-01", 1), ("2026-02", 1))
    assert rows["Average order value"] == ((85.0,),)  # total revenue 170 over two distinct orders
    assert len(outcome.analyses) == 5 and outcome.domain == "sales"
    assert_complete_roots(outcome, repo, results)


def test_repeated_generation_returns_the_stored_roots(tmp_path):
    service, repo, _ = run(tmp_path, SALES)

    first, again = service.generate("s1"), service.generate("s1")

    assert again.analyses == first.analyses
    assert len(repo.get_session("s1").analyses) == len(first.analyses)


def test_chinook_uses_invoice_totals(tmp_path):
    content = (ROOT / "data/raw/chinook.csv").read_bytes()
    with open(ROOT / "data/raw/chinook.csv", encoding="utf-8-sig", newline="") as handle:
        source = list(csv.DictReader(handle))
    total = sum(float(r["Total"]) for r in source)
    service, repo, results = run(tmp_path, content)

    outcome = service.generate("s1")

    rows = rows_by_title(outcome, repo, results)
    assert sum(value for _, value in rows["Revenue by month"]) == pytest.approx(total)
    assert rows["Average order value"][0][0] == pytest.approx(total / len(source))
    assert "Orders by month" in rows
    assert_complete_roots(outcome, repo, results)


@pytest.mark.parametrize("content", [HR, (ROOT / "data/raw/hr_analytics.csv").read_bytes()],
                         ids=["small", "full"])
def test_hr_has_no_invented_sales_or_dates(tmp_path, content):
    service, repo, results = run(tmp_path, content)

    outcome = service.generate("s1")

    titles = " ".join(rows_by_title(outcome, repo, results)).lower()
    assert outcome.analyses and not outcome.rejected
    assert not any(word in titles for word in ("revenue", "order", "by month"))
    assert_complete_roots(outcome, repo, results)


def test_missing_date_gives_no_time_series(tmp_path):
    service, repo, results = run(tmp_path, b"order_id,region,total\nA,n,5\nB,s,7\n")

    outcome = service.generate("s1")

    assert set(rows_by_title(outcome, repo, results)) == {
        "Average order value", "Revenue by region", "Total revenue"}
    assert not any(d.bucket != "none" for a in outcome.analyses for d in a.dimensions)


def test_all_null_measure_is_not_analysed(tmp_path):
    content = b"region,total\nn,\ns,\n"
    service, repo, results = run(tmp_path, content)

    outcome = service.generate("s1")

    assert set(rows_by_title(outcome, repo, results)) == {"Records by region"}


def test_partially_failing_proposals_keep_only_valid_roots(tmp_path):
    service, repo, results = run(tmp_path, SALES, proposing(
        candidate(title="Good"),
        candidate(title="Same again"),
        candidate(title="Unknown", column="profit"),
        candidate(title="Text sum", column="region"),
        candidate(title="Bad chart", dimension="region", chart="line"),
        candidate(title="Bad bucket", dimension="region", bucket="month", chart="bar")))

    outcome = service.generate("s1")

    assert [r.title for r in outcome.rejected] == [
        "Unknown", "Text sum", "Bad chart", "Bad bucket"]
    assert [r.status for r in outcome.rejected] == [
        "unsupported", "unsupported", "failed", "unsupported"]
    assert outcome.rejected[2].sql.startswith("SELECT") and outcome.explanation is None
    assert list(rows_by_title(outcome, repo, results)) == ["Good"]
    assert [r.status for r in repo.list_runs("s1")][1:] == [r.status for r in outcome.rejected]
    assert len(list((tmp_path / "sessions/s-s1/results").iterdir())) == 1
    assert_complete_roots(outcome, repo, results)


def test_claims_without_supporting_columns_are_refused_and_explained(tmp_path):
    service, repo, _ = run(tmp_path, HR, proposing(
        candidate(title="Revenue", column="MonthlyIncome"),
        candidate(title="Orders", metric="count", column="EmployeeNumber")))

    outcome = service.generate("s1")

    assert not outcome.analyses and not repo.get_session("s1").analyses
    assert "no revenue columns" in outcome.explanation
    assert "no order identifier" in outcome.explanation


@pytest.mark.parametrize("content,proposer,message", [
    (b"a,b\n", fallback_proposer, "no rows"),
    (b"a\n\"\"\n\"\"\n", fallback_proposer, "No candidate"),
    (SALES, lambda profile: (_ for _ in ()).throw(RuntimeError("provider down")),
     "provider down"),
])
def test_no_analysis_is_explained(tmp_path, content, proposer, message):
    service, _, _ = run(tmp_path, content, proposer)

    outcome = service.generate("s1")

    assert not outcome.analyses and message in outcome.explanation


def test_at_most_five_roots(tmp_path):
    kinds = ("sum", "avg", "min", "max", "count", "count_distinct")
    service, _, _ = run(tmp_path, SALES, proposing(*(candidate(metric=k) for k in kinds)))

    assert len(service.generate("s1").analyses) == 5


@pytest.mark.parametrize("provider", ["gemini", "mistral"])
def test_provider_switches_by_configuration_only(tmp_path, monkeypatch, provider):
    called = []

    def fake(system_prompt, user_content, response_model):
        called.append(response_model)
        assert "order_date" in user_content and "north" not in user_content
        return proposing(candidate())(None)

    monkeypatch.setattr(llm_client, f"call_{provider}", fake)
    monkeypatch.setenv("LLM_PROVIDER", provider)
    service, _, _ = run(tmp_path, SALES, llm_proposer)

    assert len(service.generate("s1").analyses) == 1 and called == [Proposal]


def test_generation_does_not_import_the_compiler():
    code = ("import sys, exploration.initial; "
            "assert not [m for m in sys.modules if m.startswith('pbir.compiler')]")
    subprocess.run([sys.executable, "-c", code], check=True, cwd=ROOT)
