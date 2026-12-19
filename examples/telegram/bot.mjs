// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { chunks } from "./telegram.mjs";
import { command, keyboard, nonce, options, picker, settings } from "./keyboard.mjs";

const noButtons = { inline_keyboard: [] };
const preview = { is_disabled: true };
const busy = "Still working. Use Stop or /cancel before starting another run.";
const uncertain = "Run outcome unknown. Check the workspace before repeating the request.";

function usageText(result) {
  const lines = [];
  function visit(object, prefix = "") {
    for (const [key, value] of Object.entries(object ?? {})) {
      if (typeof value === "number") lines.push(prefix + key + ": " + value);
      else if (value && typeof value === "object") visit(value, prefix + key + ".");
    }
  }
  visit(result.usage);
  if (!lines.length) return "No usage reported for the last run.";
  return "Last run" + (result.usage_is_incomplete ? " (partial)" : "") + "\n" + lines.join("\n");
}

export class Bot {
  constructor({ api, client, info, agent, allowed, state, save }) {
    Object.assign(this, { api, client, info, agent, allowed, state, save });
    this.active = new Map();
    this.menus = new Map();
    this.usage = new Map();
  }

  send(id, text, reply_markup) {
    return this.api("sendMessage", { chat_id: id, text, reply_markup, link_preview_options: preview });
  }

  edit(id, message_id, text, reply_markup = noButtons) {
    return this.api("editMessageText", { chat_id: id, message_id, text, reply_markup, link_preview_options: preview });
  }

  async handle(update) {
    const query = update.callback_query;
    const message = query ? query.message : update.message;
    const id = message?.chat?.id;
    const sender = query ? query.from : message?.from;
    if (message?.chat?.type !== "private" || !this.allowed.has(id) ||
        sender?.id !== id || sender.is_bot) return;
    if (!query && !message.text) return this.send(id, "Send a text message.").catch(() => {});
    const chat = this.state[id] ??= { session: "tg-" + nonce() };
    try {
      if (query) return await this.tap(id, chat, query);
      if (chat.recent?.includes(update.update_id)) return;
      const key = command(message.text);
      if (key && key !== "recall") return await this.control(id, chat, key);
      if (this.active.has(id)) return await this.send(id, busy);
      this.menus.delete(id);
      // Checkpoint before admission. Replaying a Telegram update after a crash
      // must not reissue a command, even when the service has also restarted.
      chat.recent = [...(chat.recent ?? []), update.update_id].slice(-100);
      if (key === "recall") return await this.control(id, chat, key);
      this.save();
      const task = { stop: "stop:" + nonce() };
      this.active.set(id, task);
      task.done = this.execute(id, chat, task, message.text, update.update_id)
        .catch(() => console.error("Could not deliver the run outcome."))
        .finally(() => this.active.delete(id));
    } catch {
      console.error("Telegram control or state update failed.");
      await this.send(id, "Action failed. Check /status.").catch(() => {});
    }
  }

  async control(id, chat, key, page = 0) {
    const display = settings(this.info, chat);
    const reply = text => this.send(id, text, keyboard(this.info, chat));
    if (key === "cancel") return this.cancel(id);
    if (key === "usage") {
      for (const part of chunks(this.usage.get(id) || "No runs in this chat since startup.")) {
        await this.send(id, part);
      }
      return;
    }
    if (key === "status") {
      return reply(`${this.agent.provider} · ${this.active.has(id) ? "Working" : "Idle"}\nModel · ${display.model}\nEffort · ${display.effort}\nRecall · ${display.recall}`);
    }
    if (!["new", "model", "effort", "recall"].includes(key)) {
      return reply(`Connected to ${this.agent.provider}. Send a message to get started.\nUse the keyboard to change settings or start a new chat. Tap Stop or send /cancel during a run.`);
    }
    if (this.active.has(id)) return this.send(id, busy);
    this.menus.delete(id);
    if (key === "recall") {
      chat.recall = chat.recall === false;
      this.save();
      return reply(chat.recall ? "Using service history settings again." :
        "Prior messages won’t be included. New exchanges are still saved.");
    }
    if (key !== "new" && !options(this.info, key).length) {
      return reply(this.info.model.fixed && key === "model" ?
        "Local model fixed by the service · " + display.model : "No alternative choices configured.");
    }
    const menu = picker(key, this.info, chat, page);
    const sent = await this.send(id, menu.text, menu.markup);
    this.menus.set(id, { ...menu, messageId: sent.message_id });
  }

