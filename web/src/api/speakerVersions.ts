/** Speaker versions (plan 10.58): what the meeting page needs before the panel itself,
 *  which loads only on the Speakers tab. */
import { request } from "./client";

export interface VersionVoice {
  label: string;
  seconds: number;
  clean_seconds: number;
  sureness: "sure" | "likely" | "could_be_a_or_b" | "unknown";
  reason: string | null;
  name: string | null;
  best_name: string | null;
  second_name: string | null;
  best_score: number | null;
  second_score: number | null;
  threshold: number | null;
  clips: { source: string; start_ms: number; end_ms: number }[];
}

export interface SpeakerVersionView {
  id: string;
  model: string;
  status: "queued" | "separating" | "matching" | "ready" | "failed";
  target_speakers: number | null;
  created_at: string;
  finished_at: string | null;
  error: string | null;
  started_at?: string | null;
  expected_at?: string | null;
  summary: Record<string, unknown> & { matching?: Record<string, number>; voices_found?: number };
  voices: VersionVoice[];
}

export const getSpeakerVersions = (id: string) => request<SpeakerVersionView[]>(`/conversations/${id}/speaker-versions`);

export const requestSpeakerVersion = (id: string) => request<SpeakerVersionView>(`/conversations/${id}/speaker-versions`, { method: "POST" });

const PRINTS: Record<string, string> = {
  current: "learned voiceprints",
  enrollment: "enrollment voiceprints",
  "enrollment+room_other": "enrollment + in-room speech from other meetings",
  room_other: "in-room speech from other meetings",
};
const SCORING: Record<string, string> = {
  raw: "plain scores",
  centred: "centred scores",
  asnorm: "normalized scores (AS-norm)",
};

/** How a version's voices were matched (10.59), in words. */
export function matchingName(version: SpeakerVersionView): string {
  const method = version.summary.method as { name?: string } | undefined;
  if (!method?.name) return "production matching";
  if (method.name === "joint") return "joint naming: one person per voice, enrolled voices split and merge speakers";
  const [model, prints, scoring, pre] = method.name.split("|");
  const short = model.replace(/^wespeaker_en_voxceleb_|^3dspeaker_speech_/, "").replace(/_LM$/, "");
  return [short, PRINTS[prints] ?? prints, SCORING[scoring] ?? scoring, pre === "wpe" ? "dereverberated" : null].filter(Boolean).join(" · ");
}
