"""Shared driver for end-to-end journeys: the real service with the deterministic interpreter."""
import io
import json
import time
import uuid
import zipfile
from pathlib import Path

import pandas as pd

from exploration.__main__ import build_service
from exploration.contracts import ExportRequest, TransitionRequest
from exploration.heuristics import fallback_proposer
from exploration.repository import SqliteExplorationRepository
from exploration.test_interpreter import keyword_caller

MONTHS = range(1, 9)
UK = (10, 12, 14, 16, 18, 100, 20, 22)  # revenue per month, one order each
GERMANY_PRICE = (20, 22, 20, 22, 20, 22, 21, 23)  # two units per order
GERMANY = tuple(2 * price for price in GERMANY_PRICE)
SALES = ("order_id,order_date,country,quantity,unit_price\n" + "".join(
    f"U{m},2026-{m:02d}-01,United Kingdom,1,{uk}\nG{m},2026-{m:02d}-02,Germany,2,{de}\n"
    for m, uk, de in zip(MONTHS, UK, GERMANY_PRICE))).encode()


class Journey:
    """One session driven through the public service methods."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.service = build_service(self.root, fallback_proposer, keyword_caller)
        self.sid = None

    def finish(self, job):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            status = self.service.job(job.session_id, job.request_id)
            if status.status in ("succeeded", "failed"):
                return status
            time.sleep(0.02)
        raise TimeoutError(job.request_id)

    def upload(self, content=SALES, name="sales.csv"):
        status = self.finish(self.service.upload(name, content))
        assert status.status == "succeeded", status.error
        self.sid = status.session_id
        return {node.title: node.analysis_id for node in self.service.session(self.sid).analyses}

    def request(self, kind, parent, **fields):
        return kind(session_id=self.sid, parent_analysis_id=parent, request_id=uuid.uuid4().hex,
                    expected_revision=self.service.session(self.sid).revision, **fields)

    def ask(self, parent, message):
        status = self.finish(self.service.transition(
            self.request(TransitionRequest, parent, message=message)))
        assert status.status == "succeeded", status.error
        return status.result

    def child(self, parent, message):
        return self.ask(parent, message)["analysis_id"]

    def stored(self, analysis_id):
        repository = SqliteExplorationRepository(self.root / "exploration.db")
        return next(a for a in repository.get_session(self.sid).analyses
                    if a.analysis_id == analysis_id)

    def view(self, analysis_id):
        return self.service.analysis(self.sid, analysis_id)

    def values(self, analysis_id, column=1):
        return [row[column] for row in self.view(analysis_id).rows]

    def export(self, *ids, title="North star"):
        for analysis_id in ids:
            self.service.set_saved(self.sid, analysis_id, True)
        status = self.finish(self.service.export(self.request(
            ExportRequest, ids[0], analysis_ids=ids, report_title=title)))
        assert status.status == "succeeded", status.error
        return Export(self.service.download(self.sid))


class Export:
    """The downloaded archive: manifest, visuals and CSV data."""

    def __init__(self, path: Path):
        self.zip = zipfile.ZipFile(path)
        self.visuals = json.loads(self.zip.read("manifest.json"))["visuals"]

    def csv(self, table):
        return pd.read_csv(io.BytesIO(self.zip.read(f"data/{table}.csv")))

    def entry(self, analysis_id):
        return next(v for v in self.visuals
                    if v["analysis_id"] == analysis_id and v["visual"].startswith("v_"))

    def binding(self, analysis_id):
        visual = self.entry(analysis_id)["visual"]
        name = next(n for n in self.zip.namelist() if n.endswith(f"{visual}/visual.json"))
        return self.zip.read(name).decode()
