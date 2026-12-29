/** Labelling mode (plans 10.54-10.57): the meeting's answer key. */
import { rawRequest, request } from "./client";
import type { KeyLine, KeyState, Range } from "../lib/labelling";
import { toPayload } from "../lib/labelling";

export interface KeyPerson {
  user_id: string;
  name: string;
  enrolled: boolean;
  in_meeting: boolean;
}

export interface AnswerKeyView {
  conversation_id: string;
  number: number | null;
  source: string | null;
  created_by: string | null;
  created_at: string | null;
  draft: boolean;
  lines: KeyLine[];
  labelled: Range[];
  people: KeyPerson[];
  sources: ("mic" | "system")[];
  duration_ms: number;
}

export interface KeyVersion {
  number: number;
  source: string;
  created_by: string | null;
  created_at: string;
  lines: number;
  labelled_seconds: number;
}

export interface KeyScore {
  key_number: number;
  kind: "separation" | "matching" | "learning" | "speaker_version" | "voiceprints" | "audio";
  result: Record<string, unknown>;
  created_at: string;
}

/** One Score now / Learn voices run (10.71). */
export interface KeyRun {
  id: string;
  kind: "score" | "learn" | "check";
  state: "waiting" | "running" | "done" | "failed" | "cancelled";
  key_number: number | null;
  automatic: boolean;
  queued_at: string;
  started_at: string | null;
  finished_at: string | null;
  duration_seconds: number | null;
  step: string | null;
  done: number | null;
  total: number | null;
  attempt: number;
  reason: string | null;
}

const base = (id: string) => `/conversations/${id}/answer-key`;

export const getAnswerKey = (id: string) => request<AnswerKeyView>(base(id));

export const saveAnswerKey = (id: string, state: KeyState, baseNumber: number | null) =>
  request<{ number: number; created_at: string | null }>(base(id), { method: "PUT", json: toPayload(state, baseNumber) });

export function importAnswerKey(id: string, file: File, source: "mic" | "system") {
  const form = new FormData();
  form.append("file", file, file.name);
  form.append("source", source);
  return request<{ number: number }>(`${base(id)}/import`, { method: "POST", body: form });
}

export const getKeyVersions = (id: string) => request<KeyVersion[]>(`${base(id)}/versions`);
export const getKeyScores = (id: string) => request<KeyScore[]>(`${base(id)}/scores`);
export const getKeyRuns = (id: string) => request<KeyRun[]>(`${base(id)}/runs`);
export const scoreAnswerKey = (id: string) => request<{ queued: string[] }>(`${base(id)}/score`, { method: "POST" });
export const learnFromAnswerKey = (id: string) => request<{ queued: string[] }>(`${base(id)}/learn`, { method: "POST" });

export const getPeaks = (id: string, source: string, start: number, end: number, bins = 300) =>
  request<{ start_ms: number; end_ms: number; peaks: number[] }>(`${base(id)}/peaks`, {
    query: { source, start_ms: start, end_ms: end, bins },
  });

/** A stretch of audio as an object URL (the endpoint needs auth). */
export async function clipUrl(id: string, source: string, start: number, end: number): Promise<string> {
  const response = await rawRequest(`${base(id)}/audio`, { query: { source, start_ms: start, end_ms: end } });
  return URL.createObjectURL(await response.blob());
}
