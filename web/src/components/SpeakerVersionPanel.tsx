/** A new speaker version next to the current one (plan 10.58): another diarizer's
 *  voices with open-set voice matching. Read-only: nothing here changes the meeting's
 *  current speakers or any confirmed name. */
import { useEffect, useRef, useState } from "react";
import { CircleCheck, CircleHelp, Pause, Play, TriangleAlert } from "lucide-react";
import { request } from "../api/client";
import { clipUrl } from "../api/answerKey";
import { toastError } from "../lib/toast";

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
  summary: Record<string, unknown> & { matching?: Record<string, number>; voices_found?: number };
  voices: VersionVoice[];
}

export const getSpeakerVersions = (id: string) => request<SpeakerVersionView[]>(`/conversations/${id}/speaker-versions`);

const STATUS_TEXT: Record<SpeakerVersionView["status"], string> = {
  queued: "Waiting for the R730 to start",
  separating: "Separating speakers on the R730",
  matching: "Matching voices against enrolled people",
  ready: "Ready",
  failed: "Failed",
};

const REASONS: Record<string, string> = {
  not_enough_speech: "not enough clear speech on its own",
  too_faint: "too faint",
  not_enrolled: "no enrolled voice close enough",
  ambiguous: "two enrolled voices are close",
  mixed_voices: "sounds like more than one person",
  another_voice: "its closest person fits another voice better",
};

export function talkTime(seconds: number): string {
  const m = Math.floor(seconds / 60);
  const s = Math.round(seconds % 60);
  return m ? `${m} min ${s} s` : `${s} s`;
}

function modelName(model: string): string {
  return model.includes("community-1") ? "pyannote community-1" : model.split("/").pop() ?? model;
}

export function Sureness({ voice }: { voice: VersionVoice }) {
  if (voice.sureness === "sure")
    return (
      <span className="pill pill-mint">
        <CircleCheck size={14} aria-hidden /> Sure
      </span>
    );
  if (voice.sureness === "likely")
    return (
      <span className="pill pill-sky">
        <CircleCheck size={14} aria-hidden /> Likely
      </span>
    );
  if (voice.sureness === "could_be_a_or_b")
    return (
      <span className="pill pill-sun">
        <TriangleAlert size={14} aria-hidden /> Could be A or B
      </span>
    );
  return (
    <span className="pill">
      <CircleHelp size={14} aria-hidden /> Unknown
    </span>
  );
}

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

export function SpeakerVersionPanel({ conversationId, version, canPlay }: { conversationId: string; version: SpeakerVersionView; canPlay: boolean }) {
  const audio = useRef<HTMLAudioElement | null>(null);
  const url = useRef<string | null>(null);
  const [playing, setPlaying] = useState<string | null>(null);
  useEffect(
    () => () => {
      audio.current?.pause();
      if (url.current) URL.revokeObjectURL(url.current);
    },
    [],
  );
  const play = async (key: string, c: VersionVoice["clips"][number]) => {
    audio.current?.pause();
    if (playing === key) {
      setPlaying(null);
      return;
    }
    try {
      const next = await clipUrl(conversationId, c.source, c.start_ms, c.end_ms);
      if (url.current) URL.revokeObjectURL(url.current);
      url.current = next;
      if (!audio.current) audio.current = new Audio();
      audio.current.src = next;
      audio.current.onended = () => setPlaying(null);
      setPlaying(key);
      await audio.current.play();
    } catch (err) {
      setPlaying(null);
      toastError(err, "Couldn't play that clip");
    }
  };
  const m = version.summary.matching;
  const busy = version.status !== "ready" && version.status !== "failed";
  return (
    <div className="stack sv-panel">
      <p className="muted">
        {modelName(version.model)} · matched with {matchingName(version)} · a new version beside the current one: your confirmed names and the current speakers are unchanged.
        {version.target_speakers ? ` Your speaker count (${version.target_speakers}) was used as a target only.` : ""}
      </p>
      {busy && (
        <p className="alert alert-info" role="status">
          {STATUS_TEXT[version.status]}… this page updates by itself.
        </p>
      )}
      {version.status === "failed" && (
        <p className="alert" role="alert">
          <TriangleAlert size={18} aria-hidden /> It did not finish ({version.error ?? "error"}).
        </p>
      )}
      {m && (
        <p>
          <strong>{m.speakers}</strong> speakers found · <strong>{m.named}</strong> named ({m.sure} sure, {m.likely} likely) · <strong>{m.could_be_a_or_b}</strong> could be A or B ·{" "}
          <strong>{m.unknown}</strong> unknown
          {typeof version.summary.total_seconds === "number" ? ` · took ${talkTime(version.summary.total_seconds as number)}` : ""}
        </p>
      )}
      <ul className="sv-list">
        {version.voices.map((v) => (
          <li key={v.label} className="sv-voice">
            <div className="sv-voice-head">
              <strong>{v.label}</strong>
              <Sureness voice={v} />
              <span className="sv-name">
                {v.name ??
                  (v.sureness === "could_be_a_or_b" && v.best_name ? `${v.best_name} or ${v.second_name ?? "someone else"}` : "Unknown")}
              </span>
              <span className="muted">talks {talkTime(v.seconds)}</span>
            </div>
            {v.sureness === "unknown" && v.reason && <p className="muted">Why: {REASONS[v.reason] ?? v.reason}</p>}
            {canPlay && v.clips.length > 0 && (
              <div className="row wrap">
                {v.clips.map((c, i) => {
                  const key = `${v.label}:${i}`;
                  return (
                    <button key={key} className="btn btn-sm" onClick={() => void play(key, c)} aria-label={`${playing === key ? "Stop" : "Play"} clip ${i + 1} of ${v.label}`}>
                      {playing === key ? <Pause size={16} aria-hidden /> : <Play size={16} aria-hidden />} Clip {i + 1}
                    </button>
                  );
                })}
              </div>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}
