// Saved analyses: curate, order and export an explicit selection.
import { finished, post } from "./api.js";
import { el } from "./dom.js";

let owner = "";
let order = [];             // saved ids in export order
const picked = new Set();
let report = "My report";
let exporting = false;      // the panel is redrawn while an export runs
let outcome = null;         // the last export result or failure
let downloadable = false;   // a failed export keeps the previous download
let repaint = () => {};     // redraws the panel of the session now on screen

export function saved(container, context) {
  const { sessionId, session } = context;
  if (sessionId !== owner) {
    owner = sessionId;
    order = [];
    picked.clear();
    outcome = null;
    downloadable = false;
  }
  const nodes = new Map(session.analyses.filter((n) => n.saved).map((n) => [n.analysis_id, n]));
  order = [...order.filter((id) => nodes.has(id)), ...[...nodes.keys()].filter((id) => !order.includes(id))];
  for (const id of picked) if (!nodes.has(id)) picked.delete(id);
  const redraw = () => saved(container, context);
  repaint = redraw;
  const move = (index, step) => {
    [order[index], order[index + step]] = [order[index + step], order[index]];
    redraw();
  };
  const item = (id, index) => {
    const node = nodes.get(id);
    const box = el("input", { type: "checkbox", "aria-label": `Export ${node.title}`, onchange: () => {
      if (box.checked) picked.add(id); else picked.delete(id);
      redraw();
    } });
    box.checked = picked.has(id);
    const name = el("input", { "aria-label": `Saved name of ${node.title}`, value: node.title,
      required: "", maxlength: "200" });
    const button = (label, action, disabled = false) => {
      const made = el("button", { type: "button", "aria-label": `${label} ${node.title}`, onclick: action }, label);
      made.disabled = disabled;
      return made;
    };
    return el("li", { "data-saved": id }, box,
      el("form", { onsubmit: (event) => {
        event.preventDefault();
        context.update(id, "rename", { title: name.value });
      } }, name, el("button", {}, "Save name")),
      button("Open", () => context.open(id)),
      button("Remove", () => context.update(id, "unpin")),
      button("Up", () => move(index, -1), index === 0),
      button("Down", () => move(index, 1), index === order.length - 1));
  };
  const title = el("input", { id: "report-title", value: report, maxlength: "200", required: "",
    oninput: (event) => { report = event.target.value; } });
  const submit = el("button", {}, "Export selected");
  submit.disabled = exporting || !picked.size;
  container.replaceChildren(el("h2", {}, "Saved"),
    order.length ? el("ol", {}, ...order.map(item)) : el("p", {}, "Pin an analysis to export it."),
    el("form", { id: "export", onsubmit: async (event) => {
      event.preventDefault();
      if (exporting) return;
      exporting = true;
      outcome = { message: "Exporting..." };
      redraw();
      const ids = order.filter((id) => picked.has(id));
      let finishedOutcome;
      let succeeded = false;
      try {
        const job = await finished(await post(`/api/sessions/${sessionId}/exports`, {
          session_id: sessionId, parent_analysis_id: ids[0], analysis_ids: ids, report_title: report,
          request_id: crypto.randomUUID(), expected_revision: context.revision() }));
        if (job.status === "failed") throw new Error(job.error.message);
        finishedOutcome = job.result;
        succeeded = Boolean(job.result.spec_id);
      } catch (error) {
        finishedOutcome = { message: `Export failed: ${error.message} Use Export selected to retry.` };
      }
      exporting = false;
      // Another dataset may have been uploaded meanwhile.
      if (owner !== sessionId) return repaint(); // re-enables its Export button
      outcome = finishedOutcome;
      if (succeeded) downloadable = true;
      redraw();
    } }, el("label", { for: "report-title" }, "Report title"), title, submit),
    result(sessionId, nodes));
}

function result(sessionId, nodes) {
  const box = el("div", { id: "export-result", role: "status" });
  if (downloadable) {
    box.append(el("a", { href: `/api/sessions/${sessionId}/exports/download`, download: "" },
      "Download Power BI project (.zip)"), el("br"));
  }
  if (!outcome) return box;
  if (outcome.message) box.append(outcome.message);
  else if (outcome.diagnostics.length) {
    box.append(el("p", { class: "error" }, "Export blocked. Change the selection and try again."),
      el("ul", {}, ...outcome.diagnostics.map((d) =>
        el("li", {}, `${nodes.get(d.analysis_id)?.title ?? d.analysis_id}: ${d.reason}`))));
  } else {
    box.append(el("a", { href: `/api/sessions/${sessionId}/exports/specs/${outcome.spec_id}` },
      `Export specification for ${outcome.analysis_ids.length} analyses`));
  }
  return box;
}
