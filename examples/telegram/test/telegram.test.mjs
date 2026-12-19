// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import assert from "node:assert/strict";
import test from "node:test";
import { inspect } from "node:util";
import { chunks, commands, poll, telegram } from "../telegram.mjs";

const success = result => Response.json({ ok: true, result });
const limit = () => Response.json({
  ok: false, error_code: 429, parameters: { retry_after: 1 },
}, { status: 429 });

test("registers private commands, polls only messages and taps, advances after handling", async () => {
  const calls = [], seen = [];
  const stop = new AbortController();
  const api = telegram("fake", async (url, opts) => {
    assert.equal(opts.redirect, "error");
    assert.equal(opts.method, "POST");
    assert.equal(opts.signal.aborted, false);
    calls.push([url.split("/").pop(), JSON.parse(opts.body)]);
    if (calls.length === 1) return success(true);
    if (calls.length === 2) return success([{ update_id: 17 }, { update_id: 19 }]);
    // Repeat the last update and stop in the middle of the second batch.
    return success([{ update_id: 19 }, { update_id: 20 }, { update_id: 21 }]);
  });
  await poll(api, { async handle(update) {
    seen.push(update.update_id);
    if (update.update_id === 20) stop.abort();
  } }, stop.signal);
  assert.deepEqual(seen, [17, 19, 20]);
  const options = { timeout: 25, allowed_updates: ["message", "callback_query"] };
  assert.deepEqual(calls, [
    ["setMyCommands", { scope: { type: "all_private_chats" },
      commands: Object.entries(commands).map(([command, description]) => ({ command, description })) }],
    ["getUpdates", { ...options, offset: 0 }],
    ["getUpdates", { ...options, offset: 20 }],
  ]);
});

test("aborting a long poll exits without retrying", async () => {
  const stop = new AbortController();
  let requests = 0;
  const api = telegram("fake", async (_, { signal }) => {
    if (++requests === 1) return success(true);
    stop.abort();
    signal.throwIfAborted();
  });
  await poll(api, {}, stop.signal);
  assert.equal(requests, 2);
});

test("invalid token and conflicting webhook stop polling even with a non-JSON response", async () => {
  for (const status of [401, 409]) {
    const api = telegram("fake", async () => new Response("denied", { status }));
    await assert.rejects(poll(api, {}, new AbortController().signal), { code: status });
  }
});

test("error diagnostics omit bot token, server descriptions and nonnumeric hints", async () => {
  const token = "dummy-secret";
  for (const request of [
    async url => { throw new Error(url); },
    async () => Response.json({ ok: false, error_code: token, description: token,
      parameters: { retry_after: token } }, { status: 429 }),
  ]) {
    let calls = 0;
    const api = telegram(token, (...args) => { calls++; return request(...args); });
    await assert.rejects(api("sendMessage", { text: "hello" }), error => {
      assert.doesNotMatch(inspect(error), /dummy-secret/);
      return true;
    });
    assert.equal(calls, 1);
  }
});

test("explicit flood control retries sends and edits once, with the original payload", async () => {
  await Promise.all(["sendMessage", "editMessageText"].map(async method => {
    const bodies = [];
    const api = telegram("fake", async (_, { body }) => {
      bodies.push(body);
      if (bodies.length === 1 || method === "editMessageText") return limit();
      return success({ message_id: 12 });
    });
    const data = { chat_id: 3, text: "literal <b>text</b>" };
    if (method === "editMessageText") await assert.rejects(api(method, data), { code: 429, retry: 1 });
    else assert.deepEqual(await api(method, data), { message_id: 12 });
    assert.deepEqual(bodies, [JSON.stringify(data), JSON.stringify(data)]);
  }));
});

test("long text prefers line boundaries and keeps astral characters intact", () => {
  const first = "a".repeat(2200) + "\n";
  const text = first + "x".repeat(3999) + "🍣".repeat(4000);
  const parts = [...chunks(text)];
  assert.equal(parts[0], first);
  assert.equal(parts[1], "x".repeat(3999));
  assert.ok(parts.every(part => part.length <= 4000 && part.isWellFormed()));
  assert.equal(parts.join(""), text);
  assert.deepEqual([...chunks("")], []);
});
