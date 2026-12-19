// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";
import { nonce, options } from "./keyboard.mjs";

export function configure(env) {
  const botToken = env.TELEGRAM_BOT_TOKEN;
  if (!/^\d+:[\w-]+$/.test(botToken ?? "")) throw new Error("Check TELEGRAM_BOT_TOKEN.");
  const ids = (env.TELEGRAM_ALLOWED_CHAT_IDS ?? "").split(",").map(value => value.trim());
  if (!ids.every(id => /^[1-9]\d*$/.test(id) && Number.isSafeInteger(Number(id)))) {
    throw new Error("TELEGRAM_ALLOWED_CHAT_IDS must list positive private chat IDs.");
  }
  const provider = env.H_AGENT_PROVIDER || "claude";
  if (!["claude", "codex", "grok", "agy"].includes(provider)) throw new Error("Check H_AGENT_PROVIDER.");
  const agent = { provider };
  if (env.H_AGENT_PROFILE) agent.profile = env.H_AGENT_PROFILE;
  if (env.H_AGENT_ACCOUNT) agent.account = env.H_AGENT_ACCOUNT;
  const token = env.H_AGENT_TOKEN;
  if (!token?.trim() || /[\r\n]/.test(token)) throw new Error("Check H_AGENT_TOKEN.");
  const baseUrl = env.H_AGENT_URL || "http://127.0.0.1:8765";
  let url;
  try { url = new URL(baseUrl); } catch { /* invalid below */ }
  if (!url || url.username || url.password || url.search || url.hash ||
      !(url.protocol === "https:" || (url.protocol === "http:" &&
        ["127.0.0.1", "[::1]", "localhost"].includes(url.hostname)))) {
    throw new Error("H_AGENT_URL must use loopback HTTP or trusted HTTPS.");
  }
  const dir = join(env.XDG_STATE_HOME || join(homedir(), ".local", "state"), "h-agent", "telegram");
  return { botToken, allowed: new Set(ids.map(Number)), agent, baseUrl, token, dir };
}

// Store only session handles, tuning and recent update IDs. Conversation text
// stays in the service. One process owns the state file for this bot.
export function openState({ dir, botToken, agent }, info) {
  mkdirSync(dir, { recursive: true, mode: 0o700 });
  const path = join(dir, botToken.split(":")[0] + ".json");
  let state = {};
  try { state = JSON.parse(readFileSync(path, "utf8")); }
  catch (error) { if (error.code !== "ENOENT") throw error; }
  for (const chat of Object.values(state)) {
    if (chat.provider !== agent.provider || !options(info, "model").includes(chat.model)) delete chat.model;
    if (chat.provider !== agent.provider || !options(info, "effort").includes(chat.effort)) delete chat.effort;
  }
  function save() {
    for (const chat of Object.values(state)) chat.provider = agent.provider;
    const temp = path + "." + nonce();
    writeFileSync(temp, JSON.stringify(state), { mode: 0o600, flag: "wx" });
    renameSync(temp, path);
  }
  return { state, save };
}
