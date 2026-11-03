import { AlertTriangle, Loader2, RotateCcw } from "lucide-react";
import { useState } from "react";

import type { ConversationStatus, StageName, StageStatus } from "../api/types";
import { formatDateTime } from "../lib/format";
import { STAGE_LABEL, troubledStages } from "../lib/status";
import { ErrorAlert } from "./ui";

/** Failed stages (with the error, attempts and a Retry button for editors) and
 *  stages waiting to retry after an error. Nothing when all is well. */
export function PipelineProblems({
  status,
  canRetry,
  onRetry,
}: {
  status: ConversationStatus | undefined;
  canRetry: boolean;
  onRetry: (stage: StageName) => Promise<void>;
}) {
  const stages = troubledStages(status);
  if (!stages.length) return null;
  return (
    <>
      {stages.map((s) => (
        <StageProblem key={s.stage} stage={s} canRetry={canRetry} onRetry={onRetry} />
      ))}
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
}: {
  stage: StageStatus;
  canRetry: boolean;
  onRetry: (stage: StageName) => Promise<void>;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<Error>();
  const label = STAGE_LABEL[stage.stage];
  const failed = stage.state === "failed";

  async function retry() {
    setBusy(true);
    setError(undefined);
    try {
      await onRetry(stage.stage);
    } catch (err) {
      setError(err as Error);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section
      className={`clay card rise stage-problem`}
      role={failed ? "alert" : "status"}
      aria-label={failed ? `${label} failed` : `${label} retrying`}
    >
      <h2 className="card-title">
        {failed ? <AlertTriangle size={20} /> : <Loader2 size={20} className="spin" />}
        {failed ? `${label} failed` : `${label} hit an error; retrying`}
        <span className="spacer" />
        <span className={`pill ${failed ? "pill-danger" : "pill-sun"}`}>{attemptsText(stage)}</span>
      </h2>
      {stage.error && <pre className="stage-error">{stage.error}</pre>}
      {failed ? (
        canRetry ? (
          <div className="row" style={{ gap: 12 }}>
            <button className="btn btn-primary" type="button" onClick={() => void retry()} disabled={busy}>
              {busy ? <Loader2 size={16} className="spin" /> : <RotateCcw size={16} />} Retry
            </button>
            <span className="faint" style={{ fontSize: 13, fontWeight: 700 }}>
              Runs {label.toLowerCase()} again; later steps follow when it succeeds.
            </span>
          </div>
        ) : (
          <p className="faint" style={{ margin: 0, fontSize: 13, fontWeight: 700 }}>
            The owner or an editor of this meeting can retry it.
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
