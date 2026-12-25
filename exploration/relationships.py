"""Pure detection and validation of single-column many-to-one relationships."""
from __future__ import annotations

from itertools import combinations
from typing import Literal, Mapping

from pydantic import Field

from exploration.models import FieldRef, Frozen, Versioned

KEY_TYPES = ("integer", "string", "datetime")
MIN_OVERLAP = 0.5
STRUCTURAL = ("disconnected_table", "cycle", "ambiguous_path")
Tables = Mapping[str, Mapping[str, tuple[str, list]]]  # table -> column -> (type, values)


class Evidence(Frozen):
    overlap: float  # share of distinct non-null source values found in the key
    orphan_rows: int
    null_rows: int
    name_match: bool
    confidence: float = Field(ge=0, le=1)


class Relationship(Frozen):
    id: str
    from_field: FieldRef
    to_field: FieldRef
    cardinality: Literal["many_to_one"] = "many_to_one"
    status: Literal["candidate", "confirmed", "rejected"] = "candidate"
    evidence: Evidence


class Diagnostic(Frozen):
    code: str
    message: str


class RelationshipModel(Versioned):
    version: int = Field(ge=1)
    tables: tuple[str, ...]
    relationships: tuple[Relationship, ...] = ()
    diagnostics: tuple[Diagnostic, ...] = ()


def detect(tables: Tables) -> RelationshipModel:
    """Version 1: every candidate, unconfirmed, with diagnostics."""
    found, problems = [], {}
    for (child, columns), (parent, keys) in ((a, b) for a in tables.items()
                                             for b in tables.items() if a[0] != b[0]):
        for name, (kind, values) in columns.items():
            present = [v for v in values if v is not None]
            for key, (key_kind, key_values) in keys.items():
                if kind != key_kind or kind not in KEY_TYPES or not present:
                    continue
                distinct, targets = set(present), set(key_values)
                overlap = len(distinct & targets) / len(distinct)
                if overlap < MIN_OVERLAP:
                    continue
                source, target = f"{child}.{name}", f"{parent}.{key}"
                if not _unique(key_values):
                    _explain(problems, tables, child, name, parent, key)
                    continue
                match = name.lower() in (key.lower(), f"{_singular(parent)}_{key}".lower())
                orphans = sum(v not in targets for v in present)
                nulls = len(values) - len(present)
                found.append(Relationship(
                    id=f"{source}->{target}", from_field=FieldRef(table=child, column=name),
                    to_field=FieldRef(table=parent, column=key),
                    evidence=Evidence(overlap=round(overlap, 4), orphan_rows=orphans,
                                      null_rows=nulls, name_match=match,
                                      confidence=round(0.8 * overlap + 0.2 * match, 4))))
                if orphans:
                    problems[("orphan_keys", source, target)] = (
                        f"{orphans} row(s) of {source} have no match in {target}.")
                if nulls:
                    problems[("nullable_key", source, target)] = (
                        f"{nulls} row(s) of {source} are empty.")
    model = RelationshipModel(
        version=1, tables=tuple(tables), relationships=tuple(found),
        diagnostics=tuple(Diagnostic(code=k[0], message=m) for k, m in problems.items()))
    return _restructure(model)


def decide(model: RelationshipModel, relationship_id: str,
           status: Literal["confirmed", "rejected"]) -> RelationshipModel:
    """The next version; confirmed relationships stay acyclic and unambiguous."""
    chosen = next((r for r in model.relationships if r.id == relationship_id), None)
    if chosen is None:
        raise KeyError(relationship_id)
    changed = tuple(r.model_copy(update={"status": status}) if r is chosen else r
                    for r in model.relationships)
    if status == "confirmed":
        confirmed = [r for r in changed if r.status == "confirmed"]
        sources = [r.from_field for r in confirmed]
        problems = relationship_problems(confirmed)
        if problems or len(sources) != len(set(sources)):
            reason = problems[0].message if problems else "the column already references a key"
            raise ValueError(f"cannot confirm {relationship_id}: {reason} "
                             "Reject the other relationship first.")
    return _restructure(model.model_copy(update={
        "version": model.version + 1, "relationships": changed}))


def fact_table(model: RelationshipModel, row_counts: Mapping[str, int]) -> str:
    """The table with most outgoing candidates, then most rows."""
    outgoing = [r.from_field.table for r in model.relationships]
    return max(row_counts, key=lambda t: (outgoing.count(t), row_counts[t]))


def _restructure(model: RelationshipModel) -> RelationshipModel:
    live = [r for r in model.relationships if r.status != "rejected"]
    linked = {t for r in live for t in (r.from_field.table, r.to_field.table)}
    lonely = [Diagnostic(code="disconnected_table",
                         message=f"Table {t!r} has no relationship.")
              for t in model.tables if t not in linked]
    kept = tuple(d for d in model.diagnostics if d.code not in STRUCTURAL)
    return model.model_copy(update={"diagnostics": (*kept, *lonely, *relationship_problems(live))})


def relationship_problems(relationships: list[Relationship]) -> list[Diagnostic]:
    edges: dict[str, list[str]] = {}
    for r in relationships:
        edges.setdefault(r.from_field.table, []).append(r.to_field.table)
    problems = {}
    for start in edges:
        reached: set[str] = set()
        stack = [(start, (start,))]
        while stack:
            table, path = stack.pop()
            for following in edges.get(table, ()):
                if following in path:
                    problems["cycle"] = f"Relationships form a cycle through {following!r}."
                elif following in reached:
                    problems["ambiguous_path"] = (
                        f"More than one path leads from {start!r} to {following!r}.")
                else:
                    reached.add(following)
                    stack.append((following, (*path, following)))
    return [Diagnostic(code=c, message=m) for c, m in problems.items()]


def _explain(problems, tables: Tables, child: str, name: str, parent: str, key: str) -> None:
    """Say why a same-named, key-like column cannot be a relationship target."""
    if name.lower() != key.lower() or not key.lower().endswith(("_id", "_code")):
        return
    source, target = f"{child}.{name}", f"{parent}.{key}"
    if key.lower().rsplit("_", 1)[0] == _singular(parent):
        others = [c for c in tables[parent] if c != key and c.lower().endswith(("_id", "_code"))]
        composite = any(_unique(list(zip(tables[parent][a][1], tables[parent][b][1])))
                        for a, b in combinations((key, *others), 2))
        if composite:
            problems[("composite_key", target)] = (
                f"{target} is unique only with another column; composite keys are not supported.")
        problems[("duplicate_key", target)] = (
            f"{target} has duplicate or empty values, so {source} cannot reference it.")
    elif key.lower().rsplit("_", 1)[0] != _singular(child):
        pair = tuple(sorted((source, target)))
        problems[("many_to_many", pair)] = (
            f"{pair[0]} and {pair[1]} both repeat; many-to-many relationships are not supported.")


def _unique(values: list) -> bool:
    return bool(values) and None not in values and len(set(values)) == len(values)


def _singular(table: str) -> str:
    name = table.lower()
    if name.endswith("ies"):
        return name[:-3] + "y"
    return name[:-1] if name.endswith("s") else name
