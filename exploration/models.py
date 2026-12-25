"""Versioned exploration state: structured analyses are the source of truth.

Analytical payloads are frozen (tuples only). Titles, saved flags and the
current selection are separate metadata, so they cannot change calculations.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timezone
from typing import Annotated, Literal, Union

from pydantic import (BaseModel, ConfigDict, Field, StrictBool, StrictFloat,
                      StrictInt, StrictStr, field_validator, model_validator)

SCHEMA_VERSION = 1

ColumnType = Literal["integer", "float", "string", "boolean", "datetime"]
MetricKind = Literal["sum", "avg", "min", "max", "count", "count_distinct", "ratio"]
FilterOp = Literal["eq", "ne", "in", "not_in", "gt", "gte", "lt", "lte",
                   "between", "is_null", "not_null"]
Scalar = Union[StrictBool, StrictInt, StrictFloat, StrictStr]
Id = Annotated[str, Field(min_length=1)]
Version = Annotated[int, Field(ge=1)]

NUMERIC = ("integer", "float")
ORDERED = ("integer", "float", "datetime")


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class Versioned(Frozen):
    schema_version: Literal[1] = SCHEMA_VERSION


# --- dataset -------------------------------------------------------------

class FieldRef(Frozen):
    table: Id
    column: Id

    def __str__(self) -> str:
        return f"{self.table}.{self.column}"


class ColumnSchema(Frozen):
    name: Id
    type: ColumnType


class TableSchema(Frozen):
    name: Id
    columns: tuple[ColumnSchema, ...] = Field(min_length=1)


class DatasetState(Versioned):
    dataset_id: Id
    version: Version = 1
    source_fingerprint: Id
    tables: tuple[TableSchema, ...] = Field(min_length=1)
    relationship_model_version: Version | None = None
    created_at: datetime = Field(default_factory=_now)

    def column_type(self, ref: FieldRef) -> str:
        for table in self.tables:
            if table.name == ref.table:
                for column in table.columns:
                    if column.name == ref.column:
                        return column.type
        raise ValueError(f"unknown field {ref} in dataset {self.dataset_id} v{self.version}")


# --- metrics, filters, grouping ------------------------------------------

class ColumnOperand(Frozen):
    kind: Literal["column"] = "column"
    field: FieldRef


class ProductOperand(Frozen):
    kind: Literal["product"] = "product"
    left: FieldRef
    right: FieldRef


Operand = Annotated[Union[ColumnOperand, ProductOperand], Field(discriminator="kind")]


class Metric(Frozen):
    """Identity is `id`; `name` is only a display label."""

    id: Id
    name: Id
    kind: MetricKind
    expression: Operand | None = None
    numerator: Metric | None = None
    denominator: Metric | None = None
    zero_policy: Literal["null"] = "null"  # zero or null denominator yields null
    grain: Id
    unit: str = ""

    @model_validator(mode="after")
    def _shape(self):
        parts = (self.numerator, self.denominator)
        if self.kind == "ratio":
            if self.expression is not None or None in parts:
                raise ValueError(f"metric {self.id!r}: ratio needs numerator and "
                                 "denominator and no expression")
            if any(p.kind == "ratio" for p in parts):
                raise ValueError(f"metric {self.id!r}: nested ratios are not supported")
        elif self.expression is None or parts != (None, None):
            raise ValueError(f"metric {self.id!r}: {self.kind} needs an expression "
                             "and no numerator or denominator")
        return self

    def check(self, dataset: DatasetState) -> None:
        if self.kind == "ratio":
            self.numerator.check(dataset)
            self.denominator.check(dataset)
            return
        expr = self.expression
        if isinstance(expr, ProductOperand):
            fields, allowed = (expr.left, expr.right), NUMERIC
            if self.kind in ("count", "count_distinct"):
                raise ValueError(f"metric {self.id!r}: {self.kind} needs a single column")
        else:
            fields = (expr.field,)
            allowed = {"sum": NUMERIC, "avg": NUMERIC, "min": ORDERED, "max": ORDERED}.get(self.kind)
        for ref in fields:
            actual = dataset.column_type(ref)
            if allowed and actual not in allowed:
                raise ValueError(f"metric {self.id!r}: cannot {self.kind} {actual} column {ref}")


class Filter(Frozen):
    field: FieldRef
    op: FilterOp
    value: Scalar | tuple[Scalar, ...] | None = None

    @model_validator(mode="after")
    def _shape(self):
        many = isinstance(self.value, tuple)
        if self.op in ("is_null", "not_null"):
            valid = self.value is None
        elif self.op in ("in", "not_in"):
            valid = many and len(self.value) > 0
        elif self.op == "between":
            valid = many and len(self.value) == 2
        else:
            valid = self.value is not None and not many
        if not valid:
            raise ValueError(f"filter on {self.field}: invalid value for operator {self.op!r}")
        return self

    def check(self, dataset: DatasetState) -> None:
        kind = dataset.column_type(self.field)
        if self.op in ("gt", "gte", "lt", "lte", "between") and kind not in ORDERED:
            raise ValueError(f"filter on {self.field}: {self.op!r} is invalid for {kind}")
        values = self.value if isinstance(self.value, tuple) else (self.value,)
        for value in values:
            if value is not None and not _matches(value, kind):
                raise ValueError(f"filter on {self.field}: {value!r} does not match column type {kind}")


def _matches(value: object, kind: str) -> bool:
    if kind == "datetime":
        # SQLite reads other ISO forms, such as 20260301, as null or a day number.
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}([ T].*)?", str(value)):
            return False
        try:
            date.fromisoformat(str(value)[:10])
        except ValueError:
            return False
        return isinstance(value, str)
    expected = {"integer": (int,), "float": (int, float), "string": (str,), "boolean": (bool,)}
    return type(value) in expected[kind]


class Dimension(Frozen):
    field: FieldRef
    bucket: Literal["none", "day", "month", "quarter", "year"] = "none"

    def check(self, dataset: DatasetState) -> None:
        kind = dataset.column_type(self.field)
        if self.bucket != "none" and kind != "datetime":
            raise ValueError(f"dimension {self.field}: {self.bucket!r} bucket needs a "
                             f"datetime column, not {kind}")


class Sort(Frozen):
    by: Id | FieldRef  # metric id or a grouped field
    direction: Literal["asc", "desc"] = "asc"


# --- analytical modes ----------------------------------------------------

class NoMode(Frozen):
    kind: Literal["none"] = "none"


class Trend(Frozen):
    kind: Literal["trend"] = "trend"
    flat_tolerance: float = Field(default=1e-9, ge=0)


class Anomaly(Frozen):
    kind: Literal["anomaly"] = "anomaly"
    threshold: float = Field(default=3.5, gt=0)


class Cohort(Frozen):
    label: Id
    filters: tuple[Filter, ...] = ()  # empty means the overall baseline


class Comparison(Frozen):
    """Cohort filters apply on top of Analysis.filters, which both sides share."""

    basis: Literal["segment", "period", "baseline"] = "segment"
    left: Cohort
    right: Cohort
    restore: tuple[Filter, ...] = ()  # shared filters the cohorts replaced

    @model_validator(mode="after")
    def _distinct(self):
        if self.left.label == self.right.label or self.left.filters == self.right.filters:
            raise ValueError("comparison cohorts need distinct labels and filters")
        return self


Mode = Annotated[Union[NoMode, Trend, Anomaly], Field(discriminator="kind")]


# --- execution outputs ---------------------------------------------------

class ExecutedQuery(Frozen):
    sql: Id
    params: tuple[Scalar | None, ...] = ()


class ResultColumn(Frozen):
    name: Id
    type: ColumnType


class ResultReference(Frozen):
    result_id: Id
    dataset_id: Id
    dataset_version: Version
    source_fingerprint: Id
    query_hash: Id
    checksum: Id
    row_count: int = Field(ge=0)
    columns: tuple[ResultColumn, ...] = Field(min_length=1)


class VisualizationRef(Frozen):
    """Placeholder for the #20 spec; the JSON string keeps the payload immutable."""

    type: Literal["kpi", "line", "bar", "table"]
    spec_version: Version = 1
    spec_json: str = "{}"

    @field_validator("spec_json")
    @classmethod
    def _object(cls, value: str) -> str:
        if not isinstance(json.loads(value), dict):
            raise ValueError("spec_json must encode a JSON object")
        return value


