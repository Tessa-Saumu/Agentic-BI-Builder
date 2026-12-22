// The full exploration tree; parents always precede their children.
import { el } from "./dom.js";

export function tree(nodes, currentId, open) {
  const list = (parentId) => {
    const children = nodes.filter((n) => n.parent_id === parentId);
    if (!children.length) return null;
    return el("ul", {}, ...children.map((n) => el("li", {},
      el("button", { type: "button", "data-id": n.analysis_id,
        "aria-current": String(n.analysis_id === currentId), onclick: () => open(n.analysis_id) },
        `${n.saved ? "★ " : ""}${n.title}${n.saved ? " (saved)" : ""}`),
      list(n.analysis_id))));
  };
  return list(null) ?? el("p", {}, "No analyses yet.");
}
