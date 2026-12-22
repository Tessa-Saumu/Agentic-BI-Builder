// Review panel for inferred relationships; buttons keep focus across updates.
import { get, post } from "./api.js";
import { el } from "./dom.js";

export async function review(panel, base, status) {
  const url = `${base}/relationships`;
  const draw = (model) => {
    panel.hidden = !model;
    if (!model) return panel.replaceChildren();
    const focused = document.activeElement?.dataset?.action;
    const button = (link, verb, label) => el("button", {
      type: "button", "data-action": `${verb} ${link.id}`, "aria-label": `${label} ${link.id}`,
      onclick: async () => {
        try {
          draw((await post(url, { relationship_id: link.id, status: verb, expected_version: model.version })).model);
          status("");
        } catch (error) {
          status(error.message, true);
          draw((await get(url)).model);
        }
      } }, label);
    panel.replaceChildren(
      el("h2", {}, `Relationships (version ${model.version})`),
      el("p", {}, "Analyses use only the main table; unconfirmed relationships are never used."),
      el("ul", {}, ...model.relationships.map((link) => el("li", {},
        `${link.id} (many to one, ${link.status}). Confidence ${link.evidence.confidence}, ` +
        `overlap ${link.evidence.overlap}, unmatched rows ${link.evidence.orphan_rows}, ` +
        `empty rows ${link.evidence.null_rows}. `,
        button(link, "confirmed", "Confirm"), " ", button(link, "rejected", "Reject")))),
      el("ul", { "aria-label": "Diagnostics" }, ...model.diagnostics.map((d) => el("li", {}, d.message))));
    if (focused) panel.querySelector(`[data-action="${focused}"]`)?.focus();
  };
  draw((await get(url)).model);
}
