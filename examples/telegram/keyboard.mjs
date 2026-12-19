// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { randomBytes } from "node:crypto";

export const nonce = () => randomBytes(9).toString("base64url");
const short = name => [...name].length > 22 ? [...name].slice(0, 21).join("") + "…" : name;

export function options(info, field) {
  if (field === "effort") return info.efforts.filter(Boolean);
  if (info.model.fixed) return [];
  return [...new Set(info.model.allowed ?? info.model.preferences.map(item => item.model))];
}

export function settings(info, chat) {
  return {
    model: info.model.fixed || chat.model || "Default",
    effort: chat.effort || "Default",
    recall: chat.recall === false ? "✗" : "✓",
  };
}

// A reply keyboard sends plain text. Recognize old labels after a settings change too.
const labels = {
  model: "🎛 Model", effort: "⚡ Effort", recall: "🧠 Recall", usage: "📊 Usage",
  status: "📍 Status", new: "✨ New chat",
};
export function keyboard(info, chat) {
  const values = settings(info, chat);
  return {
    resize_keyboard: true, is_persistent: true,
    keyboard: [["model", "effort"], ["recall", "usage"], ["status", "new"]].map(row =>
      row.map(key => ({ text: labels[key] + (values[key] ? " · " + short(values[key]) : "") }))),
  };
}

export function command(text) {
  const match = /^\/(\w+)(?:@\w+)?(?:\s|$)/.exec(text);
  if (match) return match[1].toLowerCase();
  return Object.keys(labels).find(key => text === labels[key] || text.startsWith(labels[key] + " · "));
}

// Callback payloads contain only a short menu nonce and a choice index. A tap
// can never supply an arbitrary model, conversation id or run id.
export function picker(field, info, chat, page = 0) {
  const id = nonce();
  const actions = [];
  function button(text, action) {
    return { text, callback_data: `${id}:${actions.push(action) - 1}` };
  }
  let text;
  const rows = [];
  if (field === "new") {
    text = "Start a fresh conversation? The old session stays on the server.";
    rows.push([button("✨ Start fresh", { reset: true })]);
  } else {
    text = field === "effort" ? "Choose reasoning effort" : "Choose a model";
    const choices = [null, ...options(info, field)];
    const start = page * 7;
    for (const value of choices.slice(start, start + 7)) {
      const active = (chat[field] ?? null) === value;
      rows.push([button((active ? "● " : "") + (value || "Service default"), { value })]);
    }
    const nav = [];
    if (page) nav.push(button("‹ Back", { page: page - 1 }));
    if (start + 7 < choices.length) nav.push(button("More ›", { page: page + 1 }));
    if (nav.length) rows.push(nav);
  }
  rows.push([button("Cancel", { dismiss: true })]);
  return { text, markup: { inline_keyboard: rows }, field, id, actions };
}
