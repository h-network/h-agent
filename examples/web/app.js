// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// Every agent operation goes through the public SDK. Model text is shown with
// textContent only. The token lives in one variable and is never stored.
import { HAgent, HAgentError } from "/sdk/index.js";

const $ = (id) => document.getElementById(id);
let client = null;
let session = null;

let caps = { providers: [] };
let live = null; // the run being followed
let before = null; // cursor for older history
let gen = 0; // bumps on every conversation change; stale replies are dropped

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function showError(error) {
  const box = $("error");
  if (!error) { box.hidden = true; return; }
  const code = error instanceof HAgentError ? error.code : "error";
  const status = error.status ? ` (HTTP ${error.status})` : "";
  box.textContent = `${code}${status}: ${error.message}`;
  box.hidden = false;
}

// Choices come from client.capabilities(). A fixed (local) model is shown and
// never sent. Unavailable providers stay visible but cannot be selected.
function providersOf(c) {
  return Object.entries(c?.providers ?? {}).map(([id, p]) => {
    const prefs = (p.model?.preferences ?? []).map((x) => x.model);
    return { id, available: Boolean(p.available), reason: p.reason, streaming: p.streaming,
      fixed: p.model?.fixed ?? null, efforts: p.efforts ?? [],
      models: p.model?.fixed ? [] : [...new Set(p.model?.allowed ?? prefs)] };
  });
}

function fill(select, values, blank) {
  select.replaceChildren();
  if (blank) select.append(new Option(blank, ""));
  for (const v of values.filter(Boolean)) select.append(new Option(v, v));
  select.disabled = !values.some(Boolean);
}

function applyProvider() {
  const p = providersOf(caps).find((x) => x.id === $("provider").value);
  if (p?.fixed) {
    fill($("model"), [p.fixed]);
    $("model").disabled = true; // the operator's model; never sent
  } else {
    fill($("model"), p?.models ?? [], "default model");
    $("model").disabled = false;
  }
  fill($("effort"), p?.efforts ?? [], "default effort");
  $("effort").disabled = false;
  $("mode").textContent = p ? `${caps.mode} · streaming: ${p.streaming}` : "";
}

function turn(kind, text) {
  const box = el("div", "turn" + (kind === "draft" ? " draft" : ""));
  box.append(el("div", "who", kind === "you" ? "you" : "agent"), el("pre", "text", text));
  return box;
}

function addExchange(item, prepend) {
  const pair = el("div");
  pair.append(turn("you", item.prompt ?? ""), turn("agent", item.response ?? ""));
  if (prepend) $("log").prepend(pair); else $("log").append(pair);
}

async function loadHistory(older) {
  const mine = gen;
  const page = await session.history({ limit: 10, ...(older ? { before } : {}) });
  if (mine !== gen) return;
  if (!older) $("log").replaceChildren();
  // Pages are oldest first. Older pages go above, so prepend from the newest.
  for (const item of older ? [...page.exchanges].reverse() : page.exchanges) addExchange(item, older);
  before = page.has_more ? page.next_cursor : null;
  $("older").hidden = !before;
}

async function refreshList() {
  const names = await client.list();
  const list = $("session-list");
  list.replaceChildren();
  for (const n of names) {
    const li = el("li");
    const button = el("button", "", n);
    button.disabled = $("new-name").disabled;
    button.addEventListener("click", () => open(n, false).catch(showError));
    li.append(button);
    list.append(li);
  }
}

// A conversation that was never committed has no history yet: for New that is
// an empty page, not an error.
async function open(n, isNew) {
  showError(null);
  const selected = client.session(n);
  const mine = ++gen;
  session = selected;
  $("send").disabled = true;
  before = null;
  $("older").hidden = true;
  $("log").replaceChildren();
  $("title").textContent = n;
  $("chat").hidden = false;
  try {
    await loadHistory(false);
  } catch (error) {
    if (mine === gen && !(isNew && error instanceof HAgentError && error.status === 404)) throw error;
  } finally {
    if (mine === gen) $("send").disabled = false;
  }
}

// While a run is active the page stays on its conversation, so Stop and the
// live stream can never belong to a different one.
function setBusy(busy) {
  for (const control of document.querySelectorAll("#session-list button, #new-form input, #new-form button, #older")) {
    control.disabled = busy;
  }
}

