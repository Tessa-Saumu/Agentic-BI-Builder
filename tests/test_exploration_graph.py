"""The follow-up workflow at service level, with real storage and no provider."""
import time

import pytest

from exploration.__main__ import build_service
from exploration.contracts import TransitionRequest
from exploration.graph import ExplorationGraph
from exploration.heuristics import fallback_proposer
from exploration.models import StateTransition
from exploration.test_interpreter import keyword_caller

SALES = (b"order_id,order_date,country,quantity,unit_price\n"
         b"A,2026-01-05,United Kingdom,2,10\nA,2026-01-05,United Kingdom,1,10\n"
         b"B,2026-02-01,United Kingdom,3,10\nC,2026-02-03,Germany,4,10\n")


def done(service, job):
    for _ in range(400):
        status = service.job(job.session_id, job.request_id)
        if status.status in ("succeeded", "failed"):
            return status
        time.sleep(0.025)
    raise AssertionError("job did not finish")


class App:
    def __init__(self, root):
        self.root = root
        self.service = build_service(root, fallback_proposer, keyword_caller)
        self.sid = done(self.service, self.service.upload("sales.csv", SALES)).session_id
        self.repository = self.service._repository
        self.root_id = next(n.analysis_id for n in self.view().analyses
                            if n.title == "Revenue by month")
        self.count = 0

    def view(self):
        return self.service.session(self.sid)

    def request(self, parent, message):
        self.count += 1
        return TransitionRequest(
            session_id=self.sid, parent_analysis_id=parent, message=message,
            request_id=f"r{self.count}", expected_revision=self.view().revision)

    def ask(self, parent, message):
        return done(self.service, self.service.transition(self.request(parent, message)))

    def analysis(self, analysis_id):
        return self.repository.get_analysis(self.sid, analysis_id)

    def files(self):
        return {p.name for p in self.root.rglob("*.jsonl") if p.parent.name == "results"}

    def graph(self, **overrides):
        parts = {"repository": self.repository, "ingestion": self.service._ingestion,
                 "results": self.service._results, "caller": keyword_caller, **overrides}
        return ExplorationGraph(**parts)


@pytest.fixture
def app(tmp_path):
    return App(tmp_path)


def test_chain_and_sibling_each_add_exactly_one_child(app):
    before = len(app.view().analyses)
    uk = app.ask(app.root_id, "only the UK").result["analysis_id"]
    per_order = app.ask(uk, "revenue per order").result["analysis_id"]
    germany = app.ask(app.root_id, "Germany").result["analysis_id"]
    assert len(app.view().analyses) == before + 3
    assert app.analysis(uk).parent_id == app.analysis(germany).parent_id == app.root_id
    assert app.analysis(per_order).parent_id == uk
    assert app.analysis(per_order).filters == app.analysis(uk).filters
    assert app.analysis(uk).filters[0].value == "United Kingdom"
    assert app.view().current_analysis_id == germany


def test_duplicate_submission_returns_the_same_child(app):
    request = app.request(app.root_id, "UK")
    first = done(app.service, app.service.transition(request))
    count = len(app.view().analyses)
    assert done(app.service, app.service.transition(request)) == first
    assert app.graph()(request)["analysis_id"] == first.result["analysis_id"]
    assert len(app.view().analyses) == count


def test_stale_completion_leaves_no_child_or_file(app):
    request = app.request(app.root_id, "UK")

    def moves_on(system, content):
        app.service.select(app.sid, app.root_id, app.view().revision)
        return keyword_caller(system, content)

    count, files = len(app.view().analyses), app.files()
    with pytest.raises(Exception, match="revision"):
        app.graph(caller=moves_on)(request)
    assert (len(app.view().analyses), app.files()) == (count, files)
    assert app.repository.get_run(app.sid, request.request_id).status == "failed"


def test_failure_before_persistence_leaves_no_child_or_file(app, monkeypatch):
    def broken(*args, **kwargs):
        raise OSError("disk")

    monkeypatch.setattr(app.repository, "add_analysis", broken)
    count, files = len(app.view().analyses), app.files()
    assert app.ask(app.root_id, "UK").status == "failed"
    assert (len(app.view().analyses), app.files()) == (count, files)
    assert app.repository.get_run(app.sid, "r1").status == "failed"


@pytest.mark.parametrize("message,status", [
    ("show the trend", "unsupported"), ("find anomaly", "unsupported"),
    ("do something", "clarification")])
def test_non_analysis_outcomes_are_recorded_and_add_nothing(app, message, status):
    count, files = len(app.view().analyses), app.files()
    result = app.ask(app.root_id, message).result
    assert result["status"] == status and result["message"]
    assert app.repository.get_run(app.sid, "r1").status == status
    assert (len(app.view().analyses), app.files()) == (count, files)


def test_comparison_is_reported_not_dropped(app):
    def compare(system, content):
        intent = keyword_caller(system, content + " UK")
        operation = intent.operations[0].model_copy(update={
            "op": "set_comparison", "values": ["United Kingdom", "Germany"]})
        return intent.model_copy(update={"operations": [operation]})

    result = app.graph(caller=compare)(app.request(app.root_id, "compare them"))
    assert result["status"] == "unsupported" and "Comparison" in result["message"]


def test_chart_only_change_reuses_the_parent_result(app):
    files = app.files()
    child = app.analysis(app.ask(app.root_id, "as a table").result["analysis_id"])
    assert child.parent_id == app.root_id and child.visualization.type == "table"
    assert child.result == app.analysis(app.root_id).result
    assert app.files() == files


def test_repair_is_bounded_to_one_attempt(app, monkeypatch):
    import sqlite3
    calls = []
    data = app.service._ingestion.load(app.sid).data
    original = data.query

    def failing(sql, params=()):
        if "GROUP BY" in sql:
            raise sqlite3.OperationalError("boom")
        return original(sql, params)

    def repair(sql, error):
        calls.append(error)
        return sql

    monkeypatch.setattr(data, "query", failing)
    with pytest.raises(Exception, match="boom"):
        app.graph(repair=repair)(app.request(app.root_id, "UK"))
    assert len(calls) == 1


def test_restart_fails_interrupted_runs(app):
    app.repository.begin_run(app.sid, StateTransition(
        transition_id="t", request_id="lost", session_id=app.sid, parent_id=app.root_id,
        expected_revision=app.view().revision, status="running"))
    again = build_service(app.root, fallback_proposer, keyword_caller)
    assert again._repository.get_run(app.sid, "lost").status == "failed"


def test_v1_graph_is_still_callable():
    from agent.graph import build_graph
    assert callable(build_graph().invoke)