# --- analyses, transitions, export ---------------------------------------

class ToolRun(Frozen):
    """Provenance of one analytical tool; JSON strings keep the payload immutable."""

    tool: Id
    method: Id
    version: Id
    parameters_json: str
    result_json: str
    warnings: tuple[str, ...] = ()
    queries: tuple[ExecutedQuery, ...] = ()
    interpretation: tuple[str, ...] = ()


class Analysis(Versioned):
    """A completed, immutable analytical snapshot."""

    analysis_id: Id
    session_id: Id
    dataset_id: Id
    dataset_version: Version
    parent_id: Id | None = None
    question: str = ""
    created_at: datetime = Field(default_factory=_now)
    metrics: tuple[Metric, ...] = Field(min_length=1)
    filters: tuple[Filter, ...] = ()
    dimensions: tuple[Dimension, ...] = ()
    sorts: tuple[Sort, ...] = ()
    limit: int | None = Field(default=None, ge=1)
    mode: Mode = Field(default_factory=NoMode)
    comparison: Comparison | None = None  # combines with any mode
    tool_runs: tuple[ToolRun, ...] = ()
    query: ExecutedQuery
    result: ResultReference
    visualization: VisualizationRef
    relationship_ids: tuple[Id, ...] = ()
    relationship_model_version: Version | None = None

    @model_validator(mode="after")
    def _consistent(self):
        ids = [m.id for m in self.metrics]
        if len(ids) != len(set(ids)):
            raise ValueError("metric ids must be unique within an analysis")
        if self.parent_id == self.analysis_id:
            raise ValueError("an analysis cannot be its own parent")
        if (self.result.dataset_id, self.result.dataset_version) != (
                self.dataset_id, self.dataset_version):
            raise ValueError("result belongs to a different dataset version")
        if self.relationship_ids and self.relationship_model_version is None:
            raise ValueError("relationship_ids need a relationship_model_version")
        grouped = [d.field for d in self.dimensions]
        for sort in self.sorts:
            if sort.by not in (ids if isinstance(sort.by, str) else grouped):
                raise ValueError(f"sort refers to unknown metric or dimension: {sort.by}")
        if self.mode.kind in ("trend", "anomaly") and not grouped:
            raise ValueError(f"{self.mode.kind} mode needs an ordered dimension")
        return self

    def check(self, dataset: DatasetState) -> None:
        """Validate every field reference and type against the dataset."""
        filters = self.filters
        if self.comparison:
            filters += self.comparison.left.filters + self.comparison.right.filters
        for item in (*self.metrics, *filters, *self.dimensions):
            item.check(dataset)