function terminalOf(event) {
  return { status: String(event.type ?? "").replace(/^run\./, ""), response: event.response,
    usage: event.usage, usage_is_incomplete: event.usage_is_incomplete, model: event.model, error: event.error };
}

function finish(box, event) {
  const end = terminalOf(event);
  const text = box.querySelector(".text");
  box.classList.remove("draft");
  if (end.status !== "completed") box.classList.add("failed");
  // A completed run's response is the committed answer. A cancelled run's
  // draft is discarded. A failed run's response was generated but is not
  // known to be saved, so it is labelled and kept apart from saved dialogue.
  if (end.status === "completed") text.textContent = end.response ?? text.textContent;
  else text.textContent = "";
  if (end.status === "failed" && end.response !== undefined) {
    box.append(el("div", "who", "generated reply, not confirmed saved"), el("pre", "text", end.response));
  }
  const lines = [`status: ${end.status}${end.model ? ` · model: ${end.model}` : ""}`];
  if (end.error) lines.push(`error: ${end.error.code ?? ""} ${end.error.message ?? ""}`.trim());
  box.append(el("div", "tools", lines.join("\n")));
  if (end.usage) {
    const note = end.usage_is_incomplete ? " (marked incomplete by the vendor)" : "";
    box.append(el("div", "usage", `usage (as reported)${note}\n` + JSON.stringify(end.usage, null, 2)));
  }
}

async function send(event) {
  event.preventDefault();
  showError(null);
  const prompt = $("prompt").value;
  const body = { provider: $("provider").value, prompt };
  if ($("model").value && !$("model").disabled) body.model = $("model").value;
  if ($("effort").value) body.effort = $("effort").value;
  $("send").disabled = true;
  setBusy(true);
  const sent = turn("you", prompt);
  const box = turn("draft", "");
  const tools = el("div", "tools");
  box.append(tools);
  $("log").append(sent, box);
  try {
    live = await session.run(body);
    $("stop").disabled = false;
    $("prompt").value = "";
    const state = new Map();
    const names = new Map();
    for await (const e of live.stream()) {
      const text = box.querySelector(".text");
      if (e.type === "assistant.delta") text.textContent += e.text;
      else if (e.type === "assistant.message") text.textContent = e.text;
      else if (e.type === "tool.started") { names.set(e.call_id, e.tool); state.set(e.call_id, `${e.tool ?? "tool"}: running`); }
      else if (e.type === "tool.completed") state.set(e.call_id, `${e.tool ?? names.get(e.call_id) ?? "tool"}: done`);
      else if (e.type === "gap") state.set("gap", "stream gap: recovering from run status");
      else if (/^run\.(completed|failed|cancelled)$/.test(e.type)) finish(box, e);
      tools.textContent = [...state.values()].join("\n");
    }
    // A terminal event may arrive only through status after a gap.
    if (box.classList.contains("draft")) finish(box, await live.result());
  } catch (error) {
    box.classList.remove("draft");
    box.classList.add("failed");
    showError(error);
  } finally {
    live = null;
    setBusy(false);
    $("stop").disabled = true;
    $("send").disabled = false;
    refreshList().catch(() => {});
  }
}

$("connect-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  showError(null);
  try {
    client = new HAgent({ baseUrl: "", token: $("token").value });
    $("token").value = "";
    caps = await client.capabilities();
    $("provider").replaceChildren();
    for (const p of providersOf(caps)) {
      const option = new Option(p.available ? p.id : `${p.id} (${p.reason ?? "unavailable"})`, p.id);
      option.disabled = !p.available;
      $("provider").append(option);
    }
    $("provider").value = providersOf(caps).find((p) => p.available)?.id ?? "";
    applyProvider();
    await refreshList();
    $("sessions").hidden = false;
    $("connect").hidden = true;
    $("state").textContent = "connected";
  } catch (error) {
    client = null;
    showError(error);
  }
});
$("provider").addEventListener("change", applyProvider);
$("new-form").addEventListener("submit", (event) => {
  event.preventDefault();
  open($("new-name").value.trim(), true).catch(showError);
  $("new-name").value = "";
});
$("older").addEventListener("click", () => loadHistory(true).catch(showError));
$("send-form").addEventListener("submit", send);
$("stop").addEventListener("click", () => live?.cancel().catch(showError));
