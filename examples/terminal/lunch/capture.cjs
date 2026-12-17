// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// The recorder drives the real controls and never injects a reply.
const fs = require("node:fs");
const assert = require("node:assert/strict");
const { chromium } = require("playwright-core");
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
const turns = [
  ["claude", "Who’s cheapest for 30 people?", /Maple Deli/i, /500/],
  ["codex", "Now it’s 40. Who still fits our budget?", /Olive Kitchen/i, /650/],
  ["grok", "Draft a booking request in one sentence. Include the total.", /Olive Kitchen/i, /650/]
];

async function record() {
  const { KEY, CHROMIUM_PATH, DESK, FRAMES } = process.env;
  delete process.env.KEY;
  const browser = await chromium.launch({ executablePath: CHROMIUM_PATH, headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1200, height: 608 }, deviceScaleFactor: 1.5 });
    const submissions = [], frames = [], cues = {};
    let lastReply;
    const cue = id => { cues[id] = Date.now() / 1000; };
    page.on("request", r => {
      if (r.method() === "POST" && r.url().endsWith("/api/v1/runs")) submissions.push(r.postDataJSON());
    });
    async function connect() {
      await page.goto(DESK + "/sdk/index.html");
      await page.locator("#token").fill(KEY);
      await page.locator("#connect button").click();
      await page.locator("main").waitFor();
      assert.equal(await page.locator("#connect").isVisible(), false);
      assert.equal(await page.evaluate(() => document.documentElement.scrollHeight), 608);
    }
    await connect();
    const cdp = await page.context().newCDPSession(page);
    cdp.on("Page.screencastFrame", frame => {
      cdp.send("Page.screencastFrameAck", { sessionId: frame.sessionId }).catch(() => {});
      const file = frames.length + ".png";
      frames.push({ file, time: frame.metadata.timestamp });
      fs.writeFileSync(FRAMES + "/" + file, Buffer.from(frame.data, "base64"));
    });
    await cdp.send("Page.startScreencast", { format: "png", everyNthFrame: 1 });
    await pause(2300);
    for (const [i, [id, question, vendor, total]] of turns.entries()) {
      cue(id);
      await page.locator('#choices button[value="' + id + '"]').click();
      await pause(i ? 1200 : 400);
      await page.locator("#question").pressSequentially(question, { delay: 48 });
      await pause(850);
      cue(id + "-submit");
      await page.locator("#ask .row button").click();
      await page.locator(".meta button").nth(i).waitFor({ timeout: 60000 });
      cue(id + "-answer");
      const reply = await page.locator(".answer").nth(i).innerText();
      const request = submissions[i];
      assert.equal(request.provider, id);
      assert.equal(request.conversation_id, "lunch");
      if (i) {
        assert.equal(request.prompt, question);
        assert.match(await page.locator(".meta").nth(i).innerText(), new RegExp("Used " + i + " earlier"));
      } else {
        assert.match(request.prompt, /Maple Deli.*16/);
      }
      console.log(id, reply);
      lastReply = reply;
      assert.match(reply, vendor);
      assert.match(reply, total);
      await pause(5800);
    }
    assert.equal(submissions.length, turns.length);
    const [download] = await Promise.all([
      page.waitForEvent("download"), page.locator(".meta button").last().click()
    ]);
    assert.equal(download.suggestedFilename(), "lunch.txt");
    assert.equal(fs.readFileSync(await download.path(), "utf8"), lastReply);
    cue("saved");
    await pause(3000);
    await cdp.send("Page.stopScreencast");
    assert.ok(frames.length > 10);
    fs.writeFileSync(FRAMES + "/frames.json", JSON.stringify({ frames, cues, end: Date.now() / 1000 }));
    // Outside the recording, verify that a reopened conversation survives and can be forgotten.
    await connect();
    assert.equal(await page.locator(".answer").count(), turns.length);
    page.once("dialog", dialog => dialog.accept());
    await page.locator("#forget").click();
    await page.locator(".answer").first().waitFor({ state: "detached" });
    await connect();
    assert.equal(await page.locator(".answer").count(), 0);
    console.log("Three real submissions. Reopen and forget passed.");
  } finally { await browser.close(); }
}
record().catch(error => { console.error(error.message.slice(0, 300)); process.exitCode = 1; });
