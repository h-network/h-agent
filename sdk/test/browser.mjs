// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// Disposable, loopback-only browser checks. No browser dependency ships with the SDK.
import { createRequire } from "node:module";
import { randomUUID } from "node:crypto";
import { readFileSync } from "node:fs";
import { createServer } from "node:http";
import { once } from "node:events";
import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { join } from "node:path";

const { chromium } = createRequire(import.meta.url)("playwright-core");
const dir = process.env.SDK_FIXTURES || fileURLToPath(new URL("../../api/v1/fixtures/", import.meta.url));
const fixture = file => readFileSync(join(dir, file), "utf8");
const { Job } = JSON.parse(fixture("examples.json"));
const token = randomUUID();
const text = '中文🪴 <img src=x onerror="window.executed=1"><script>window.executed=1</script>';
const wire = fixture("claude.sse").trimEnd().replaceAll("Café", JSON.stringify(text).slice(1,-1));
const events = Buffer.from(wire);
const requests = [];
const server = createServer((req, res) => {
  if (req.url === "/") {
    res.writeHead(200, { "content-type": "text/html" });
    return res.end("<!doctype html><meta charset=utf-8><pre></pre>");
  }
  if (/^\/sdk\/[a-z]+\.js$/.test(req.url)) {
    res.writeHead(200, { "content-type": "text/javascript" });
    return res.end(readFileSync("dist/" + req.url.split("/").pop()));
  }
  // Desktop Chrome also requests a page icon. It must remain unauthenticated.
  if (req.method === "GET" && req.url === "/favicon.ico" && !req.headers.authorization)
    return res.writeHead(204).end();
  requests.push([req.method, req.url]);
  if (req.headers.authorization !== "Bearer " + token) return res.writeHead(401).end();
  if (req.url === "/api/v1/runs") {
    req.resume();
    return res.writeHead(202, { "content-type": "application/json" })
      .end(JSON.stringify({ run_id: Job.run_id, status: "running" }));
  }
  if (req.url === "/api/v1/runs/" + Job.run_id + "/events?after=0") {
    res.writeHead(200, { "content-type": "text/event-stream" });
    const split = events.indexOf("🪴") + 2;
    res.write(events.subarray(0, split));
    return setTimeout(() => res.end(events.subarray(split)), 30);
  }
  res.writeHead(404).end();
});
server.listen(0, "127.0.0.1");
await once(server, "listening");
const origin = "http://127.0.0.1:" + server.address().port;
let browser;
try {
  browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  const page = await browser.newPage();
  const cdp = await page.context().newCDPSession(page);
  await cdp.send("Network.enable");
  let leaked = false, authenticated = 0;
  cdp.on("Network.requestWillBeSent", ({ request }) => {
    const url = new URL(request.url);
    if (url.origin !== origin || request.url.includes(token) || request.postData?.includes(token)) leaked = true;
    const auth = Object.entries(request.headers).find(([name]) => name.toLowerCase() === "authorization")?.[1];
    if (auth === "Bearer " + token && url.pathname.startsWith("/api/v1/")) authenticated++;
    else if (auth || url.pathname.startsWith("/api/")) leaked = true;
  });
  page.on("console", message => { if (message.text().includes(token)) leaked = true; });
  await page.goto(origin);
  const report = await page.evaluate(async token => {
    const { HAgent } = await import("/sdk/index.js");
    const client = new HAgent({ baseUrl: "", token });
    const run = await client.session("demo").run({ provider: "claude", prompt: "hello" });
    const view = document.querySelector("pre");
    const sequences = [];
    for await (const event of run.stream()) {
      sequences.push(event.sequence);
      if (event.type === "assistant.delta") view.textContent += event.text;
      if (event.type === "assistant.message") view.textContent = event.text;
    }
    const result = await run.result();
    return {
      sequences, text: view.textContent, response: result.response,
      unsafe: Boolean(window.executed || document.querySelector("img,script")),
      stored: Boolean(localStorage.length || sessionStorage.length || document.cookie ||
        (await indexedDB.databases()).length || document.documentElement.outerHTML.includes(token)),
    };
  }, token);
  assert.equal(leaked, false);
  assert.equal(authenticated, 2);
  assert.deepEqual(report, { sequences: [1,2,3,4,5,6,7], text: text + " is open.",
    response: text + " is open.", unsafe: false, stored: false });
  assert.deepEqual(requests, [["POST", "/api/v1/runs"], ["GET", "/api/v1/runs/" + Job.run_id + "/events?after=0"]]);
  console.log("Chromium", browser.version(), "passed authenticated UTF-8 SSE, terminal reconciliation and storage checks");
} finally {
  await browser?.close();
  server.close();
}
