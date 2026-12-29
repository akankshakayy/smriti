/** What Score now and Learn voices are doing (plan 10.71): waiting, running (since when,
 *  on what), done, or failed with the reason and Retry. Only what the server reports. */
import { CircleCheck, LoaderCircle, RotateCcw, X } from "lucide-react";
import type { KeyRun } from "../api/answerKey";
import { minutesText } from "../lib/duration";
import { formatTime } from "../lib/format";

const TITLES: Record<KeyRun["kind"], string> = { score: "Score now", learn: "Learn voices", check: "Voiceprint check" };

const STEPS: Record<string, (done: number, total: number) => string> = {
  separation: (d, t) => `Scoring speaker separation, step ${d} of ${t}`,
  speaker_versions: (d, t) => `Scoring the new speaker versions, step ${d} of ${t}`,
  matching: (d, t) => `Scoring voice matching, step ${d} of ${t}`,
  audio: (d, t) => `Measuring the recording, step ${d} of ${t}`,
  held_out: (d, t) => `Listening to the held-out blocks, person ${d} of ${t}`,
  teaching: (d, t) => `Learning from the teaching blocks, person ${d} of ${t}`,
  blocks: (d, t) => `Checking the voiceprints before and after, block ${d} of ${t}`,
  meetings: (d, t) => `Checking the voiceprints on other meetings, meeting ${d} of ${t}`,
};

export const isActive = (r: KeyRun) => r.state === "waiting" || r.state === "running";

export function stepText(r: KeyRun): string {
  if (r.state === "waiting") return r.attempt > 1 || r.started_at ? "Waiting to try again" : "Waiting for the server to start it";
  const say = r.step ? STEPS[r.step] : undefined;
  return say ? say(r.done ?? 1, r.total ?? 1) : "Reading the labelled speech";
}

export function KeyRunRow({ run, onRetry, blocked }: { run: KeyRun; onRetry: (run: KeyRun) => void; blocked: boolean }) {
  const name = `${TITLES[run.kind]}${run.key_number ? ` · key v${run.key_number}` : ""}`;
  if (isActive(run))
    return (
      <li className="key-run">
        <div className="key-run-head">
          <span className="pill pill-sky">
            <LoaderCircle size={14} className="spin" aria-hidden /> {run.state === "waiting" ? "Waiting" : "Running"}
          </span>
          <strong>{name}</strong>
          <span className="muted">
            {run.state === "running" && run.started_at
              ? `started ${formatTime(run.started_at)} · ${minutesText(run.duration_seconds ?? 0)} so far`
              : `asked ${formatTime(run.queued_at)}`}
          </span>
        </div>
        <p>{stepText(run)}</p>
        <div className="progress" role="progressbar" aria-label={`${TITLES[run.kind]} progress`} aria-valuemin={0}
             aria-valuemax={run.total ?? undefined} aria-valuenow={run.total ? run.done ?? 0 : undefined} aria-valuetext={stepText(run)}>
          <div className="progress-fill" style={{ width: `${run.total ? Math.max(5, (((run.done ?? 1) - 0.5) / run.total) * 100) : 5}%` }} />
        </div>
      </li>
    );
  return (
    <li className="key-run">
      <div className="key-run-head">
        {run.state === "done" && (
          <span className="pill pill-mint">
            <CircleCheck size={14} aria-hidden /> Done
          </span>
        )}
        {run.state === "failed" && (
          <span className="pill pill-danger">
            Failed
          </span>
        )}
        {run.state === "cancelled" && (
          <span className="pill">
            <X size={14} aria-hidden /> Stopped
          </span>
        )}
        <strong>{name}</strong>
        <span className="muted">
          {run.finished_at ? `finished ${formatTime(run.finished_at)}` : ""}
          {run.duration_seconds !== null ? ` · took ${minutesText(run.duration_seconds)}` : ""}
        </span>
      </div>
      {run.state === "failed" && (
        <div className="row wrap">
          <span>{run.reason}</span>
          {run.kind !== "check" && (
            <button className="btn btn-sm" disabled={blocked} onClick={() => onRetry(run)}>
              <RotateCcw size={16} aria-hidden /> Retry
            </button>
          )}
        </div>
      )}
    </li>
  );
}

/** The small notice on the labelling page while something runs. */
export function RunningNotice({ run, onOpen }: { run: KeyRun; onOpen: () => void }) {
  return (
    <div className="alert alert-info" role="status">
      <LoaderCircle size={18} className="spin" aria-hidden />
      <span>
        <strong>{TITLES[run.kind]}</strong> is {run.state === "waiting" ? "waiting to start" : "still running"}
        {run.started_at ? `, started ${formatTime(run.started_at)}` : ""}. {stepText(run)}.
      </span>
      <div className="spacer" />
      <button className="btn btn-sm" onClick={onOpen}>
        See Scores
      </button>
    </div>
  );
}
