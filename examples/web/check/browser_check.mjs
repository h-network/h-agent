// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// sdk/test/installed.py provides the real loopback service and disposable CLIs.
import assert from "node:assert/strict";

export async function checkDemo(browser, origin, token) {
  const page = await browser.newPage({ viewport: { width: 1000, height: 800 } });
  page.setDefaultTimeout(10000);
  const connect = async () => {
    await page.fill("#token", token);
    await page.click("#connect-form button");
    await page.waitForSelector("#sessions:not([hidden])");
    assert.equal(await page.inputValue("#token"), "");
  };
  const create = async name => {
    await page.fill("#new-name", name);
    await page.click("#new-form button");
    await page.waitForFunction(n => document.querySelector("#title").textContent === n, name);
    await page.waitForSelector("#send:enabled");
    assert.ok(await page.isHidden("#error"));
    assert.equal((await page.innerText("#log")).trim(), "");
    assert.ok(await page.isHidden("#older"));
  };
  try {
    await page.goto(origin);
    await connect();
    await create("research");
    await page.selectOption("#provider", "claude");
    // The returned model text must remain plain text, including after reload.
    await page.fill("#prompt", "[[tool]][[say=first <img src=x>]]");
    await page.click("#send");
    await page.waitForSelector("#log .usage");
    assert.equal(await page.innerText("#log .turn:last-child .text"), "first <img src=x>");
    assert.equal(await page.locator("#log img").count(), 0);
    assert.match(await page.innerText("#log"), /Bash: done/);
    assert.match(await page.innerText("#log"), /x_unknown_counter/);
    await page.getByRole("button", { name: "research" }).waitFor();
    await create("fresh");
    await page.fill("#prompt", "[[slow=10]]");
    await page.click("#send");
    await page.waitForSelector("#stop:enabled");
    assert.ok(await page.isDisabled("#new-name"));
    assert.ok(await page.getByRole("button", { name: "research" }).isDisabled());
    await page.waitForFunction(() => document.querySelector(".draft .text")?.textContent);
    await page.click("#stop");
    await page.waitForFunction(() => document.querySelector("#log").innerText.includes("status: cancelled"));
    await page.reload();
    await connect();
    assert.equal(await page.getByRole("button", { name: "fresh" }).count(), 0);
    await page.getByRole("button", { name: "research" }).click();
    await page.waitForFunction(() => document.querySelector("#log").innerText.includes("first <img"));
    assert.equal(await page.locator("#log img").count(), 0);
    assert.equal(await page.locator("#log .turn").count(), 2);
    assert.equal(await page.locator("input,select,textarea").evaluateAll(nodes =>
      nodes.filter(n => !(n.labels?.length || n.getAttribute("aria-label"))).length), 0);
    await page.setViewportSize({ width: 320, height: 700 });
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth));
  } finally {
    await page.close();
  }
}
