// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { aborted, check, HAgentError, transport } from "./errors.js";
import { frames, knownEvent, parseJSON, terminal } from "./sse.js";
import type { Capabilities, HistoryOptions, HistoryPage, Options, Result, Snapshot,
  StreamEvent, StreamOptions, Submission, Turn } from "./types.js";

export * from "./types.js";
export { HAgentError };

function segment(id: string) {
  if (!id || id === "." || id === "..") throw new HAgentError("invalid_request");
  return encodeURIComponent(id);
}

function interrupted(error: unknown) {
  return error instanceof HAgentError && error.code === "transport" && error.status === undefined;
}

function wait(signal?: AbortSignal, retry = 0) {
  aborted(signal);
  return new Promise<void>((resolve, reject) => {
    const stop = () => { clearTimeout(timer); reject(new HAgentError("aborted")); };
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", stop);
      resolve();
    }, 250 * 2 ** retry);
    signal?.addEventListener("abort", stop, { once: true });
  });
}

interface RequestOptions extends Options {
  method?: "GET" | "POST" | "DELETE";
  data?: object;
  key?: string;
  stream?: boolean;
}

class API {
  #root: string;
  #token: string;

  constructor({ baseUrl, token }: { baseUrl: string; token: string }) {
    let root: URL;
    try { root = new URL(baseUrl || "/", globalThis.location?.href); }
    catch { throw new HAgentError("invalid_configuration"); }
    if (!/^https?:$/.test(root.protocol) || root.username || root.password || root.search || root.hash
        || !token?.trim() || /[\r\n]/.test(token)) throw new HAgentError("invalid_configuration");
    this.#root = root.href.replace(/\/+$/, "") + "/api/v1";
    this.#token = token;
  }

  async request(path: string, { signal, method = "GET", data, key, stream }: RequestOptions) {
    aborted(signal);
    const headers: Record<string, string> = {
      Authorization: "Bearer " + this.#token,
      Accept: stream ? "text/event-stream" : "application/json",
    };
    if (data) headers["Content-Type"] = "application/json";
    if (key !== undefined) headers["Idempotency-Key"] = key;
    try {
      const response = await fetch(this.#root + path, {
        method, headers, signal, body: JSON.stringify(data), redirect: "error", credentials: "omit", cache: "no-store",
      });
      if (!response.ok) {
        const { status } = response;
        const body = await response.text();
        let code = "http_error";
        try {
          const value = JSON.parse(body)?.error;
          if (typeof value === "string" && /^[a-z_]+$/.test(value)) code = value;
        } catch { /* No server diagnostics in exceptions. */ }
        throw new HAgentError(code, status);
      }
      return response;
    } catch (error) { return transport(error, signal); }
  }

  async json(path: string, { signal, ...options }: RequestOptions) {
    const response = await this.request(path, { signal, ...options });
    try { return parseJSON(await response.text()); }
    catch (error) { return transport(error, signal); }
  }
}

function snapshot(value: any, id?: string): Snapshot {
  check(typeof value?.run_id === "string" && value.run_id && (!id || id === value.run_id));
  if (value.result) {
    check(knownEvent(value.result, value.run_id));
    check(terminal(value.result) && value.status === value.result.status);
  } else check(["queued", "running", "cancelling"].includes(value.status));
  return value;
}

