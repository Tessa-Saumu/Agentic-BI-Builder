"""Serialise a mapped export (several tables, several measures per visual) as PBIP.

The v1 serialiser is left untouched; fixed templates and schemas are shared with it.
"""
from __future__ import annotations

import csv
import json
import re
import shutil
from pathlib import Path
from typing import Iterable, Sequence

from pbir.analysis_adapter import ExportModel, MappedTable, MappedVisual
from pbir.compiler import templates as fixed
from pbir.compiler.tmdl import _build_page_json, _build_pages_json
from pbir.compiler.visual_json import (_VISUAL_CONTAINER_SCHEMA, _filter_type,
                                       _local_filter_id)
from pbir.models.common import new_guid
from pbir.models.field_ref import column_projection, measure_projection, sort_entry
from pbir.models.page import Page

PARAMETER = "SourceFolder"
DEFAULT_FOLDER = r"C:\PowerBI\export"
_TYPES = {"integer": ("int64", "Int64.Type"), "float": ("double", "type number"),
          "datetime": ("dateTime", "type datetime"), "string": ("string", "type text"),
          "boolean": ("string", "type text")}
_VISUALS = {"kpi": "cardVisual", "bar": "clusteredColumnChart", "line": "lineChart",
            "table": "tableEx"}


class InvalidExport(ValueError):
    """The mapped model or the written project is incomplete."""


def quote_name(name: str) -> str:
    """TMDL object name: quoted unless a plain identifier, quotes doubled."""
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        return name
    return "'" + name.replace("'", "''") + "'"


def _m(value: str) -> str:
    return value.replace("#(", "#(#)(").replace('"', '""')  # "#(" starts an M escape


def project_name(title: str) -> str:
    return re.sub(r'[^\w \-\']+', "_", title).strip(" ._")[:24].strip() or "report"


