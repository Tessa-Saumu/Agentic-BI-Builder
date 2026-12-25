// State and event wiring. The session id lives in the URL hash.
import { finished, get, post, upload } from "./api.js";
import { el } from "./dom.js";
import { saved } from "./export.js";
import { details, render } from "./render.js";
import { review } from "./relationships.js";
import { tree } from "./tree.js";

const $ = (id) => document.getElementById(id);
let sessionId = location.hash.slice(1);
let session = null;
let chosen = null;          // the newest explicit selection
let running = false;        // one follow-up at a time
let writes = Promise.resolve(); // changes run one at a time, so revisions stay current

const base = () => `/api/sessions/${sessionId}`;
const nodeUrl = (id) => `${base()}/analyses/${id}`;

function status(message, failed = false) {
  $("status").textContent = message;
  $("status").className = failed ? "error" : "";
}

function change(action) {
  writes = writes.then(action).catch(async (error) => {
    status(error.message, true);
    session = await get(base()).catch(() => session); // pick up the current revision
  });
  return writes;
}

function drawTree() {
  const focused = document.activeElement?.dataset?.id;
  // Replacing identical buttons would swallow a click that is in progress.
  const next = tree(session.analyses, chosen, open);
  if (!$("tree").firstElementChild?.isEqualNode(next)) $("tree").replaceChildren(next);
  if (focused) $("tree").querySelector(`[data-id="${focused}"]`)?.focus();
  $("ask").querySelector("button").disabled = running || !chosen;
  saved($("saved"), { sessionId, session, open, update, revision: () => session.revision });
}

async function show(id) {
  status("Loading analysis...");
  try {
    const view = await get(nodeUrl(id));
    if (id !== chosen) return;
    $("analysis").replaceChildren(el("h1", {}, view.node.title), actions(view.node),
      ...render(view), details(view));
    status("");
  } catch (error) {
    if (id === chosen) status(error.message, true);
  }
}

function open(id) {
  chosen = id;
  drawTree();
  show(id);
  const owner = sessionId;
  change(async () => {
    if (id !== chosen || owner !== sessionId) return;
    const select = () => post(`${base()}/select`,
      { analysis_id: id, expected_revision: session.revision });
    // A follow-up may have finished meanwhile: refresh the revision and try once more.
    session = await select().catch(async () => {
      session = await get(base());
      return select();
    });
    drawTree();
  });
}

function update(id, verb, body) {
  change(async () => {
    session = await post(`${nodeUrl(id)}/${verb}`, body);
    drawTree();
    if (id === chosen) await show(id);
  });
}

function actions(node) {
  const title = el("input", { "aria-label": "New title", value: node.title, maxlength: "200", required: "" });
  return el("div", { class: "actions" },
    el("form", { class: "actions", onsubmit: (event) => {
      event.preventDefault();
      update(node.analysis_id, "rename", { title: title.value });
    } }, title, el("button", {}, "Rename")),
    el("button", { type: "button", onclick: () => update(node.analysis_id, node.saved ? "unpin" : "pin") },
      node.saved ? "Unpin" : "Pin"),
    el("button", { type: "button", onclick: () => $("message").focus() }, "Continue from here"));
}

async function load(id) {
  sessionId = id;
  chosen = null;
  try {
    session = await get(base());
  } catch (error) {
    status(error.message, true);
    return;
  }
  chosen = session.current_analysis_id;
  drawTree();
  review($("relationships"), base(), status).catch((error) => status(error.message, true));
  if (chosen) await show(chosen);
  else $("analysis").replaceChildren(el("p", {}, "This dataset has no analyses."));
}

$("upload").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = event.target.querySelector("button");
  button.disabled = true;
  status("Uploading and analysing...");
  try {
    const job = await finished(await upload($("file").files));
    if (job.status === "failed") throw new Error(job.error.message);
    location.hash = job.session_id;
    $("messages").replaceChildren();
    await load(job.session_id);
    if (!job.result.analysis_ids.length) status(job.result.explanation ?? "No analysis is possible.", true);
  } catch (error) {
    status(error.message, true); // the previous analysis stays on screen
  } finally {
    button.disabled = false;
  }
});

$("ask").addEventListener("submit", (event) => {
  event.preventDefault();
  if (!chosen || running) return;
  const item = el("li", {});
  $("messages").append(item);
  send(item, $("message").value, chosen);
});

// A retry is a new request (new id) for the same message and parent.
async function send(item, message, parent) {
  const owner = sessionId;
  const viewing = chosen;
  const button = $("ask").querySelector("button");
  const started = Date.now();
  const tick = () => {
    item.textContent = `${message}: running (${Math.floor((Date.now() - started) / 1000)} s)`;
  };
  const failed = (reason) => {
    item.className = "error";
    item.replaceChildren(`${message}: ${reason} `, el("button", { type: "button", onclick: () => {
      if (!running && owner === sessionId) send(item, message, parent);
    } }, "Retry"));
  };
  running = true;
  button.disabled = true;
  item.className = "";
  tick();
  const timer = setInterval(tick, 500);
  try {
    await writes;
    const job = await finished(await post(`/api/sessions/${owner}/transitions`, {
      session_id: owner, parent_analysis_id: parent, message,
      request_id: crypto.randomUUID(), expected_revision: session.revision }));
    clearInterval(timer);
    if (job.status === "failed") throw new Error(job.error.message);
    const outcome = job.result;
    if (outcome.status === "failed") return failed(outcome.message);
    if (outcome.status !== "succeeded") {
      item.textContent = `${message}: ${outcome.message}`;
      return;
    }
    item.textContent = `${message}: done`;
    if (owner !== sessionId) return;
    session = await get(base());
    // Show the new child unless the user has since selected something else.
    if (chosen === viewing && session.current_analysis_id === outcome.analysis_id) {
      chosen = outcome.analysis_id;
      drawTree();
      await show(chosen);
    } else drawTree();
  } catch (error) {
    failed(error.message);
    session = await get(base()).catch(() => session); // a retry needs the current revision
  } finally {
    clearInterval(timer);
    running = false;
    button.disabled = !chosen;
  }
}

if (sessionId) load(sessionId);
