import { AlertCircle, Check, CircleDashed, Clock3, Loader2, Square } from "lucide-react";
import { type ReactNode, useEffect, useState } from "react";

import type { ConversationStatus, StageName, StageStatus } from "../api/types";
import { formatDateTime } from "../lib/format";

/** The processing timeline while a meeting is being processed (14.19): each step in
 *  order with what it is doing and how long it took, plus overall progress. Only facts
 *  from the status API (each stage's newest job); no estimates. */
export const TIMELINE: { stage: StageName; label: string }[] = [
  { stage: "transcribe", label: "Transcribing the audio" },
  { stage: "diarize", label: "Telling speakers apart" },
  { stage: "screen", label: "Hiding personal numbers" },
  { stage: "summarize", label: "Writing the summary" },
  { stage: "extract_actions", label: "Finding action points" },
];

type Shown = "done" | "running" | "waiting" | "failed" | "stopped" | "upcoming";

export function shownState(s: StageStatus | undefined): Shown {
  if (!s || s.state === "not_started") return "upcoming";
  if (s.state === "succeeded") return "done";
  if (s.state === "failed") return "failed";
  if (s.state === "cancelled") return "stopped";
  if (s.state === "running") return "running";
  return "waiting"; // pending: queued, retrying later, or waiting for the AI usage limit
}

/** "45 s", "2 min 10 s", "1 h 5 min". */
export function duration(ms: number): string {
  const s = Math.max(0, Math.round(ms / 1000));
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60);
  if (m < 60) return s % 60 ? `${m} min ${s % 60} s` : `${m} min`;
  return `${Math.floor(m / 60)} h ${m % 60} min`;
}

export function detail(s: StageStatus | undefined, shown: Shown, now: number): string {
  if (!s) return "Not started yet";
  const started = s.started_at ? Date.parse(s.started_at) : null;
  const finished = s.finished_at ? Date.parse(s.finished_at) : null;
  switch (shown) {
    case "done":
      return started && finished ? `Took ${duration(finished - started)}` : "Done";
    case "running":
      return started ? `Running for ${duration(now - started)}` : "Running";
    case "waiting":
      if (s.waiting_for === "ai_usage_limit" && s.waiting_until)
        return `Waiting for the AI usage limit to reset (until ${formatDateTime(s.waiting_until)})`;
      if (s.next_attempt_at) return `Trying again at ${formatDateTime(s.next_attempt_at)} (attempt ${s.attempts + 1})`;
      return "Queued";
    case "failed":
      return "Failed: see Details to try again";
    case "stopped":
      return "Stopped";
    default:
      return "Not started yet";
  }
}

const ICON: Record<Shown, ReactNode> = {
  done: <Check size={16} strokeWidth={3} />,
  running: <Loader2 size={16} className="spin" />,
  waiting: <Clock3 size={16} />,
  failed: <AlertCircle size={16} />,
  stopped: <Square size={14} />,
  upcoming: <CircleDashed size={16} />,
};

export function ProcessingTimeline({ status }: { status: ConversationStatus }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const byStage = new Map(status.stages.map((s) => [s.stage, s]));
  const rows = TIMELINE.map((t) => {
    const s = byStage.get(t.stage);
    const shown = shownState(s);
    return { ...t, shown, text: detail(s, shown, now) };
  });
  const done = rows.filter((r) => r.shown === "done").length;
  return (
    <section className="clay card timeline" aria-label="Processing">
      <div className="timeline-head">
        <h2 className="card-title">Processing this meeting</h2>
        <span className="faint">{done} of {rows.length} steps done</span>
      </div>
      <div className="timeline-bar" role="progressbar" aria-label="Processing progress" aria-valuemin={0}
           aria-valuemax={rows.length} aria-valuenow={done} aria-valuetext={`${done} of ${rows.length} steps done`}>
        <div style={{ width: `${(done / rows.length) * 100}%` }} />
      </div>
      <ol className="timeline-list">
        {rows.map((r) => (
          <li key={r.stage} className={`timeline-step is-${r.shown}`}>
            <span className="timeline-dot" aria-hidden="true">{ICON[r.shown]}</span>
            <span className="timeline-text">
              <strong>{r.label}</strong>
              <span className={r.shown === "failed" ? "danger-text" : "faint"}>{r.text}</span>
            </span>
          </li>
        ))}
      </ol>
    </section>
  );
}  // prettier-ignore
