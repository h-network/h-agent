// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
export class HAgentError extends Error {
  readonly name = "HAgentError";
  constructor(readonly code: string, readonly status?: number) {
    super(`h-agent: ${code}`);
  }
}

export function check(value: unknown): asserts value {
  if (!value) throw new HAgentError("invalid_response");
}

export function aborted(signal?: AbortSignal) {
  if (signal?.aborted) throw new HAgentError("aborted");
}

export function transport(error: unknown, signal?: AbortSignal): never {
  aborted(signal);
  if (error instanceof HAgentError) throw error;
  throw new HAgentError("transport");
}
