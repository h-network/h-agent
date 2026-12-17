// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { HAgent, HAgentError } from "@h-network/h-agent";

const dir = process.env.SDK_FIXTURES || fileURLToPath(new URL("../../api/v1/fixtures/", import.meta.url));
const fixture = file => readFileSync(join(dir, file), "utf8");
const { Job, RunRequest, HistoryPage, SessionList, Forgotten } = JSON.parse(fixture("examples.json"));
const id = Job.run_id;
const token = "test-only-bearer";
const root = "http://127.0.0.1:8000/proxy";
const pending = { run_id: id, status: "running" };
const claude = fixture("claude.sse");
const frame = event => `id: ${event.sequence}\ndata: ${JSON.stringify(event)}\n\n`;
const first = claude.slice(0, claude.indexOf("id: 4"));
const json = (body, status = 200) => Response.json(body, { status });
const failure = (status, error) => json({ error }, status);
const sse = body => new Response(body, { headers: { "Content-Type": "text/event-stream; charset=utf-8" } });
const code = (code, status) => error => error instanceof HAgentError && error.code === code && error.status === status;

async function collect(iterator) {
  const values = [];
  for await (const event of iterator) values.push(event);
  return values;
}

function setup(t, ...responses) {
  const calls = [];
  t.mock.method(globalThis, "fetch", async (url, init) => {
    calls.push({ path: url.slice(root.length), ...init });
    const next = responses.shift();
    if (typeof next === "function") return next(init);
    if (!next) throw Error("unexpected request");
    return next;
  });
  t.after(() => {
    assert.equal(responses.length, 0);
    for (const call of calls) {
      assert.equal(call.headers.Authorization, "Bearer " + token);
      assert.ok(call.path.startsWith("/api/v1/") && !call.path.includes(token));
      assert.equal(call.redirect, "error");
      assert.equal(call.credentials, "omit");
    }
  });
  return { client: new HAgent({ baseUrl: root + "/", token }), calls };
}

test("discovery, scoped names, paginated history and explicit forget", async t => {
  const cap = { mode: "local", limits: {}, providers: {} };
  const name = "a/b %?#☃";
  const page = { ...HistoryPage, conversation_id: name };
  const { client, calls } = setup(t, json(cap), json(SessionList), json(page), json(Forgotten));
  assert.deepEqual(await client.capabilities(), cap);
  assert.deepEqual(await client.list(), SessionList.sessions);
  const session = client.session(name);
  assert.deepEqual(await session.history({ limit: 5, before: "+/=" }), page);
  await client.session(Forgotten.forgotten).forget();
  assert.equal(calls[2].path, "/api/v1/sessions/" + encodeURIComponent(name) + "/history?limit=5&before=%2B%2F%3D");
  assert.equal(calls[3].method, "DELETE");
  assert.ok(!JSON.stringify({ client, session }).includes(token));
  assert.throws(() => client.session(".."), code("invalid_request"));
});

test("submit once, preserve empty effort, zero recall and independent selectors", async t => {
  const { client, calls } = setup(t, json(pending, 202), sse(claude));
  const { conversation_id, ...turn } = RunRequest;
  const settings = { model: "example", account: "acct", profile: "fast", effort: "", history_turns: 0 };
  const run = await client.session(conversation_id).run({ ...turn, ...settings, idempotencyKey: "key" });
  assert.equal(run.runId, id);
  assert.equal(calls[0].headers["Idempotency-Key"], "key");
  assert.deepEqual(JSON.parse(calls[0].body), { ...RunRequest, ...settings });
  assert.equal(calls[0].method, "POST");
  let draft = "";
  for await (const event of run.stream()) {
    if (event.type === "assistant.delta") draft += event.text;
    if (event.type === "assistant.message") draft = event.text;
  }
  assert.equal(draft, Job.result.response);
  assert.deepEqual(await run.result(), Job.result);
  assert.equal(calls.length, 2);
});

