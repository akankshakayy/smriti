import { AlertTriangle, CircleStop, Clock3, Loader2, RotateCcw } from "lucide-react";
import { useState } from "react";

import type { ConversationStatus, StageName, StageStatus } from "../api/types";
import { formatDateTime } from "../lib/format";
import { PROVIDER_LABEL, STAGE_LABEL, troubledStages } from "../lib/status";
import { IndicWaiting } from "./IndicWaiting";
import { failureReason } from "../lib/failures";
import { ErrorAlert } from "./ui";

type Retry = (stage: StageName, providers?: string[]) => Promise<void>;

/** Failed or stopped stages (with the error, attempts and a Retry / Start again
 *  button for editors; transcription can start again with a chosen recognizer) and
 *  stages waiting to retry after an error. Nothing when all is well. */
export function PipelineProblems({
  status,
  canRetry,
  onRetry,
  onChanged,
}: {
  status: ConversationStatus | undefined;
  canRetry: boolean;
  onRetry: Retry;
  /** After another model was chosen for a meeting waiting for the Indic worker. */
  onChanged?: () => void;
}) {
  const stages = troubledStages(status);
  if (!stages.length || !status) return null;
  return (
    <>
      {stages.map((s) =>
        s.stage === "transcribe" && s.state === "pending" && s.waiting_for === "indic_worker" ? (
          <IndicWaiting
            key={s.stage}
            stage={s}
            conversationId={status.conversation_id}
            canChoose={canRetry}
            onChosen={() => onChanged?.()}
          />
        ) : (
          <StageProblem key={s.stage} stage={s} canRetry={canRetry} onRetry={onRetry} providers={status.providers ?? []} />
        ),
      )}
    </>
  );
}

function attemptsText(s: StageStatus): string {
  const of = s.max_attempts ? ` of ${s.max_attempts}` : "";
  return `${s.attempts}${of} attempt${s.attempts === 1 ? "" : "s"}`;
}

function StageProblem({
  stage,
  canRetry,
  onRetry,
  providers,
}: {
  stage: StageStatus;
  canRetry: boolean;
  onRetry: Retry;
  providers: string[];
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<Error>();
  const [provider, setProvider] = useState("");
  const label = STAGE_LABEL[stage.stage];
  const cancelled = stage.state === "cancelled";
  const failed = stage.state === "failed" || cancelled;
  const choose = stage.stage === "transcribe" && providers.length > 0;
  const waiting = stage.state === "pending" && stage.waiting_for === "ai_usage_limit";

  async function retry() {
    setBusy(true);
    setError(undefined);
    try {
      await onRetry(stage.stage, choose && provider ? [provider] : undefined);
    } catch (err) {
      setError(err as Error);
    } finally {
      setBusy(false);
    }
  }

  if (waiting) {
    const until = stage.waiting_until
      ? new Date(stage.waiting_until).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false })
      : undefined;
    return (
      <section className="clay card rise stage-problem" role="status" aria-label={`${label} waiting`}>
        <h2 className="card-title">
          <Clock3 size={20} /> {label}: waiting for AI usage limit to reset{until ? ` (until ${until})` : ""}
        </h2>
        <p className="faint" style={{ margin: 0, fontSize: 13, fontWeight: 700 }}>
          It runs again by itself then; nothing failed and nothing needs to be done.
        </p>
      </section>
    );
  }
  return (
    <section
      className={`clay card rise stage-problem`}
      role={cancelled ? "status" : failed ? "alert" : "status"}
      aria-label={cancelled ? `${label} stopped` : failed ? `${label} failed` : `${label} retrying`}
    >
      <h2 className="card-title">
        {cancelled ? <CircleStop size={20} /> : failed ? <AlertTriangle size={20} /> : <Loader2 size={20} className="spin" />}
        {cancelled ? `${label} stopped` : failed ? `${label} failed` : `${label} hit an error; retrying`}
        <span className="spacer" />
        {!cancelled && <span className={`pill ${failed ? "pill-danger" : "pill-sun"}`}>{attemptsText(stage)}</span>}
      </h2>
      {cancelled && (
        <p className="faint" style={{ margin: 0, fontSize: 13, fontWeight: 700 }}>
          Processing was stopped{stage.finished_at ? ` at ${formatDateTime(stage.finished_at)}` : ""}. Everything done
          before it is kept.
        </p>
      )}
      {!cancelled && failed && (
        <p style={{ margin: 0 }}>
          {failureReason(stage.reason)} The recording is safe.
          {stage.finished_at ? ` It failed at ${formatDateTime(stage.finished_at)}.` : ""}
        </p>
      )}
      {!cancelled && stage.error && <pre className="stage-error">{stage.error}</pre>}
      {failed ? (
        canRetry ? (
          <div className="row" style={{ gap: 12, flexWrap: "wrap" }}>
            {choose && (
              <label className="row" style={{ gap: 6, fontSize: 13, fontWeight: 700 }}>
                With
                <select value={provider} onChange={(e) => setProvider(e.target.value)} aria-label="Speech recognizer">
                  <option value="">the default</option>
                  {providers.map((p) => (
                    <option key={p} value={p}>
                      {PROVIDER_LABEL[p] ?? p}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <button className="btn btn-primary" type="button" onClick={() => void retry()} disabled={busy}>
              {busy ? <Loader2 size={16} className="spin" /> : <RotateCcw size={16} />} {cancelled ? "Start again" : "Retry"}
            </button>
            <span className="faint" style={{ fontSize: 13, fontWeight: 700 }}>
              Runs {label.toLowerCase()} again; later steps follow when it succeeds.
            </span>
          </div>
        ) : (
          <p className="faint" style={{ margin: 0, fontSize: 13, fontWeight: 700 }}>
            The owner or an editor of this meeting can {cancelled ? "start it again" : "retry it"}.
          </p>
        )
      ) : (
        <p className="faint" style={{ margin: 0, fontSize: 13, fontWeight: 700 }}>
          {stage.next_attempt_at ? `Next attempt around ${formatDateTime(stage.next_attempt_at)}.` : "Trying again."}
        </p>
      )}
      <ErrorAlert error={error} />
    </section>
  );
}
