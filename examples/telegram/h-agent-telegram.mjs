#!/usr/bin/env node
// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { Bot } from "./bot.mjs";
import { configure, openState } from "./config.mjs";
import { poll, telegram } from "./telegram.mjs";

if (process.argv.includes("--help")) {
  console.log(`Usage: h-agent-telegram
Required: TELEGRAM_BOT_TOKEN, TELEGRAM_ALLOWED_CHAT_IDS, H_AGENT_TOKEN
Optional: H_AGENT_URL (http://127.0.0.1:8765), H_AGENT_PROVIDER (claude),
          H_AGENT_PROFILE, H_AGENT_ACCOUNT, XDG_STATE_HOME
Build the SDK first with npm --prefix sdk ci && npm --prefix sdk run build.`);
  process.exit(0);
}

async function start() {
  let config;
  try { config = configure(process.env); }
  catch (error) { console.error(error.message); return 1; }
  const { HAgent } = await import("../../sdk/dist/index.js");
  const { agent, allowed, botToken, baseUrl, token } = config;
  const client = new HAgent({ baseUrl, token });
  const caps = await client.capabilities({ signal: AbortSignal.timeout(10000) });
  const info = caps.providers[agent.provider];
  if (!info?.available ||
      (agent.profile && !info.profiles.some(p => p.name === agent.profile)) ||
      (agent.account && !info.accounts.some(a => a.name === agent.account && a.state === "prepared"))) {
    console.error("Provider, profile or account unavailable. Check service capabilities and grants.");
    return 1;
  }
  const api = telegram(botToken);
  const bot = new Bot({ api, client, info, agent, allowed, ...openState(config, info) });
  const controller = new AbortController();
  const shutdown = () => controller.abort();
  process.once("SIGINT", shutdown);
  process.once("SIGTERM", shutdown);
  try {
    await poll(api, bot, controller.signal);
  } finally {
    await Promise.allSettled([...bot.active.keys()].map(id => bot.cancel(id)));
  }
  return 0;
}

try { process.exitCode = await start(); }
catch (error) {
  console.error(error.code === "ERR_MODULE_NOT_FOUND" ? "Build sdk/dist first. See --help." :
    "Telegram client stopped. Check local state, service access, bot token and competing pollers.");
  process.exitCode = 1;
}