test("UTF-8 byte splits, split CRLF, repeated IDs, comments and final frame without newline", async t => {
  const data = (first + claude).trimEnd().replaceAll("Café", "中文🍀").replaceAll("\n", "\r\n");
  const { client } = setup(t, sse(new ReadableStream({
    start(controller) {
      for (const byte of new TextEncoder().encode(data)) controller.enqueue(Uint8Array.of(byte));
      controller.close();
    },
  })));
  const events = await collect(client.run(id).stream({ after: 3 }));
  assert.deepEqual(events.map(e => e.sequence), [4, 5, 6, 7]);
  assert.equal(events.at(-1).response, "中文🍀 is open.");
});

for (const name of ["codex", "storage-failed", "cancelled"]) {
  test("preserve terminal fields from " + name, async t => {
    const data = fixture(name + ".sse");
    const expected = JSON.parse(data.trim().split("data: ").at(-1));
    const { client } = setup(t, sse(data));
    const run = client.run(expected.run_id);
    const events = await collect(run.stream());
    assert.deepEqual(events.at(-1), expected);
    assert.deepEqual(await run.result(), expected);
    assert.ok(!events.some(e => e.type === "assistant.delta"));
  });
}

test("interrupted stream checks status, reopens at accepted sequence and suppresses duplicates", async t => {
  const { client, calls } = setup(t, sse(first), json(pending), sse(claude));
  const events = await collect(client.run(id).stream());
  assert.deepEqual(events.map(e => e.sequence), [1, 2, 3, 4, 5, 6, 7]);
  assert.equal(calls[2].path, `/api/v1/runs/${id}/events?after=3`);
  assert.ok(calls.every(c => c.method === "GET"));
});

test("status wins reconnect race, terminal cursor does not repeat", async t => {
  const { client } = setup(t, sse(""), json(Job), sse(""), json(Job));
  const run = client.run(id);
  assert.deepEqual(await collect(run.stream({ after: 6 })), [Job.result]);
  assert.deepEqual(await collect(run.stream({ after: 7 })), []);
});

for (const [name, response] of [
  ["HTTP", failure(410, "replay_gap")], ["SSE", sse(fixture("gap.sse"))],
  ["sequence", sse(frame(Job.result))],
]) {
  test(name + " gap recovers oversized terminal through status", async t => {
    const result = { ...Job.result, response: "x".repeat(1100000) };
    const { client, calls } = setup(t, response, json({ ...Job, result }));
    const events = await collect(client.run(id).stream({ after: 2 }));
    assert.deepEqual(events[0], { type: "gap", run_id: id, after: 2 });
    assert.equal(events.length, 2);
    assert.ok(events[1].response === result.response);
    assert.equal(calls[1].path, `/api/v1/runs/${id}`);
  });
}

test("local abort leaves run active, explicit cancel can lose to commit", async t => {
  const { client, calls } = setup(t, json(pending), json(Job));
  const run = client.run(id);
  const controller = new AbortController();
  const result = run.result({ signal: controller.signal });
  setTimeout(() => controller.abort(), 20);
  await assert.rejects(result, code("aborted"));
  assert.equal(calls.length, 1);
  assert.deepEqual(await run.cancel(), Job);
  assert.equal(calls[1].path, `/api/v1/runs/${id}/cancel`);
  assert.equal(calls[1].method, "POST");
  assert.deepEqual(await run.result(), Job.result);
});

test("accepted then lost differs from unknown ID, no resubmission", async t => {
  const { client, calls } = setup(t, json(pending), failure(404, "not_found"), failure(404, "not_found"));
  const run = await client.submit(RunRequest);
  await assert.rejects(run.result(), code("run_lost", 404));
  await assert.rejects(client.run(id).status(), code("not_found", 404));
  assert.equal(calls.filter(c => c.method === "POST").length, 1);
});

test("uncertain POST is never retried", async t => {
  const { client, calls } = setup(t, () => { throw Error(token); });
  await assert.rejects(client.submit(RunRequest), code("transport"));
  assert.equal(calls.length, 1);
});

test("request errors retain HTTP status and wire codes", async t => {
  const pairs = [[400,"invalid_cursor"],[401,"unauthorized"],[403,"selector_not_granted"],
    [409,"session_busy"],[409,"key_conflict"],[429,"busy"],[503,"history_unavailable"]];
  const { client } = setup(t, ...pairs.map(([s,c]) => failure(s,c)));
  for (const [status, error] of pairs) await assert.rejects(client.list(), code(error, status));
});