def data_file(table: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", table)[:60] + ".csv"


def validate(model: ExportModel) -> None:
    tables = {t.name: t for t in model.tables}
    files = [data_file(t).casefold() for t in tables]
    measures = [m.name.casefold() for t in model.tables for m in t.measures]
    ids = [v.visual_id for v in model.visuals]
    for label, names in (("table file", files), ("measure", measures), ("visual", ids)):
        if len(names) != len(set(names)):
            raise InvalidExport(f"duplicate {label} identifiers")
    if len(tables) != len(model.tables) or not model.visuals:
        raise InvalidExport("tables must be unique and at least one visual is required")
    for table in model.tables:
        if len({c.casefold() for c, _ in table.columns}) != len(table.columns):
            raise InvalidExport(f"table {table.name}: duplicate column names")
        bad = [c for c, kind in table.columns if kind not in _TYPES]
        if bad or (table.rows is not None
                   and any(len(r) != len(table.columns) for r in table.rows)):
            raise InvalidExport(f"table {table.name}: invalid column types or row widths")
    for visual in model.visuals:
        table = tables.get(visual.table)
        if table is None:
            raise InvalidExport(f"{visual.analysis_id}: unknown table {visual.table}")
        used = [c for c in (visual.category, visual.series, *visual.columns) if c]
        used += [name for name, is_measure, _ in visual.sort if not is_measure]
        own = {m.name for m in table.measures}
        missing = []
        for name in used:
            owner, column = visual.column(name)
            if column not in {c for c, _ in getattr(tables.get(owner), "columns", ())}:
                missing.append(name)
        missing += [m for m in visual.measures if m not in own]
        if missing or not (visual.measures or visual.columns):
            raise InvalidExport(f"{visual.analysis_id}: unbound fields {missing}")


# --- semantic model ---------------------------------------------------------

def table_tmdl(table: MappedTable) -> str:
    lines = [f"table {quote_name(table.name)}", f"\tlineageTag: {new_guid()}", ""]
    for measure in table.measures:
        lines += [f"\tmeasure {quote_name(measure.name)} = {measure.dax}",
                  f"\t\tlineageTag: {new_guid()}", ""]
    for name, kind in table.columns:
        source = f'"{name.replace(chr(34), chr(34) * 2)}"' if name != name.strip() or '"' in name else name
        lines += [f"\tcolumn {quote_name(name)}", f"\t\tdataType: {_TYPES[kind][0]}",
                  f"\t\tlineageTag: {new_guid()}", "\t\tsummarizeBy: none",
                  f"\t\tsourceColumn: {source}", "",
                  "\t\tannotation SummarizationSetBy = User", ""]
    names = ", ".join(f'"{_m(c)}"' for c, _ in table.columns)
    types = ", ".join(f'{{"{_m(c)}", {_TYPES[k][1]}}}' for c, k in table.columns)
    path = f'{PARAMETER} & "\\data\\{data_file(table.name)}"'
    query = [
        "let",
        f"    Source = Csv.Document(File.Contents({path}), [Delimiter=\",\", "
        f"Columns={len(table.columns)}, Encoding=65001, QuoteStyle=QuoteStyle.Csv]),",
        '    #"Promoted Headers" = Table.PromoteHeaders(Source, [PromoteAllScalars=true]),',
        f'    #"Blanks" = Table.ReplaceValue(#"Promoted Headers", "", null, '
        f"Replacer.ReplaceValue, {{{names}}}),",
        f'    #"Changed Type" = Table.TransformColumnTypes(#"Blanks", {{{types}}}, "en-US")',
        "in",
        '    #"Changed Type"',
    ]
    lines += [f"\tpartition {quote_name(table.name)} = m", "\t\tmode: import", "\t\tsource ="]
    lines += [f"\t\t\t\t{line}" for line in query] + [""]
    for key, value in table.annotations.items():
        lines += [f"\tannotation Export_{key} = {' '.join(value.split())}", ""]
    lines += ["\tannotation PBI_ResultType = Table", ""]
    return "\n".join(lines)


def expressions_tmdl() -> str:
    return (f'expression {PARAMETER} = "{_m(DEFAULT_FOLDER)}" meta [IsParameterQuery=true, '
            'Type="Text", IsParameterQueryRequired=true]\n'
            f"\tlineageTag: {new_guid()}\n\n\tannotation PBI_ResultType = Text\n")


def model_tmdl(tables: Sequence[MappedTable]) -> str:
    names = [t.name for t in tables]
    lines = ["model Model", "\tculture: en-US",
             "\tdefaultPowerBIDataSourceVersion: powerBI_V3", "\tsourceQueryCulture: en-US",
             "\tdataAccessOptions", "\t\tlegacyRedirects", "\t\treturnErrorValuesAsNull", "",
             f"annotation PBI_QueryOrder = {json.dumps([PARAMETER, *names])}",
             "annotation __PBI_TimeIntelligenceEnabled = 0",
             'annotation PBI_ProTooling = ["DevMode"]', ""]
    lines += [f"ref table {quote_name(n)}" for n in names]
    return "\n".join([*lines, "", "ref cultureInfo en-US", ""])


def relationships_tmdl(relationships) -> str:
    """Many side to one side, filtering in one direction."""
    def column(ref) -> str:
        return f"{quote_name(ref.table)}.{quote_name(ref.column)}"

    return "\n".join(
        f"relationship {new_guid()}\n\tcrossFilteringBehavior: oneDirection\n"
        f"\tfromColumn: {column(r.from_field)}\n\ttoColumn: {column(r.to_field)}\n"
        for r in relationships)


# --- report -----------------------------------------------------------------

def visual_json(visual: MappedVisual, position: dict) -> dict:
    entity = visual.table
    measures = [measure_projection(entity, m) for m in visual.measures]
    if visual.chart == "kpi":
        state = {"Data": {"projections": measures}}
    elif visual.chart == "table":
        state = {"Values": {"projections":
                            [column_projection(*visual.column(c)) for c in visual.columns] + measures}}
    else:
        state = {"Category": {"projections": [
            column_projection(*visual.column(visual.category), active=True)]},
            "Y": {"projections": measures}}
        if visual.series:
            state["Series"] = {"projections": [column_projection(*visual.column(visual.series))]}
    query: dict = {"queryState": state}
    sorts = visual.sort or (((visual.category, False, "asc"),) if visual.category else ())
    if sorts:
        query["sortDefinition"] = {"sort": [sort_entry(
            *((entity, name) if is_measure else visual.column(name)), is_measure=is_measure,
            direction="Ascending" if direction == "asc" else "Descending")
            for name, is_measure, direction in sorts], "isDefaultSort": False}
    fields = [p["field"] for role in state.values() for p in role["projections"]]
    title = "'" + visual.title.replace("'", "''") + "'"
    return {
        "$schema": _VISUAL_CONTAINER_SCHEMA, "name": visual.visual_id, "position": position,
        "visual": {
            "visualType": _VISUALS[visual.chart], "query": query, "objects": {},
            "visualContainerObjects": {"title": [{"properties": {
                "show": {"expr": {"Literal": {"Value": "true"}}},
                "text": {"expr": {"Literal": {"Value": title}}}},
                "selector": {"id": "default"}}]},
            "drillFilterOtherVisuals": True},
        "filterConfig": {"filters": [
            {"name": _local_filter_id(visual.visual_id, i), "field": f, "type": _filter_type(f)}
            for i, f in enumerate(fields)]},
    }


def pages(model: ExportModel) -> list[tuple[Page, list[MappedVisual]]]:
    """One page per analysis, in selection order."""
    grouped: dict[str, list[MappedVisual]] = {}
    for visual in model.visuals:
        grouped.setdefault(visual.analysis_id, []).append(visual)
    return [(Page(page_id=f"page_{i}_{v[0].visual_id[2:]}", display_name=v[0].title[:100]), v)
            for i, v in enumerate(grouped.values(), start=1)]


# --- writing ----------------------------------------------------------------

def _write(path: Path, content: str | dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, dict):
        content = json.dumps(content, indent=2, ensure_ascii=False)
    path.write_text(content, encoding="utf-8")


def _write_csv(path: Path, header: Sequence[str], rows: Iterable[Sequence]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)


def write_curated(model: ExportModel, name: str, root: Path, read_table) -> None:
    """Write the whole project under `root`; `read_table(name)` yields source rows."""
    validate(model)
    report, semantic = root / f"{name}.Report", root / f"{name}.SemanticModel"
    _write(root / f"{name}.pbip", fixed._pbip_root_json(report.name))
    _write(report / ".platform", fixed._platform_json("Report", name, new_guid()))
    _write(report / "definition.pbir", fixed._definition_pbir_json(semantic.name))
    _write(report / "definition" / "report.json", fixed._report_json())
    _write(report / "definition" / "version.json", fixed._version_json())
    for relative, asset in fixed._theme_assets().items():
        target = report / "StaticResources" / "SharedResources" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(asset, target)
    laid_out = pages(model)
    folder = report / "definition" / "pages"
    _write(folder / "pages.json", _build_pages_json([p for p, _ in laid_out]))
    manifest = []
    for page, visuals in laid_out:
        _write(folder / page.page_id / "page.json", _build_page_json(page))
        height = 680 // len(visuals)
        for i, visual in enumerate(visuals):
            position = {"x": 20, "y": 20 + i * height, "z": i, "height": height - 10,
                        "width": 1240, "tabOrder": i}
            _write(folder / page.page_id / "visuals" / visual.visual_id / "visual.json",
                   visual_json(visual, position))
            manifest.append({"analysis_id": visual.analysis_id, "title": visual.title,
                             "page": page.page_id, "visual": visual.visual_id,
                             "table": visual.table, "route": visual.route})
    _write(semantic / ".platform", fixed._platform_json("SemanticModel", name, new_guid()))
    _write(semantic / "definition.pbism", fixed._definition_pbism_json())
    definition = semantic / "definition"
    _write(definition / "database.tmdl", fixed._DATABASE_TMDL)
    _write(definition / "model.tmdl", model_tmdl(model.tables))
    _write(definition / "expressions.tmdl", expressions_tmdl())
    if model.relationships:
        _write(definition / "relationships.tmdl", relationships_tmdl(model.relationships))
    for table in model.tables:
        _write(definition / "tables" / data_file(table.name).replace(".csv", ".tmdl"),
               table_tmdl(table))
        _write_csv(root / "data" / data_file(table.name), [c for c, _ in table.columns],
                   table.rows if table.rows is not None else read_table(table.name))
    _write(root / "manifest.json", {
        "visuals": manifest,
        "tables": [{"name": t.name, "kind": t.kind, "file": f"data/{data_file(t.name)}"}
                   for t in model.tables],
        "relationships": [r.id for r in model.relationships]})
    _write(root / "README.txt", _readme(name))


def _readme(name: str) -> str:
    return f"""Opening this export

1. Extract the whole zip to a folder. A short path such as {DEFAULT_FOLDER} is safest.
2. Open {name}.pbip in Power BI Desktop.
3. Home > Transform data > Edit parameters. Set SourceFolder to the folder you
   extracted to (the one that contains the data folder), without a trailing backslash.
   You can also edit {name}.SemanticModel\\definition\\expressions.tmdl before opening.
4. Choose Apply changes, then Refresh.

The data folder holds one CSV file per table; all of them load through SourceFolder.
Live visuals calculate from the source CSV files with DAX. Related source tables
use many-to-one, single-direction relationships; snapshot tables are not related.
Visuals marked "(snapshot)" show the saved result exactly and do not recalculate
from the source; export again after the data changes. manifest.json lists which
route each analysis took.
"""
