"""Which confirmed many-to-one joins a query needs, without multiplying facts.

Every join goes from the metrics' table toward a unique key, so each fact row
matches at most one row per joined table.
"""
from __future__ import annotations

from typing import Iterable

from exploration.relationships import Relationship, RelationshipModel


class MissingJoin(ValueError):
    """No single confirmed path exists; the user has to decide."""


def join_path(model: RelationshipModel | None, root: str,
              targets: Iterable[str]) -> tuple[Relationship, ...]:
    """The relationships from `root` to every target, parents before children."""
    wanted = sorted(set(targets) - {root})
    if not wanted:
        return ()
    if model is None:
        raise MissingJoin("This dataset has no relationships between tables.")
    confirmed = [r for r in model.relationships if r.status == "confirmed"]
    joins: dict[str, Relationship] = {}
    for target in wanted:
        paths = _paths(confirmed, root, target)
        if len(paths) > 1:
            raise MissingJoin(f"More than one confirmed path leads from {root!r} to "
                              f"{target!r}. Reject one of the relationships.")
        if not paths:
            _refuse(model, confirmed, root, target)
        joins.update({r.id: r for r in paths[0]})
    return tuple(joins.values())


def _paths(relationships, start: str, target: str, seen=()) -> list[tuple]:
    if start == target:
        return [()]
    return [(r, *rest) for r in relationships
            if r.from_field.table == start and r.to_field.table not in (*seen, start)
            for rest in _paths(relationships, r.to_field.table, target, (*seen, start))]


def _refuse(model, confirmed, root: str, target: str) -> None:
    if _paths(confirmed, target, root):
        raise ValueError(f"Joining {target!r} to {root!r} would repeat {root!r} rows and "
                         f"inflate the metric, so this combination is not supported.")
    live = [r for r in model.relationships if r.status != "rejected"]
    pending = _paths(live, root, target)
    if pending:
        needed = ", ".join(r.id for r in pending[0] if r.status != "confirmed")
        raise MissingJoin(f"Confirm the relationship {needed} to use {target!r}.")
    reasons = " ".join(d.message for d in model.diagnostics
                       if d.code in ("many_to_many", "duplicate_key", "composite_key")
                       and f"{target}." in d.message)
    raise MissingJoin(f"No confirmed relationship links {root!r} to {target!r}. "
                      f"{reasons}".strip())
