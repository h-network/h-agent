// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { setTimeout as sleep } from "node:timers/promises";

export const commands = {
  start: "Show the keyboard", status: "Show the current agent and settings",
  model: "Choose a model", effort: "Choose reasoning effort", recall: "Toggle prior context",
  usage: "Show last run’s token counts", new: "Start a fresh conversation", cancel: "Stop this run",
};

// Never propagate a Telegram URL (it contains the bot token) or server diagnostics.
export function telegram(token, request = fetch) {
  async function call(method, body, signal) {
    let reply, status;
    try {
      const timeout = AbortSignal.timeout(method === "getUpdates" ? 35000 : 10000);
      const response = await request(`https://api.telegram.org/bot${token}/${method}`, {
        method: "POST", headers: { "content-type": "application/json" },
        body: JSON.stringify(body), redirect: "error",
        signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
      });
      status = response.status;
      reply = await response.json();
      if (response.ok && reply.ok === true) return reply.result;
    } catch { /* throw a sanitized error below */ }
    const error = new Error("Telegram request failed");
    error.code = Number.isInteger(reply?.error_code) ? reply.error_code : status;
    const retry = reply?.parameters?.retry_after;
    if (error.code === 429 && Number.isSafeInteger(retry) && retry > 0) error.retry = retry;
    throw error;
  }

  return async (method, body, signal) => {
    // Only an explicit rejection is safe to repeat. A broken connection can
    // mean Telegram already delivered the message.
    try { return await call(method, body, signal); }
    catch (error) {
      if (!["sendMessage", "editMessageText"].includes(method) ||
          !error.retry || error.retry > 60) throw error;
      await sleep(1000 * error.retry, undefined, { signal });
      return call(method, body, signal);
    }
  };
}

export async function poll(api, bot, signal) {
  let registered = false, offset = 0;
  while (!signal.aborted) {
    let updates;
    try {
      if (!registered) {
        await api("setMyCommands", {
          commands: Object.entries(commands).map(([command, description]) => ({ command, description })),
          scope: { type: "all_private_chats" },
        }, signal);
        registered = true;
      }
      updates = await api("getUpdates", {
        offset, timeout: 25, allowed_updates: ["message", "callback_query"],
      }, signal);
      if (!Array.isArray(updates) || updates.some(u => !Number.isSafeInteger(u?.update_id))) {
        throw new Error("Invalid Telegram updates");
      }
    } catch (error) {
      if (signal.aborted) break;
      if ([400, 401, 403, 404, 409].includes(error.code)) throw error;
      console.error("Telegram poll failed. Retrying.");
      await sleep(1000 * Math.min(error.retry || 3, 86400), undefined, { signal }).catch(() => {});
      continue;
    }
    for (const update of updates) {
      if (signal.aborted) break;
      if (update.update_id < offset) continue;
      await bot.handle(update);
      offset = update.update_id + 1;
    }
  }
}

// Bound UTF-16 length conservatively and keep surrogate pairs together.
export function* chunks(text) {
  while (text.length > 4000) {
    let end = text.lastIndexOf("\n", 3999) + 1;
    if (end < 2000) end = /[\uD800-\uDBFF]/.test(text[3999]) ? 3999 : 4000;
    yield text.slice(0, end);
    text = text.slice(end);
  }
  if (text) yield text;
}
