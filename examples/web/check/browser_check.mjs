// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// Repeatable browser check for the demo, against check/fake_service.py.
// Needs Node 20+, playwright-core and a Chromium (CHROMIUM_PATH).
// usage: node browser_check.mjs DEMO_URL TOKEN
import { chromium } from "playwright-core";

const [, , url, token] = process.argv;
const browser = await chromium.launch({
  executablePath: process.env.CHROMIUM_PATH, headless: true,
  args: ["--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage"],
});
const page = await browser.newPage({ viewport: { width: 1000, height: 800 } });
let dialogs = 0;
page.on("dialog", (d) => { dialogs += 1; d.dismiss(); });
const failures = [];
const check = (name, ok, detail = "") => {
  console.log(`${ok ? "PASS" : "FAIL"} ${name}${ok ? "" : " " + detail}`);
  if (!ok) failures.push(name);
};
const text = (selector) => page.locator(selector).innerText();
const send = async (prompt) => {
  await page.fill("#prompt", prompt);
  await page.click("#send");
  await page.waitForFunction(() => !document.querySelector("#send").disabled, null, { timeout: 20000 });
};

try {
  await page.goto(url);
  await page.fill("#token", token);
  await page.click("#connect-form button");
  await page.waitForSelector("#sessions:not([hidden])");

  // A prior conversation with committed history.
  await page.fill("#new-name", "research");
  await page.click("#new-form button");
  check("new conversation is not an error", await page.isHidden("#error"), await text("#error"));
  await send("first <img src=x onerror=alert(1)> question");
  check("answer rendered as text", (await text("#log")).includes("ECHO: first <img") && dialogs === 0);

  // Start a fresh one from it: nothing of the old log may remain.
  await page.fill("#new-name", "fresh");
  await page.click("#new-form button");
  await page.waitForFunction(() => document.querySelector("#title").textContent === "fresh");
  check("fresh conversation: no error", await page.isHidden("#error"), await text("#error"));
  check("fresh conversation: log cleared", (await text("#log")).trim() === "", await text("#log"));
  check("fresh conversation: no Older", await page.isHidden("#older"));

  // Navigation is locked during a run; Stop acts on that run only.
  await page.fill("#prompt", "slow work");
  await page.click("#send");
  await page.waitForSelector("#stop:not([disabled])");
  check("conversation switching locked while running",
    await page.locator("#session-list button").first().isDisabled() && await page.isDisabled("#new-name"));
  await page.waitForTimeout(600);
  await page.click("#stop");
  await page.waitForFunction(() => /status: cancelled/.test(document.querySelector("#log").innerText), null, { timeout: 20000 });
  await page.waitForFunction(() => !document.querySelector("#send").disabled);
  check("switching unlocked afterwards", await page.locator("#session-list button").first().isEnabled());

  // Back to the prior conversation: its history, not the fresh one's.
  await page.locator("#session-list button", { hasText: "research" }).click();
  await page.waitForFunction(() => document.querySelector("#title").textContent === "research");
  await page.waitForFunction(() => document.querySelector("#log").innerText.includes("ECHO: first"));
  check("history belongs to the opened conversation", !(await text("#log")).includes("slow work"));

  // Accessible names and a narrow layout.
  const unnamed = await page.$$eval("input, select, textarea", (nodes) => nodes.filter((n) =>
    !(n.labels?.length || n.getAttribute("aria-label"))).map((n) => n.id));
  check("every field has a label", unnamed.length === 0, unnamed.join());
  await page.setViewportSize({ width: 320, height: 700 });
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  check("no horizontal overflow at 320px", overflow <= 0, `${overflow}px`);
} catch (error) {
  check("check ran to completion", false, error.message.split("\n")[0]);
}
await browser.close();
process.exit(failures.length ? 1 : 0);
