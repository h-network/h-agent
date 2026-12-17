// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
export type Provider = "claude" | "codex" | "agy" | "grok";
export type Effort = "" | "none" | "minimal" | "low" | "medium" | "high" | "xhigh" | "max" | "ultra";
export interface Options { signal?: AbortSignal }
export interface Turn {
  provider: Provider;
  prompt: string;
  model?: string;
  effort?: Effort;
  profile?: string;
  account?: string;
  history_turns?: number;
  history_age?: string;
  history_budget_bytes?: number;
  idempotencyKey?: string;
}
export interface Submission extends Turn { conversation_id: string }
export interface Exchange {
  run_id: string;
  prompt: string;
  response: string;
  completed_at: string;
}
export interface HistoryPage {
  conversation_id: string;
  exchanges: Exchange[];
  has_more: boolean;
  next_cursor: string | null;
}
export interface HistoryOptions extends Options { limit?: number; before?: string }
export interface StreamOptions extends Options { after?: number }
interface Envelope {
  run_id: string;
  sequence: number;
  provider: Provider;
  requested_model?: string;
  agent_name?: string;
}
export interface JobError { code: string; message: string; exit_code?: number }
export type Result = Envelope & {
  model?: string;
  vendor_session_id?: string;
  duration_ms?: number;
  history_turns_included?: number;
  history_truncated?: boolean;
  usage?: Record<string, unknown>;
  usage_is_incomplete?: boolean;
} & (
  | { type: "run.completed"; status: "completed"; response: string }
  | { type: "run.failed"; status: "failed"; error: JobError; response?: string; vendor_status?: "completed" }
  | { type: "run.cancelled"; status: "cancelled" }
);
export interface Snapshot {
  run_id: string;
  status: "queued" | "running" | "cancelling" | Result["status"];
  result?: Result;
}
export type RunEvent = Result | (Envelope & (
  | { type: "run.started" }
  | { type: "assistant.delta" | "assistant.message"; text: string }
  | { type: "tool.started" | "tool.completed"; tool?: string; call_id?: string }
));
export interface Gap { type: "gap"; run_id: string; after: number }
export type StreamEvent = RunEvent | Gap;
interface Limit { default: number | null; max: number | null }
export interface ProviderInfo {
  installed: boolean;
  available: boolean;
  reason?: "not_installed" | "local_unsupported";
  streaming: "delta+message" | "delta" | "message";
  efforts: Effort[];
  model: { fixed: string } | {
    allowed: string[] | null;
    preferences: { model: string; effort?: Effort }[];
    entitlement: "unverified";
  };
  accounts: { name: string; state: "prepared" | "missing" }[];
  profiles: { name: string; history: { turns: number; budget_bytes: number; age_seconds: number | null } }[];
}
export interface Capabilities {
  mode: "hosted" | "local";
  limits: {
    prompt_bytes: number;
    history: { turns: Limit; budget_bytes: Limit; age_seconds: Limit };
  };
  providers: Record<Provider, ProviderInfo>;
}
