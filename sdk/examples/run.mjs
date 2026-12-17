// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { HAgent } from "@h-network/h-agent";

const client = new HAgent({ baseUrl: process.env.H_AGENT_URL, token: process.env.H_AGENT_TOKEN });
const [conversation, provider, prompt] = process.argv.slice(2);
if (!conversation || !provider || !prompt) throw Error("Supply conversation, provider and prompt");
const run = await client.session(conversation).run({ provider, prompt });
for await (const event of run.stream()) {
  if (event.type === "gap") console.error("Missed events. Waiting for the final result.");
  if (event.type === "tool.started") console.error("Running", event.tool ?? "tool");
}
const result = await run.result();
if (result.status === "completed") {
  console.log(result.response);
} else {
  console.error(result.status, result.error?.code ?? "");
  if (result.error?.code === "storage_failed") console.log(result.response);
  process.exitCode = 1;
}
