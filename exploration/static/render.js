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
    for (const measure of spec.measures) parts.push(chart(spec, shown, at, measure));
  }
  if (shown.length < total) {
    parts.push(el("p", { id: "reduction" },
      `Showing the first ${shown.length} of ${total} rows. Calculations use all rows.`));
  }
  if (total && spec.type !== "kpi") parts.push(table(spec, shown, at));
  return parts;
}

function table(spec, rows, at) {
  const bound = [...spec.dimensions, ...(spec.series ? [spec.series] : []), ...spec.measures];
  return el("div", { class: "scroll", tabindex: "0" }, el("table", {},
    el("thead", {}, el("tr", {}, ...bound.map((b) => el("th", { scope: "col" }, b.label)))),
    el("tbody", {}, ...rows.map((row) =>
      el("tr", {}, ...bound.map((b) => el("td", {}, text(row[at(b.column)]))))))));
}

function chart(spec, rows, at, measure) {
  const x = at(spec.dimensions[0].column), y = at(measure.column);
  const series = spec.series ? at(spec.series.column) : -1;
  const xs = [...new Set(rows.map((r) => r[x]))];
  const keys = series < 0 ? [null] : [...new Set(rows.map((r) => r[series]))];
  const values = rows.map((r) => r[y]).filter((v) => v !== null);
  const low = Math.min(0, ...values), high = Math.max(0, ...values);
  const height = (v) => TOP + PLOT * (1 - (v - low) / (high - low || 1));
  const slot = (WIDTH - 2 * LEFT) / xs.length;
  const marks = [svg("line", { x1: LEFT, x2: WIDTH - LEFT, y1: height(0), y2: height(0), stroke: "#8a93a3" })];
  keys.forEach((key, k) => {
    const color = COLORS[k % COLORS.length];
    let path = "", pen = "M";
    for (const row of rows.filter((r) => series < 0 || r[series] === key)) {
      const value = row[y];
      if (value === null) { pen = "M"; continue; }
      const index = xs.indexOf(row[x]);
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
    ["Source tables", d.source_tables],
    ["Parent lineage", d.lineage.map((p) => p.title)],
  ];
  return el("details", {}, el("summary", {}, "Details"),
    el("dl", {}, ...lines.flatMap(([name, items]) =>
      [el("dt", {}, name), el("dd", {}, items.join("; ") || "none")])),
    el("pre", {}, `${d.query.sql}\nparameters: ${JSON.stringify(d.query.params)}`));
}