test("reject malformed events and mismatched IDs", async t => {
  const { client } = setup(t, sse("id: 1\ndata: {\n\n"), sse(frame(Job.result).replace("id: 7", "id: 8")),
    sse(frame({ ...Job.result, run_id: "other" })), json({ ...Job, result: undefined }));
  const run = client.run(id);
  for (let i = 0; i < 3; i++) await assert.rejects(collect(run.stream()), code("invalid_response"));
  await assert.rejects(run.status(), code("invalid_response"));
  await assert.rejects(collect(run.stream({ after: -1 })), code("invalid_cursor"));
});

test("network outage covers both the stream and the following status request", async t => {
  const offline = () => { throw TypeError("disconnected"); };
  const { client, calls } = setup(t, json(pending), sse(first), offline, offline, offline, sse(claude));
  const run = await client.submit(RunRequest);
  assert.deepEqual((await collect(run.stream())).map(e => e.sequence), [1,2,3,4,5,6,7]);
  assert.equal(calls.filter(c => c.method === "POST").length, 1);
  assert.equal(calls.at(-1).path, `/api/v1/runs/${id}/events?after=3`);
});

test("an interrupted partial frame does not advance the replay cursor", async t => {
  const { client, calls } = setup(t, sse(first + 'id: 4\ndata: {"run_'), json(pending), sse(claude));
  const events = await collect(client.run(id).stream());
  assert.deepEqual(events.map(e => e.sequence), [1,2,3,4,5,6,7]);
  assert.ok(calls.at(-1).path.endsWith("?after=3"));
});

const progress = {
  run_id: id, sequence: 4, provider: "claude", type: "context.updated", detail: "private fixture",
};

test("unknown progress consumes its ID without exposing payload or signalling a gap", async t => {
  const data = first + frame(progress) + frame(progress) + claude.slice(claude.indexOf("id: 5"));
  const { client, calls } = setup(t, sse(data));
  const run = client.run(id);
  const events = await collect(run.stream());
  assert.deepEqual(events.map(e => e.sequence), [1, 2, 3, 5, 6, 7]);
  assert.ok(!JSON.stringify(events).includes(progress.detail));
  assert.deepEqual(await run.result(), Job.result);
  assert.equal(calls.length, 1);
});

test("reconnect after unknown progress resumes at its ID and emits the final outcome once", async t => {
  const { client, calls } = setup(t, sse(first + frame(progress)), json(pending), sse(claude));
  const run = client.run(id);
  const events = await collect(run.stream());
  assert.equal(calls.at(-1).path, `/api/v1/runs/${id}/events?after=4`);
  assert.deepEqual(events.map(e => e.sequence), [1, 2, 3, 5, 6, 7]);
  assert.deepEqual(events.at(-1), Job.result);
  assert.deepEqual(await run.result(), Job.result);
});

test("unknown progress cannot conceal a real sequence gap", async t => {
  const { client } = setup(t, sse(first + frame({ ...progress, sequence: 5 })), json(Job));
  assert.deepEqual((await collect(client.run(id).stream())).slice(3),
    [{ type: "gap", run_id: id, after: 3 }, Job.result]);
});

test("reject malformed envelopes, reserved lifecycle types and malformed known events", async t => {
  const invalid = [
    { type: "run.future" }, { status: null }, { status: "running" }, { status: "completed" },
    { type: 42 }, { type: " " }, { type: undefined }, { provider: undefined }, { provider: "" },
    { run_id: "other" }, { sequence: 0 }, { sequence: 4.5 }, { requested_model: 9 },
    { type: "assistant.delta" }, { type: "assistant.message", text: 3 }, { type: "tool.started", tool: 1 },
    { type: "run.failed", status: "failed" }, { type: "run.completed", status: "completed" },
  ].map(fields => frame({ ...progress, ...fields }));
  invalid.push(frame(progress).replace("id: 4", "id: 5"), frame(progress).slice(6));
  const { client } = setup(t, ...invalid.map(sse), json({ ...Job, result: progress }));
  const run = client.run(id);
  for (const data of invalid) await assert.rejects(collect(run.stream({ after: 3 })), code("invalid_response"), data);
  await assert.rejects(run.status(), code("invalid_response"));
});
