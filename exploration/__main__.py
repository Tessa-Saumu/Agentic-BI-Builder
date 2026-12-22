"""Run the local web application: python -m exploration --data-dir DIR."""
from __future__ import annotations

import argparse
from pathlib import Path

import uvicorn

from exploration.export import ExportHandler, ExportSpecStore
from exploration.graph import ExplorationGraph
from exploration.heuristics import fallback_proposer
from exploration.ingestion import IngestionService
from exploration.initial import InitialAnalysisService
from exploration.intent import Caller, llm_caller
from exploration.jobs import JobRunner
from exploration.publish import ProjectPublisher
from exploration.proposals import Proposer, llm_proposer
from exploration.repository import SqliteExplorationRepository
from exploration.results import ResultStore
from exploration.service import ExplorationService
from exploration.test_interpreter import keyword_caller
from exploration.web import create_app


def build_service(data_dir: Path, proposer: Proposer,
                  caller: Caller = llm_caller) -> ExplorationService:
    data_dir.mkdir(parents=True, exist_ok=True)
    repository = SqliteExplorationRepository(data_dir / "exploration.db")
    results = ResultStore(data_dir)
    ingestion = IngestionService(data_dir, repository, results)
    initial = InitialAnalysisService(proposer, repository, ingestion, results)
    graph = ExplorationGraph(repository, ingestion, results, caller)
    specs = ExportSpecStore(data_dir)
    publisher = ProjectPublisher(data_dir, ingestion, results)
    service = ExplorationService(repository, ingestion, initial, results, JobRunner(),
                                 transition=graph, specs=specs,
                                 download=publisher.download,
                                 export=ExportHandler(repository, results, specs,
                                                      publisher.publish))
    service.recover()
    return service


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m exploration")
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--test-backend", action="store_true",
                        help="deterministic proposals and interpretation, no provider calls")
    args = parser.parse_args()
    proposer = fallback_proposer if args.test_backend else llm_proposer
    caller = keyword_caller if args.test_backend else llm_caller
    uvicorn.run(create_app(build_service(args.data_dir, proposer, caller)),
                host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
