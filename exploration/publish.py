"""Compile a frozen specification into a downloadable PBIP zip, published atomically."""
from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path

from exploration.datasource import quote
from exploration.errors import NotFound
from exploration.export import ExportSpec
from exploration.ingestion import IngestionService
from exploration.paths import session_dir
from exploration.results import ResultStore
from exploration.timing import stage
from pbir.analysis_adapter import adapt
from pbir.compiler.curated import project_name, write_curated


class ProjectPublisher:
    def __init__(self, root: str | Path, ingestion: IngestionService, results: ResultStore):
        self._root = Path(root)
        self._ingestion = ingestion
        self._results = results

    def download(self, session_id: str) -> Path:
        """The last successfully published archive of this session."""
        path = self._folder(session_id) / "latest.zip"
        if not path.is_file():
            raise NotFound("nothing has been exported in this session")
        return path

    def publish(self, spec: ExportSpec) -> Path:
        data = self._ingestion.load(spec.session_id)
        schema = {t.name: [(c.name, c.type) for c in t.columns] for t in data.dataset.tables}

        def select(sql: str):
            # The bounded query source caps rows; an export needs every one.
            uri = f"{data.data.path.resolve().as_uri()}?mode=ro"
            with closing(sqlite3.connect(uri, uri=True)) as conn:
                yield from conn.execute(sql)

        def read_table(table: str):
            booleans = [i for i, (_, kind) in enumerate(schema[table]) if kind == "boolean"]
            for row in select(f"SELECT * FROM {quote(table)}"):  # a scan is in file order
                row = list(row)
                for i in booleans:
                    row[i] = None if row[i] is None else str(bool(row[i]))
                yield row

        def read_column(table: str, column: str) -> list:
            return [r[0] for r in select(f"SELECT DISTINCT {quote(column)} FROM {quote(table)}")]

        model = adapt(spec, schema,
                      lambda a: self._results.rows(spec.session_id, a.result, data.dataset),
                      read_column)
        folder = self._folder(spec.session_id)
        folder.mkdir(parents=True, exist_ok=True)
        # Built in the system temp directory: project paths are deep.
        work = Path(tempfile.mkdtemp(prefix="pbip-"))
        partial = folder / f"{work.name}.partial"
        try:
            project = work / "project"
            with stage("compile"):
                write_curated(model, project_name(spec.report_title), project, read_table)
            archive = work / "project.zip"
            with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zipped:
                for path in sorted(project.rglob("*")):
                    if path.is_file():
                        zipped.write(path, path.relative_to(project).as_posix())
            shutil.copyfile(archive, partial)
            os.replace(partial, folder / "latest.zip")
        finally:
            partial.unlink(missing_ok=True)
            shutil.rmtree(work, ignore_errors=True)
        return folder / "latest.zip"

    def _folder(self, session_id: str) -> Path:
        return session_dir(self._root, session_id) / "exports"
