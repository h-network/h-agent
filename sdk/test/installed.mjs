// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { createRequire } from "node:module";
import { readFileSync } from "node:fs";
import assert from "node:assert/strict";
import { checkDemo } from "../../examples/web/check/browser_check.mjs";

const { chromium } = createRequire(import.meta.url)("playwright-core");
const { origin, token, previous } = JSON.parse(readFileSync(0, "utf8"));

// The exact same public operations run from Node and from the browser page.
async function exercise({ baseUrl, module, name, token, previous }) {
  const { HAgent, HAgentError } = await import(module);
  const check = (condition, message) => { if (!condition) throw Error(message); };
  async function expectError(promise, code) {
    try { await promise; }
    catch (error) {
      check(error instanceof HAgentError && error.code === code, "Expected " + code + ", got " + error.code);
      return;
    }
    throw Error("Missing " + code);
  }
  const client = new HAgent({ baseUrl, token });
  const session = client.session(name + "/中文 %?#");
  if (previous) {
    await expectError(client.run(previous).status(), "not_found");
    check((await session.history()).exchanges.length === 3, "durable history");
    await session.forget();
    check(!(await client.list()).includes(session.id), "forget");
    return previous;
  }
  check((await client.capabilities()).providers.claude.available, "discovery");
  const turn = { provider: "claude", prompt: "[[slow=1]][[utf8]][[tool]][[incomplete]]", idempotencyKey: name };
  const run = await session.run(turn);
  const controller = new AbortController();
  const stream = run.stream({ signal: controller.signal });
  let after = 0;
  for await (const event of stream) {
    after = event.sequence;
    if (event.type === "assistant.delta") break;
  }
  check(after === 2, "first delta");
  const waiting = run.result({ signal: controller.signal });
  controller.abort();
  await expectError(waiting, "aborted");
  check((await session.run(turn)).runId === run.runId, "idempotency");
  await expectError(session.run({ ...turn, prompt: "different" }), "key_conflict");
  if (globalThis.goOffline) await globalThis.goOffline();
  const remainder = [];
  for await (const event of client.run(run.runId).stream({ after })) {
    check(event.sequence === ++after, "replay sequence");
    remainder.push(event.type);
  }
  check(remainder.join() === "tool.started,tool.completed,assistant.message,run.completed", "replay " + remainder.join());
  const result = await run.result();
  check(result.response === "ok é中文😀" && result.usage_is_incomplete && result.usage.x_unknown_counter === 5, "usage");
  const next = await session.run({ provider: "codex", prompt: "[[say=next]]" });
  check((await next.result()).response === "next", "cross-provider turn");
  const page = await session.history({ limit: 1 });
  check(page.has_more && page.exchanges[0].response === "next", "latest page");
  check((await session.history({ before: page.next_cursor })).exchanges[0].run_id === run.runId, "older page");
  const slow = await session.run({ provider: "claude", prompt: "[[slow=10]]" });
  for await (const event of slow.stream()) if (event.type === "assistant.delta") break;
  await expectError(session.forget(), "session_busy");
  await slow.cancel();
  check((await slow.result()).status === "cancelled", "explicit cancellation");
  const failed = await session.run({ provider: "codex", prompt: "[[fail]]" });
  check((await failed.result()).status === "failed", "job failure");
  check((await session.history()).exchanges.length === 2, "no partial writes");
  const overflow = await session.run({ provider: "claude", prompt: "[[deltas=620]]" });
  await overflow.result();
  const events = [];
  for await (const event of client.run(overflow.runId).stream()) events.push(event.type);
  check(events.join() === "gap,run.completed", "replay overflow");
  return run.runId;
}

const node = await exercise({ baseUrl: origin, module: "@h-network/h-agent", name: "node", token, previous: previous?.node });
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
try {
  const page = await browser.newPage();
  const cdp = await page.context().newCDPSession(page);
  await cdp.send("Network.enable");
  let leaked = false, posts = 0;
  cdp.on("Network.requestWillBeSent", ({ request }) => {
    const url = new URL(request.url);
    if (url.origin !== origin || request.url.includes(token) || request.postData?.includes(token)) leaked = true;
    if (url.pathname.startsWith("/api/")) {
      const auth = Object.entries(request.headers).find(([name]) => name.toLowerCase() === "authorization");
      if (!url.pathname.startsWith("/api/v1/") || auth?.[1] !== "Bearer " + token) leaked = true;
      if (request.method === "POST" && url.pathname === "/api/v1/runs") posts++;
    }
  });
  page.on("console", message => { if (message.text().includes(token)) leaked = true; });
  await page.exposeFunction("goOffline", async () => {
    await page.context().setOffline(true);
    setTimeout(() => page.context().setOffline(false), 1500);
  });
  await page.goto(origin);
  const web = await page.evaluate(exercise, { baseUrl: "", module: "/sdk/index.js", name: "web", token, previous: previous?.web });
  assert.equal(leaked, false);
  assert.equal(posts, previous ? 0 : 7);
  assert.ok(await page.evaluate(async key => !localStorage.length && !sessionStorage.length && !document.cookie &&
    !(await indexedDB.databases()).length && !document.documentElement.outerHTML.includes(key), token));
  if (!previous) await checkDemo(browser, origin, token);
  console.log(JSON.stringify({ node, web }));
} finally {
  await browser.close();
}