  async tap(id, chat, query) {
    const answer = text => this.api("answerCallbackQuery", { callback_query_id: query.id, text }).catch(() => {});
    const messageId = query.message.message_id;
    const task = this.active.get(id);
    if (task && query.data === task.stop && task.messageId === messageId) {
      return Promise.all([answer("Stopping…"), this.cancel(id)]);
    }
    const menu = this.menus.get(id);
    const [key, index, extra] = (query.data || "").split(":");
    const action = menu?.actions[index];
    if (task || !menu || key !== menu.id || extra !== undefined || !/^\d+$/.test(index) ||
        !action || messageId !== menu.messageId) return answer("Expired. Open the menu again.");
    this.menus.delete(id);
    await answer();
    const close = text => this.edit(id, messageId, text).catch(() => {});
    if (action.dismiss) return close("Cancelled.");
    if ("page" in action) {
      await close(menu.text);
      return this.control(id, chat, menu.field, action.page);
    }
    if (action.reset) {
      chat.session = "tg-" + nonce();
      this.usage.delete(id);
    } else {
      chat[menu.field] = action.value;
    }
    this.save();
    await close(action.reset ? "New conversation started." : menu.text + " ✓");
    return this.control(id, chat, "status");
  }

  async cancel(id) {
    const task = this.active.get(id);
    if (!task) return this.send(id, "No active run.");
    task.cancel = true;
    if (task.run) await task.run.cancel({ signal: AbortSignal.timeout(10000) });
  }

  async execute(id, chat, task, prompt, updateId) {
    const buttons = { inline_keyboard: [[{ text: "⏹ Stop", callback_data: task.stop }]] };
    let final;
    try {
      const sent = await this.send(id, "Working…", buttons);
      task.messageId = sent.message_id;
      if (task.cancel) final = "Stopped.";
      else {
        task.run = await this.client.session(chat.session).run({
          ...this.agent, prompt, model: chat.model || undefined, effort: chat.effort || undefined,
          history_turns: chat.recall === false ? 0 : undefined,
          idempotencyKey: `${chat.session}-${updateId}`,
        }, { signal: AbortSignal.timeout(15000) });
        if (task.cancel) await this.cancel(id).catch(() => this.send(id, "Could not confirm cancellation. Try /cancel again."));
        const result = await this.stream(id, task, buttons);
        this.usage.set(id, usageText(result));
        if (result.status === "completed") final = result.response || "Completed without text.";
        else if (result.status === "cancelled") final = "Stopped.";
        else if (result.error.code === "storage_failed" && result.response) {
          final = "Could not save this exchange.\n\n" + result.response;
        } else final = "Run failed · " + result.error.code;
      }
    } catch (error) {
      final = !task.messageId ? "Could not start the run." :
        !task.run && error.status ? "Request rejected · " + error.code : uncertain;
    }
    // The terminal response replaces any draft. Never concatenate a vendor's
    // complete message with the deltas that preceded it.
    let first = true;
    for (const part of chunks(final)) {
      if (first && task.messageId) {
        try { await this.edit(id, task.messageId, part); }
        catch (error) {
          // A deleted placeholder cannot be edited. A transport timeout,
          // however, may mean the edit already succeeded.
          if (error.code !== 400) throw error;
          await this.send(id, part);
        }
      } else await this.send(id, part);
      first = false;
    }
  }

  async stream(id, task, buttons) {
    let draft = "", next = 0, last;
    for await (const event of task.run.stream()) {
      if (event.status) return event;
      let text;
      switch (event.type) {
        case "assistant.delta": draft += event.text; break;
        case "assistant.message": draft = event.text; break;
        case "gap": draft = ""; text = "Reconnecting…"; break;
        case "tool.started": text = "🔧 Running " + (event.tool || "tool") + "…"; break;
        default: continue;
      }
      text ??= draft;
      if (!text.trim() || text === last || Date.now() < next) continue;
      last = text;
      next = Date.now() + 1000;
      try { await this.edit(id, task.messageId, chunks(text).next().value, buttons); }
      catch (error) { if (error.retry) next = Date.now() + error.retry * 1000; }
    }
    return task.run.result();
  }
}
