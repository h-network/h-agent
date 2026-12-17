// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { check, HAgentError, transport, aborted } from "./errors.js";
import type { Result, RunEvent } from "./types.js";

export function parseJSON(text: string) {
  try { return JSON.parse(text); }
  catch { throw new HAgentError("invalid_response"); }
}

export function terminal(event: RunEvent): event is Result {
  return event.type === "run.completed" || event.type === "run.failed" || event.type === "run.cancelled";
}

// False means a valid extension frame. Malformed records must still fail.
export function knownEvent(event: any, id: string): event is RunEvent {
  check(event?.run_id === id && Number.isSafeInteger(event.sequence) && event.sequence > 0
    && ["claude", "codex", "agy", "grok"].includes(event.provider)
    && typeof event.type === "string" && event.type.trim()
    && (!("agent_name" in event) || typeof event.agent_name === "string")
    && (!("requested_model" in event) || typeof event.requested_model === "string"));
  switch (event.type) {
    case "run.started": break;
    case "tool.started": case "tool.completed":
      check((!("tool" in event) || typeof event.tool === "string")
        && (!("call_id" in event) || typeof event.call_id === "string"));
      break;
    case "assistant.delta": case "assistant.message": check(typeof event.text === "string"); break;
    case "run.completed": check(event.status === "completed" && typeof event.response === "string"); break;
    case "run.cancelled": check(event.status === "cancelled"); break;
    case "run.failed":
      check(event.status === "failed" && typeof event.error?.code === "string"
        && typeof event.error.message === "string");
      break;
    default:
      check(!event.type.startsWith("run.") && !("status" in event));
      return false;
  }
  return true;
}

// Keep a partial line across reads. CRLF may itself straddle two chunks.
async function* lines(body: ReadableStream<Uint8Array>, signal?: AbortSignal) {
  const reader = body.getReader();
  const decoder = new TextDecoder("utf-8", { fatal: true });
  let partial = "", cr = false;
  try {
    while (true) {
      aborted(signal);
      const { value, done } = await reader.read();
      aborted(signal);
      let chunk: string;
      try { chunk = decoder.decode(value, { stream: !done }); }
      catch { throw new HAgentError(done ? "transport" : "invalid_response"); }
      if (chunk) {
        if (cr && chunk.startsWith("\n")) chunk = chunk.slice(1);
        cr = chunk.endsWith("\r");
        const parts = chunk.split(/\r\n|\r|\n/);
        parts[0] = partial + parts[0];
        partial = parts.pop()!;
        yield* parts;
      }
      if (done) break;
    }
    if (partial) yield partial;
    yield null;
  } catch (error) { transport(error, signal); }
  finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

export async function* frames(response: Response, runId: string, signal?: AbortSignal):
    AsyncGenerator<{ sequence: number; event?: RunEvent }> {
  check(response.body && response.headers.get("content-type")?.split(";")[0].trim() === "text/event-stream");
  let id = "", kind = "", data: string[] = [];
  for await (const line of lines(response.body, signal)) {
    if (!line) {
      if (data.length) {
        // An EOF can split a JSON object. Replay from the previous complete
        // frame, but still accept complete final data without a blank line.
        let event;
        try { event = parseJSON(data.join("\n")); }
        catch (error) {
          if (line === null) throw new HAgentError("transport");
          throw error;
        }
        if (kind === "gap" && event?.error === "replay_gap") throw new HAgentError("replay_gap");
        const known = knownEvent(event, runId);
        check(id === String(event.sequence));
        // Retain only the cursor for unrecognized progress.
        yield { sequence: event.sequence, event: known ? event : undefined };
      }
      id = kind = "";
      data = [];
    } else {
      const match = /^(id|event|data): ?(.*)$/s.exec(line);
      if (match?.[1] === "id") id = match[2];
      if (match?.[1] === "event") kind = match[2];
      if (match?.[1] === "data") data.push(match[2]);
    }
  }
}