class AnalysisMeta(BaseModel):
    """Mutable presentation state; never affects calculations."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    title: Id
    saved: bool = False


class StateTransition(Versioned):
    """A run of one user action; only a succeeded one points at an Analysis."""

    transition_id: Id
    request_id: Id
    session_id: Id
    parent_id: Id | None = None
    expected_revision: int = Field(ge=0)
    status: Literal["pending", "running", "succeeded", "failed",
                    "clarification", "unsupported"] = "pending"
    analysis_id: Id | None = None
    message: str | None = None
    created_at: datetime = Field(default_factory=_now)

    @model_validator(mode="after")
    def _outcome(self):
        if (self.status == "succeeded") != (self.analysis_id is not None):
            raise ValueError("analysis_id is set if and only if status is 'succeeded'")
        if self.status in ("failed", "clarification", "unsupported") and not self.message:
            raise ValueError(f"status {self.status!r} needs a message")
        return self


class ExportSelection(Versioned):
    session_id: Id
    dataset_id: Id
    dataset_version: Version
    analysis_ids: tuple[Id, ...] = Field(min_length=1)
    report_title: Id

    @field_validator("analysis_ids")
    @classmethod
    def _unique(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(value) != len(set(value)):
            raise ValueError("analysis_ids must be unique")
        return value


class ExplorationSession(Versioned):
    """Validated aggregate. Changes return a new session via the methods below."""

    session_id: Id
    dataset: DatasetState
    analyses: tuple[Analysis, ...] = ()  # parents always precede children
    meta: dict[str, AnalysisMeta] = Field(default_factory=dict)
    current_analysis_id: str | None = None
    revision: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _references(self):
        seen: set[str] = set()
        data = (self.dataset.dataset_id, self.dataset.version)
        for a in self.analyses:
            where = f"analysis {a.analysis_id!r}"
            if a.session_id != self.session_id:
                raise ValueError(f"{where}: cross-session reference to {a.session_id!r}")
            if (a.dataset_id, a.dataset_version) != data:
                raise ValueError(f"{where}: dataset version mismatch, session uses "
                                 f"{data[0]} v{data[1]}")
            if a.analysis_id in seen:
                raise ValueError(f"{where}: duplicate analysis id")
            if a.parent_id is not None and a.parent_id not in seen:
                raise ValueError(f"{where}: parent {a.parent_id!r} is not an earlier "
                                 "analysis of this session")
            a.check(self.dataset)
            seen.add(a.analysis_id)
        if set(self.meta) != seen:
            raise ValueError("metadata must match the session's analyses")
        if self.current_analysis_id is not None and self.current_analysis_id not in seen:
            raise ValueError(f"unknown current analysis {self.current_analysis_id!r}")
        return self

    def _changed(self, **changes) -> ExplorationSession:
        meta = {key: value.model_copy() for key, value in self.meta.items()}
        values = {**dict(self), "meta": meta, "revision": self.revision + 1, **changes}
        return type(self).model_validate(values)

    def with_analysis(self, analysis: Analysis, title: str) -> ExplorationSession:
        """Append a completed snapshot and select it."""
        meta = {key: value.model_copy() for key, value in self.meta.items()}
        meta[analysis.analysis_id] = AnalysisMeta(title=title)
        return self._changed(analyses=(*self.analyses, analysis), meta=meta,
                             current_analysis_id=analysis.analysis_id)

    def select(self, analysis_id: str) -> ExplorationSession:
        return self._changed(current_analysis_id=analysis_id)

    def check_selection(self, selection: ExportSelection) -> None:
        expected = (self.session_id, self.dataset.dataset_id, self.dataset.version)
        if (selection.session_id, selection.dataset_id, selection.dataset_version) != expected:
            raise ValueError("export selection refers to another session or dataset version")
        unknown = [i for i in selection.analysis_ids if i not in self.meta]
        if unknown:
            raise ValueError(f"export selection has unknown analyses: {unknown}")
