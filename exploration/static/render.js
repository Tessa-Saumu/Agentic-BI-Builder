// Draws one analysis view from the shared visualization specification.
import { el, svg } from "./dom.js";

const COLORS = ["#1d63d8", "#c2540a", "#12805c", "#8b3fc4", "#a11212", "#5b6472"];
const WIDTH = 640, HEIGHT = 260, LEFT = 10, TOP = 16, PLOT = 200;

const text = (value) => (value === null ? "(none)" : String(value));

export function render(view) {
  const { spec, columns, rows, total_rows: total } = view;
  const shown = rows.slice(0, spec.reduction.shown_rows);
  const at = (column) => columns.indexOf(column);
  const parts = [];
  if (!total) parts.push(el("p", {}, spec.empty_message));
  else if (spec.type === "kpi") {
    for (const m of spec.measures) {
      parts.push(el("p", { class: "kpi" }, `${text(shown[0][at(m.column)])} ${m.unit}`.trim()),
        el("p", {}, m.label));
    }
  } else if (spec.type !== "table") {
    const cohorts = spec.measures.filter((m) => m.column.includes("__"));
    if (cohorts.length) parts.push(chart(...wide(spec, shown, at, cohorts)));
    else for (const measure of spec.measures) parts.push(chart(spec, shown, at, measure));
  }
  if (shown.length < total) {
    parts.push(el("p", { id: "reduction" },
      `Showing the first ${shown.length} of ${total} rows. Calculations use all rows.`));
  }
  if (total && spec.type !== "kpi") parts.push(table(spec, shown, at));
  parts.push(...insights(view));
  return parts;
}

function insights(view) {
  const list = (id, title, items) => (items.length
    ? [el("section", { id }, el("h2", {}, title), el("ul", {}, ...items.map((i) => el("li", {}, i))))]
    : []);
  const runs = view.details.tool_runs || [];
  return [
    ...list("interpretation", "Interpretation", runs.flatMap((r) => r.interpretation)),
    ...list("statistics", "Statistics", view.spec.statistics.map((s) => `${s.name}: ${text(s.value)}`)),
    ...list("anomalies", "Anomalies", view.spec.annotations.map((a) => a.label)),
    ...list("warnings", "Warnings", runs.flatMap((r) => r.warnings)),
  ];
}

function table(spec, rows, at) {
  const differences = ["absolute_change", "relative_change", "status"]
    .flatMap((c) => [c, `comparison_${c}`])
    .filter((c) => at(c) >= 0 && !spec.measures.some((m) => m.column === c)
      && !spec.dimensions.some((d) => d.column === c))
    .map((column) => ({ column, label: column.replace(/^comparison_/, "").replace("_", " ") }));
  const bound = [...spec.dimensions, ...(spec.series ? [spec.series] : []), ...spec.measures,
    ...differences];
  return el("div", { class: "scroll", tabindex: "0" }, el("table", {},
    el("thead", {}, el("tr", {}, ...bound.map((b) => el("th", { scope: "col" }, b.label)))),
    el("tbody", {}, ...rows.map((row) =>
      el("tr", {}, ...bound.map((b) => el("td", {}, text(row[at(b.column)]))))))));
}

// Turns one column per cohort into one series column, so the cohorts share axes.
function wide(spec, rows, at, cohorts) {
  const x = spec.dimensions[0].column;
  // A second grouping stays its own series next to the cohort.
  const second = spec.series ? at(spec.series.column) : -1;
  const long = rows.flatMap((r) => cohorts.map((m) => {
    const cohort = m.column.slice(m.column.indexOf("__") + 2);
    return [r[at(x)], second < 0 ? cohort : `${text(r[second])} / ${cohort}`, r[at(m.column)]];
  }));
  const columns = [x, "cohort", "value"];
  return [{ ...spec, series: { column: "cohort" } }, long, (c) => columns.indexOf(c),
    { column: "value", label: cohorts.map((m) => m.label).join(" vs ") }];
}