export class HAgent {
  #api: API;
  constructor(options: { baseUrl: string; token: string }) { this.#api = new API(options); }

  async capabilities({ signal }: Options = {}): Promise<Capabilities> {
    const info = await this.#api.json("/capabilities", { signal });
    check(info?.providers && info.limits && ["local", "hosted"].includes(info.mode));
    return info;
  }

  async list({ signal }: Options = {}): Promise<string[]> {
    const names = (await this.#api.json("/sessions", { signal }))?.sessions;
    check(Array.isArray(names) && names.every(name => typeof name === "string"));
    return names;
  }

  session(id: string) { return new Session(this, this.#api, id); }
  run(runId: string) { return new Run(this.#api, runId); }

  async submit({ idempotencyKey, ...request }: Submission, { signal }: Options = {}) {
    const job = snapshot(await this.#api.json("/runs", { signal, method: "POST", data: request, key: idempotencyKey }));
    return new Run(this.#api, job.run_id, job);
  }
}

export class Session {
  #client: HAgent;
  #api: API;
  #path: string;
  constructor(client: HAgent, api: API, readonly id: string) {
    this.#client = client;
    this.#api = api;
    this.#path = "/sessions/" + segment(id);
  }

  run(turn: Turn, options?: Options) {
    return this.#client.submit({ ...turn, conversation_id: this.id }, options);
  }

  async history({ signal, limit, before }: HistoryOptions = {}): Promise<HistoryPage> {
    const query = new URLSearchParams();
    if (limit !== undefined) query.set("limit", String(limit));
    if (before !== undefined) query.set("before", before);
    const page = await this.#api.json(this.#path + "/history" + (query.size ? "?" + query : ""), { signal });
    check(page?.conversation_id === this.id && Array.isArray(page.exchanges)
      && typeof page.has_more === "boolean" && (page.next_cursor === null || typeof page.next_cursor === "string"));
    return page;
  }

  async forget({ signal }: Options = {}): Promise<void> {
    const reply = await this.#api.json(this.#path, { signal, method: "DELETE" });
    check(reply?.forgotten === this.id);
  }
}

export class Run {
  #api: API;
  #path: string;
  #known: boolean;
  #terminal?: Result;
  constructor(api: API, readonly runId: string, job?: Snapshot) {
    this.#api = api;
    this.#path = "/runs/" + segment(runId);
    this.#known = !!job;
    this.#terminal = job?.result;
  }

  #error(error: unknown): never {
    if (this.#known && error instanceof HAgentError && error.status === 404)
      throw new HAgentError("run_lost", 404);
    throw error;
  }

  async #snapshot(cancel: boolean, signal?: AbortSignal) {
    try {
      const value = cancel ? await this.#api.json(this.#path + "/cancel", { signal, method: "POST" })
        : await this.#api.json(this.#path, { signal });
      const job = snapshot(value, this.runId);
      this.#known = true;
      if (job.result) this.#terminal = job.result;
      return job;
    } catch (error) { return this.#error(error); }
  }

  status({ signal }: Options = {}) { return this.#snapshot(false, signal); }
  cancel({ signal }: Options = {}) { return this.#snapshot(true, signal); }

  async result({ signal }: Options = {}): Promise<Result> {
    aborted(signal);
    let retries = 0;
    while (!this.#terminal) {
      try {
        const job = await this.status({ signal });
        if (job.result) return job.result;
        retries = 0;
      } catch (error) {
        if (!interrupted(error) || retries >= 4) throw error;
        await wait(signal, retries++);
        continue;
      }
      await wait(signal);
    }
    return this.#terminal;
  }

  async *stream({ after = 0, signal }: StreamOptions = {}): AsyncGenerator<StreamEvent> {
    if (!Number.isSafeInteger(after) || after < 0) throw new HAgentError("invalid_cursor");
    let retries = 0;
    while (true) {
      let gap = false;
      try {
        const response = await this.#api.request(this.#path + "/events?after=" + after, { signal, stream: true });
        this.#known = true;
        for await (const { sequence, event } of frames(response, this.runId, signal)) {
          aborted(signal);
          if (sequence <= after) continue;
          if (sequence !== after + 1) { gap = true; break; }
          after = sequence;
          retries = 0;
          if (!event) continue;
          if (terminal(event)) this.#terminal = event;
          yield event;
          if (terminal(event)) return;
        }
      } catch (error) {
        if (error instanceof HAgentError && error.code === "replay_gap") gap = true;
        else if (!interrupted(error)) this.#error(error);
      }
      if (gap) {
        yield { type: "gap", run_id: this.runId, after };
        const terminal = await this.result({ signal });
        if (terminal.sequence > after) yield terminal;
        return;
      }
      // The status check can fail in the same outage as the stream.
      // Share a retry budget until the cursor actually advances.
      let job: Snapshot | undefined;
      try { job = await this.status({ signal }); }
      catch (error) { if (!interrupted(error)) throw error; }
      if (job?.result) {
        if (job.result.sequence > after + 1) yield { type: "gap", run_id: this.runId, after };
        if (job.result.sequence > after) yield job.result;
        return;
      }
      if (retries >= 4) throw new HAgentError("transport");
      await wait(signal, retries++);
    }
  }
}
