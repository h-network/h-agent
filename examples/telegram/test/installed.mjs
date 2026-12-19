// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { setTimeout as sleep } from "node:timers/promises";
import { HAgent } from "../../../sdk/dist/index.js";
import { Bot } from "../bot.mjs";

const { baseUrl, token, saved } = JSON.parse(readFileSync(0, "utf8"));
const client = new HAgent({ baseUrl, token });
const info = (await client.capabilities()).providers.claude;
const chat = { id: 510, type: "private" }, from = { id: chat.id };
const calls = [];
let update = saved?.update ?? 0, checkpoint;
const state = saved?.state ?? {};
const bot = new Bot({
  client, info, agent: { provider: "claude" }, allowed: new Set([chat.id]),
  state, save() { checkpoint = structuredClone(state); },
  async api(method, body) {
    // Replace only the Telegram transport. Preserve message IDs across edits.
    const message = { message_id: calls.length + 1, chat, ...body };
    calls.push({ method, ...message });
    return message;
  },
});
const send = (text, update_id = ++update) => bot.handle({ update_id, message: { chat, from, text } });
const last = () => calls.at(-1);
async function tap(pattern) {
  const message = last();
  const button = message.reply_markup.inline_keyboard.flat().find(b => pattern.test(b.text));
  assert.ok(button, "Expected button " + pattern);
  await bot.handle({ update_id: ++update, callback_query: {
    id: String(update), message, from, data: button.callback_data,
  } });
}
async function prompt(text, expected) {
  await send(text);
  await bot.active.get(chat.id)?.done;
  assert.equal(last().text, expected);
  assert.deepEqual(last().reply_markup.inline_keyboard, []);
}

if (!saved) {
  await send("/start");
  const modelButton = last().reply_markup.keyboard.flat().find(b => b.text.includes("Model"));
  await send(modelButton.text);
  await tap(/test-model/);
  await send("/effort");
  await tap(/high/);
  await prompt("first-turn [[say=one]][[deltas=2]][[utf8]]", "one é中文😀");
  assert.ok(calls.some(c => c.method === "editMessageText" && c.text.startsWith("d1")));
  await send("/usage");
  assert.match(last().text, /x_unknown_counter.*5/);
  await send("/recall");
  await prompt("second-turn [[tool]][[say=two]]", "two");
  assert.ok(calls.some(c => c.text?.includes("Bash")));
  assert.doesNotMatch(JSON.stringify(calls), /secret-arg|secret-output/);
  assert.ok(checkpoint);
  process.stdout.write(JSON.stringify({ state: checkpoint, update }));
} else {
  // Both the service and the client restarted. A redelivery must not launch again.
  await send("second-turn [[tool]][[say=two]]", saved.update);
  assert.equal(calls.length, 0);
  await send("/recall");
  await prompt("third-turn [[say=three]]", "three");
  const original = client.session(state[chat.id].session);
  await send("[[slow=15]]");
  for (let i = 0; i < 250 && !last()?.text?.startsWith("part"); i++) await sleep(20);
  assert.match(last().text, /^part/);
  const running = bot.active.get(chat.id).done;
  await tap(/Stop/);
  await running;
  assert.equal(last().text, "Stopped.");
  await send("/new");
  await tap(/Start fresh/);
  assert.notEqual(state[chat.id].session, original.id);
  await prompt("fresh-turn [[say=fresh]]", "fresh");
  assert.deepEqual((await original.history()).exchanges.map(row => row.response), ["one é中文😀", "two", "three"]);
  assert.equal((await client.session(state[chat.id].session).history()).exchanges.length, 1);
  process.stdout.write("{}");
}
