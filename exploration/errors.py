"""Typed failures raised by exploration storage."""


class ExplorationError(Exception):
    """Base class for exploration failures."""


class NotFound(ExplorationError):
    """The record does not exist in this session."""


class Conflict(ExplorationError):
    """The write contradicts what is already stored."""


class StaleRevision(Conflict):
    """The session moved on since the caller last read it."""


class InvalidParent(ExplorationError):
    """The parent is not an analysis of this session."""


class SourceMissing(ExplorationError):
    """The retained source data is gone."""


class SourceChanged(ExplorationError):
    """The source data no longer matches the session's fingerprint."""


class SchemaVersionError(ExplorationError):
    """The database was written by a newer version of the application."""


class IngestionError(ExplorationError):
    """The upload was rejected; the message says how to fix it."""


class ResultCorrupt(ExplorationError):
    """A stored result is missing or no longer matches its reference."""


class VisualizationError(ExplorationError):
    """The specification does not fit the result it is bound to."""


class ProviderUnavailable(ExplorationError):
    """The language model could not be reached; provider text is never included."""


class QueryError(ExplorationError):
    """The query produced no result."""


class QueryRejected(QueryError):
    """The query is outside the read-only allowlist or changes the intent."""


class QueryTimeout(QueryError):
    """The query exceeded its time limit."""


class ResultTooLarge(QueryError):
    """The complete result exceeds the row or byte limit; nothing is truncated."""
