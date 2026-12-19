// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import assert from "node:assert/strict";
import test from "node:test";
import { Bot } from "../bot.mjs";

const success = { type: "run.completed", status: "completed", response: "done" };

function fixture({ model = { allowed: ["alpha", "beta"] }, events = [success], run, state = {} } = {}) {
  const calls = [], turns = [];
  let serial = 0;
  const bot = new Bot({
    api: async (method, body) => {
      const result = { message_id: ++serial, ...body };
      calls.push({ method, ...result });
      return result;
    },
    client: { session: session => ({ async run(turn) {
      turns.push({ session, ...turn });
      return run ?? { async *stream() { yield* events; } };
    } }) },
    agent: { provider: "claude", profile: "review" },
    info: { model, efforts: ["", "low", "high"] },
    allowed: new Set([11, 22]), state, save() {},
  });
  const chat = { type: "private", id: 11 };
  const send = (text, id = 11, update_id = ++serial) => bot.handle({
    update_id, message: { chat: { ...chat, id }, from: { id }, text },
  });
  const tap = (message, data, from = 11) => bot.handle({
    update_id: ++serial,
    callback_query: { id: String(serial), from: { id: from }, message: { chat, ...message }, data },
  });
  return { bot, calls, state, turns, send, tap, last: () => calls.at(-1) };
}

function button(message, label) {
  const buttons = message.reply_markup.inline_keyboard.flat();
  const match = buttons.find(b => b.text.includes(label));
  assert.ok(match, `missing button ${label}`);
  return match.callback_data;
}

test("unlisted, group, mismatched and bot messages never reach either API or create chat state", async () => {
  const { bot, send, state, calls, turns } = fixture();
  await send("hello", 99);
  for (const [type, from] of [["group", { id: 11 }], ["private", { id: 22 }], ["private", { id: 11, is_bot: true }]]) {
    await bot.handle({ message: { chat: { type, id: 11 }, from, text: "hello" } });
  }
  assert.deepEqual([state, calls, turns], [{}, [], []]);
});

test("persistent keys open pickers and labels from earlier keyboards stay local", async () => {
  const { send, tap, last, turns, state } = fixture();
  await send("/start");
  const { keyboard, is_persistent } = last().reply_markup;
  assert.ok(is_persistent);
  const label = keyboard.flat().find(b => b.text.includes("Model")).text;
  await send(label);
  await tap(last(), button(last(), "beta"));
  await send(label);
  assert.ok(button(last(), "● beta"));
  await tap(last(), button(last(), "Service default"));
  assert.ok(!state[11].model);
  assert.equal(turns.length, 0);
});

test("callbacks are bound to sender, message and latest menu, and consumed only once", async () => {
  const { send, tap, last, state } = fixture();
  await send("/model");
  const first = last(), value = button(first, "beta");
  await tap(first, value, 22);
  assert.equal(last(), first);
  await tap({ message_id: first.message_id + 1 }, value);
  await tap(first, value + ":altered");
  assert.ok(!state[11].model);
  await send("/effort");
  const second = last();
  await tap(first, value);
  assert.match(last().text, /expired/i);
  assert.ok(!state[11].model);
  await tap(second, button(second, "high"));
  await tap(second, button(second, "low"));
  assert.equal(state[11].effort, "high");
  assert.match(last().text, /expired/i);
});

test("long model names use short opaque callbacks and survive pagination", async () => {
  const name = "model-" + "x".repeat(90);
  const allowed = [...Array.from({ length: 8 }, (_, i) => "m" + i), name];
  const { send, tap, last, state } = fixture({ model: { allowed } });
  await send("/model");
  await tap(last(), button(last(), "More"));
  const value = button(last(), name);
  assert.ok(Buffer.byteLength(value) <= 64);
  await tap(last(), value);
  assert.equal(state[11].model, name);
});

test("fixed models have no picker and cancelling a new conversation preserves its id", async () => {
  const { send, tap, last, state, turns } = fixture({ model: { fixed: "local-only" } });
  await send("/model");
  assert.match(last().text, /local-only/);
  assert.equal(last().reply_markup.inline_keyboard, undefined);
  const session = state[11].session;
  await send("/new");
  await tap(last(), button(last(), "Cancel"));
  assert.equal(state[11].session, session);
  assert.equal(turns.length, 0);
});

test("terminal answer replaces drafts, splitting long plain text without tearing emoji", async () => {
  const response = "a".repeat(3999) + "🔎" + "<b>literal</b>\n".repeat(400);
  const { bot, send, calls, last } = fixture({ events: [
    { type: "assistant.delta", text: "draft" }, { type: "assistant.message", text: "draft" },
    { type: "gap" }, { ...success, response, usage: { nested: { cached: 42 } }, usage_is_incomplete: true },
  ] });
  await send("go");
  await bot.active.get(11).done;
  const final = calls.slice(calls.findLastIndex(c => c.method === "editMessageText"));
  assert.equal(final[0].message_id, calls[0].message_id);
  assert.equal(final.map(c => c.text).join(""), response);
  assert.ok(final.every(c => c.text.length <= 4096 && c.text.isWellFormed() && !c.parse_mode));
  assert.deepEqual(final[0].reply_markup.inline_keyboard, []);
  await send("/usage");
  assert.match(last().text, /partial[\s\S]*nested.cached: 42/);
});

test("a Stop button cancels only the original run and competing prompts stay out", async () => {
  let release;
  const stopped = new Promise(resolve => { release = resolve; });
  let cancellations = 0;
  const { send, tap, calls, turns, bot, last } = fixture({ run: {
    async cancel() { cancellations++; release(); },
    async *stream() { await stopped; yield { type: "run.cancelled", status: "cancelled" }; },
  } });
  await send("first");
  const task = bot.active.get(11), start = calls[0];
  const stop = button(start, "Stop");
  await send("second");
  await tap(start, stop, 22);
  assert.equal(cancellations, 0);
  await tap(start, stop);
  await task.done;
  assert.equal(turns.length, 1);
  assert.equal(cancellations, 1);
  assert.match(last().text, /stopped/i);
  await send("third");
  const next = bot.active.get(11);
  await tap(start, stop);
  assert.equal(cancellations, 1);
  await next.done;
});

test("failed streams disclose neither diagnostics nor speculative text in the final reply", async () => {
  const { bot, send, last } = fixture({ run: {
    async *stream() { yield { type: "assistant.delta", text: "draft" }; throw new Error("secret"); },
  } });
  await send("go");
  await bot.active.get(11).done;
  assert.match(last().text, /unknown/i);
  assert.doesNotMatch(last().text, /draft|secret/);
});

test("persisted update ids prevent a second launch after restart and are scoped by chat", async () => {
  const first = fixture();
  await first.send("go", 11, 123);
  await first.bot.active.get(11).done;
  const next = fixture({ state: structuredClone(first.state) });
  await next.send("go", 11, 123);
  await next.send("go", 22, 124);
  await next.bot.active.get(22).done;
  assert.equal(next.turns.length, 1);
  assert.notEqual(next.turns[0].session, first.turns[0].session);
});

test("replayed recall taps stay off and a Unix path is a normal prompt", async () => {
  const { bot, send, turns } = fixture();
  await send("/recall", 11, 42);
  await send("/recall", 11, 42);
  await send("/etc/hosts — what is this file for?");
  await bot.active.get(11).done;
  assert.equal(turns[0].history_turns, 0);
  assert.match(turns[0].prompt, /^\/etc\/hosts/);
});
