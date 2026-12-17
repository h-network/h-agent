// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { HAgent } from "./index.js";

const $ = id => document.getElementById(id);
const names = { claude: "Claude Code", codex: "Codex", grok: "Grok Build" };
const prices = [...document.querySelectorAll("li div")].map(item =>
  item.firstChild.textContent + " " + item.querySelector("small").textContent);
const brief = ["Team lunch. Budget $650. Add delivery once per order.", ...prices,
  "Use these prices. Reply in one short plain sentence. No tools.", ""].join("\n");
let session, provider;

function showError(error) {
  $("error").textContent = error.code || "Could not complete the request.";
  $("error").hidden = false;
}

function choose(id) {
  provider = id;
  for (const button of $("choices").children) {
    button.setAttribute("aria-pressed", String(button.value === id));
  }
}

function append(parent, tag, text, className = "") {
  const item = document.createElement(tag);
  item.textContent = text;
  item.className = className;
  parent.append(item);
  return item;
}

function turn(question, name) {
  append($("chat"), "p", question, "question");
  const meta = append($("chat"), "div", "", "meta");
  append(meta, "strong", name);
  const note = append(meta, "span", "");
  const answer = append($("chat"), "p", "", "answer");
  return { meta, note, answer };
}

function showAttached() {
  $("attached").textContent = $("chat").childElementCount ?
    "Quotes shared with the first question" : "Quotes ready for the first question";
  $("forget").disabled = !$("chat").childElementCount;
}

async function restore() {
  let exchanges;
  try {
    ({ exchanges } = await session.history());
  } catch (error) {
    if (error.status !== 404) throw error;
    exchanges = [];
  }
  $("chat").replaceChildren();
  for (const { prompt, response } of exchanges) {
    const { answer } = turn(prompt.startsWith(brief) ? prompt.slice(brief.length) : prompt, "Saved reply");
    answer.textContent = response;
  }
  showAttached();
  $("chat").scrollTop = $("chat").scrollHeight;
}

$("connect").onsubmit = async event => {
  event.preventDefault();
  $("error").hidden = true;
  try {
    const client = new HAgent({ baseUrl: "", token: $("token").value });
    $("token").value = "";
    const { providers } = await client.capabilities();
    session = client.session("lunch");
    $("choices").replaceChildren();
    for (const [id, label] of Object.entries(names)) {
      if (!providers[id]?.available) continue;
      const button = append($("choices"), "button", label);
      button.type = "button";
      button.value = id;
      button.onclick = () => choose(id);
    }
    if (!$("choices").firstChild) throw Error("No provider");
    choose($("choices").firstChild.value);
    await restore();
    $("connect").hidden = true;
    document.querySelector("main").hidden = false;
    $("chat").scrollTop = $("chat").scrollHeight;
  } catch (error) { showError(error); }
};

$("ask").onsubmit = async event => {
  event.preventDefault();
  const question = $("question").value.trim();
  if (!question) return;
  // Only the first request includes the quote sheet. Later requests carry the new question alone.
  const prompt = $("chat").childElementCount ? question : brief + question;
  $("error").hidden = true;
  $("forget").disabled = true;
  for (const input of $("ask").elements) input.disabled = true;
  const { note, answer, meta } = turn(question, names[provider]);
  note.textContent = "Thinking…";
  $("question").value = "";
  $("chat").scrollTop = $("chat").scrollHeight;
  try {
    const run = await session.run({ provider, prompt });
    for await (const event of run.stream()) {
      if (event.type === "assistant.delta") answer.textContent += event.text;
      if (event.type === "assistant.message") answer.textContent = event.text;
      if (event.type === "gap") answer.textContent = "";
      $("chat").scrollTop = $("chat").scrollHeight;
    }
    const result = await run.result();
    if (result.status !== "completed") throw result.error || Error(result.status);
    answer.textContent = result.response;
    const count = result.history_turns_included;
    note.textContent = count ? "Used " + count + " earlier " + (count === 1 ? "reply" : "replies")
      : "First reply";
    const save = append(meta, "button", "Save reply");
    save.onclick = () => {
      const file = new Blob([result.response], { type: "text/plain;charset=utf-8" });
      const link = document.createElement("a");
      link.download = "lunch.txt";
      link.href = URL.createObjectURL(file);
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 5000);
      save.textContent = "Saved as lunch.txt";
    };
  } catch (error) {
    showError(error);
    await restore().catch(showError);
    $("question").value = question;
  } finally {
    for (const input of $("ask").elements) input.disabled = false;
    showAttached();
    $("chat").scrollTop = $("chat").scrollHeight;
  }
};

$("forget").onclick = async () => {
  if (!confirm("Forget this lunch conversation?")) return;
  try {
    await session.forget();
    $("chat").replaceChildren();
    showAttached();
  } catch (error) { showError(error); }
};
