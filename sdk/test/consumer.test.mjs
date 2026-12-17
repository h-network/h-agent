// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import test from "node:test";
import { execFileSync } from "node:child_process";
import { mkdtempSync, writeFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

test("clean consumer imports the packed public JS and declarations offline", t => {
  const cwd = mkdtempSync(join(tmpdir(), "h-agent-consumer-"));
  t.after(() => rmSync(cwd, { force: true, recursive: true }));
  const packed = execFileSync("npm", ["pack", "--ignore-scripts", "--silent", "--pack-destination", cwd],
    { encoding: "utf8" }).trim();
  writeFileSync(join(cwd, "package.json"), '{"type":"module","private":true}');
  execFileSync("npm", ["install", "--offline", "--ignore-scripts", "--no-audit", "--no-fund", "./" + packed], { cwd });
  writeFileSync(join(cwd, "consumer.ts"), `
    import { HAgent, HAgentError, type StreamEvent, type Result } from "@h-network/h-agent";
    const client = new HAgent({ baseUrl: "http://localhost", token: "fixture" });
    if (client.run("attached").runId !== "attached") throw Error();
    async function example() {
      const session = client.session("research");
      const run = await session.run({ provider: "codex", prompt: "Hello" });
      for await (const event of run.stream()) {
        const e: StreamEvent = event;
        if (e.type === "gap") console.log(e.after);
      }
      const result: Result = await run.result();
      if (result.status === "failed") console.log(result.error.code);
      if (result.status === "completed") console.log(result.response.toUpperCase());
    }
    if (new HAgentError("transport").code !== "transport") throw Error();
  `);
  execFileSync(process.execPath, [resolve("node_modules/typescript/bin/tsc"), "--strict",
    "--module", "NodeNext", "--target", "ES2022", "consumer.ts"], { cwd, stdio: "inherit" });
  execFileSync(process.execPath, ["consumer.js"], { cwd });
});
