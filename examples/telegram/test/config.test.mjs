// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, readdirSync, rmSync, statSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { configure, openState } from "../config.mjs";

const env = { TELEGRAM_BOT_TOKEN: "123:dummy", TELEGRAM_ALLOWED_CHAT_IDS: "11, 22", H_AGENT_TOKEN: "private" };

test("startup requires private chat IDs, known provider and trusted transport", () => {
  assert.deepEqual([...configure(env).allowed], [11, 22]);
  for (const ids of [undefined, "", "0", "1,", "-77", "1.5", "1e2", "9007199254740992"]) {
    assert.throws(() => configure({ ...env, TELEGRAM_ALLOWED_CHAT_IDS: ids }));
  }
  for (const url of ["http://remote.example", "https://user:pass@example.com", "http://localhost@evil.example"]) {
    assert.throws(() => configure({ ...env, H_AGENT_URL: url }));
  }
  for (const override of [{ H_AGENT_PROVIDER: "other" }, { H_AGENT_TOKEN: "" }, { TELEGRAM_BOT_TOKEN: "bad" }]) {
    assert.throws(() => configure({ ...env, ...override }));
  }
});

test("private state survives restart, drops unavailable tuning and contains no tokens", t => {
  const dir = mkdtempSync(join(tmpdir(), "h-agent-telegram-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const config = configure({ ...env, XDG_STATE_HOME: dir });
  const info = { model: { allowed: ["large"] }, efforts: ["high"] };
  const chat = { session: "tg-test", recent: [51], model: "large", effort: "high", recall: false };
  const store = openState(config, info);
  store.state[11] = chat;
  store.save();
  assert.deepEqual(openState(config, info).state[11], chat);
  const local = openState(config, { model: { fixed: "small" }, efforts: [] });
  assert.equal(local.state[11].model, undefined);
  assert.equal(local.state[11].effort, undefined);
  assert.deepEqual(readdirSync(config.dir), ["123.json"]);
  const path = join(config.dir, "123.json");
  assert.equal(statSync(path).mode & 0o777, 0o600);
  assert.doesNotMatch(readFileSync(path, "utf8"), /private|dummy/);
});