function chart(spec, rows, at, measure) {
  const x = at(spec.dimensions[0].column), y = at(measure.column);
  const series = spec.series ? at(spec.series.column) : -1;
  // A line has no place for a row without an x value; the table still lists it.
  const plotted = spec.type === "line" ? rows.filter((r) => r[x] !== null) : rows;
  const xs = [...new Set(plotted.map((r) => r[x]))];
  const keys = series < 0 ? [null] : [...new Set(plotted.map((r) => r[series]))];
  const values = plotted.map((r) => r[y]).filter((v) => v !== null);
  const low = Math.min(0, ...values), high = Math.max(0, ...values);
  const height = (v) => TOP + PLOT * (1 - (v - low) / (high - low || 1));
  const slot = (WIDTH - 2 * LEFT) / xs.length;
  const marks = [svg("line", { x1: LEFT, x2: WIDTH - LEFT, y1: height(0), y2: height(0), stroke: "#8a93a3" })];
  keys.forEach((key, k) => {
    const color = COLORS[k % COLORS.length];
    let path = "", pen = "M";
    for (const row of plotted.filter((r) => series < 0 || r[series] === key)) {
      const value = row[y];
      if (value === null) { pen = "M"; continue; }
      const index = xs.indexOf(row[x]);
      const flagged = spec.annotations.some((a) => a.kind === "anomaly" && a.at === row[x]
        && (series < 0 || a.series === key));
      if (flagged) {
        marks.push(svg("circle", { class: "anomaly", cx: LEFT + slot * (index + 0.5),
          cy: height(value), r: 7, fill: "none", stroke: "#a11212", "stroke-width": 2 }));
      }
      const label = svg("title", {}, `${text(row[x])}${key === null ? "" : ` / ${key}`}: ${value}`);
      if (spec.type === "bar") {
        const width = (slot * 0.8) / keys.length;
        marks.push(svg("rect", { x: LEFT + slot * (index + 0.1) + width * k, width,
          y: Math.min(height(value), height(0)), height: Math.abs(height(value) - height(0)),
          fill: color }, label));
      } else {
        const cx = LEFT + slot * (index + 0.5);
        path += `${pen}${cx},${height(value)} `;
        pen = "L";
        marks.push(svg("circle", { cx, cy: height(value), r: 3, fill: color }, label));
      }
    }
    if (path) marks.push(svg("path", { d: path, fill: "none", stroke: color, "stroke-width": 2 }));
  });
  const every = Math.ceil(xs.length / 8);
  xs.forEach((value, i) => {
    if (i % every === 0) {
      marks.push(svg("text", { x: LEFT + slot * (i + 0.5), y: HEIGHT - 20, "text-anchor": "middle" },
        text(value).slice(0, 14)));
    }
  });
  marks.push(svg("text", { x: LEFT, y: 11 }, `${measure.label} (max ${high})`));
  const legend = series < 0 ? null : el("p", {}, ...keys.map((key, k) =>
    el("span", { style: `color:${COLORS[k % COLORS.length]};margin-right:1rem` }, `■ ${text(key)}`)));
  return el("figure", {}, svg("svg", { viewBox: `0 0 ${WIDTH} ${HEIGHT}`, role: "img",
    "aria-label": `${spec.type} chart of ${measure.label}; values are in the table below` }, ...marks), legend);
}

export function details(view) {
  const d = view.details;
  const field = (f) => `${f.table}.${f.column}`;
  const operand = (e) => (e.kind === "product" ? `${field(e.left)} * ${field(e.right)}` : field(e.field));
  const metric = (m) => (m.kind === "ratio"
    ? `${metric(m.numerator)} / ${metric(m.denominator)}` : `${m.kind}(${operand(m.expression)})`);
  const lines = [
    ["Metrics", d.metrics.map((m) => `${m.name} = ${metric(m)}`)],
    ["Filters", d.filters.map((f) => `${field(f.field)} ${f.op} ${JSON.stringify(f.value)}`)],
    ["Grouping", d.dimensions.map((g) => field(g.field) + (g.bucket === "none" ? "" : ` by ${g.bucket}`))],
    ["Comparison", d.comparison ? [d.comparison.left, d.comparison.right].map((c) =>
      `${c.label}: ${c.filters.map((f) => `${field(f.field)} ${f.op} ${JSON.stringify(f.value)}`)
        .join(" and ") || "all rows"}`) : []],
    ["Source tables", d.source_tables],
    ["Parent lineage", d.lineage.map((p) => p.title)],
  ];
  return el("details", {}, el("summary", {}, "Details"),
    el("dl", {}, ...lines.flatMap(([name, items]) =>
      [el("dt", {}, name), el("dd", {}, items.join("; ") || "none")])),
    el("pre", {}, `${d.query.sql}\nparameters: ${JSON.stringify(d.query.params)}`));
}
