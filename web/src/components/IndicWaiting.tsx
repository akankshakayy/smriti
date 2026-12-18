import { Clock3, Loader2 } from "lucide-react";
import { useState } from "react";

import * as api from "../api/endpoints";
import type { TranscriptionModel } from "../api/endpoints";
import type { StageStatus } from "../api/types";
import { formatDateTime } from "../lib/format";
import { toast } from "../lib/toast";
import { useConfirm } from "./ConfirmDialog";
import { ErrorAlert } from "./ui";

/** 10.61: a meeting waiting for the Indic worker says so; nothing falls back on its
 *  own. Waiting is the default; an editor may choose another model now (only models
 *  that can run now are selectable, the others show why not). */
export function IndicWaiting({
  stage,
  conversationId,
  canChoose,
  onChosen,
}: {
  stage: StageStatus;
  conversationId: string;
  canChoose: boolean;
  onChosen: () => void;
}) {
  const [mode, setMode] = useState<"wait" | "other">("wait");
  const [models, setModels] = useState<TranscriptionModel[]>();
  const [provider, setProvider] = useState("");
  const [error, setError] = useState<Error>();
  const [loading, setLoading] = useState(false);
  const [dialog, ask] = useConfirm();
  const since = stage.waiting_since ? formatDateTime(stage.waiting_since) : undefined;

  async function chooseOther() {
    setMode("other");
    if (models) return;
    setLoading(true);
    setError(undefined);
    try {
      const list = await api.transcriptionModels(conversationId);
      setModels(list);
      setProvider(list.find((m) => m.available && m.provider !== "indic_worker")?.provider ?? "");
    } catch (err) {
      setError(err as Error);
    } finally {
      setLoading(false);
    }
  }

  const picked = models?.find((m) => m.provider === provider);

  return (
    <section className="clay card rise stage-problem" role="status" aria-label="Transcription waiting for Indic-Transcribe">
      <h2 className="card-title">
        <Clock3 size={20} /> Transcription: waiting for Indic-Transcribe
      </h2>
      <p style={{ margin: 0 }}>
        The Indic worker is down{since ? ` since ${since}` : ""}. This meeting is transcribed with Indic-Transcribe as
        soon as it is back; nothing is lost and nothing switches model on its own.
      </p>
      {canChoose ? (
        <fieldset className="stack" style={{ gap: 8, border: 0, padding: 0, margin: 0 }}>
          <legend className="sr-only">What to do</legend>
          <label className="row choice-row">
            <input type="radio" name={`indic-${conversationId}`} checked={mode === "wait"} onChange={() => setMode("wait")} />
            Wait for Indic-Transcribe (recommended)
          </label>
          <label className="row choice-row">
            <input type="radio" name={`indic-${conversationId}`} checked={mode === "other"} onChange={() => void chooseOther()} />
            Use another model now
          </label>
          {mode === "other" && (
            <div className="stack" style={{ gap: 8, paddingLeft: 28 }}>
              {loading && <Loader2 size={16} className="spin" aria-label="Loading models" />}
              {models && (
                <label className="stack" style={{ gap: 4, fontSize: 13, fontWeight: 700 }}>
                  Model
                  <select value={provider} onChange={(e) => setProvider(e.target.value)} aria-label="Model">
                    <option value="" disabled>
                      Choose a model
                    </option>
                    {models.map((m) => (
                      <option key={m.provider} value={m.provider} disabled={!m.available}>
                        {m.label}
                        {m.cloud ? " (cloud, dev only)" : ""}
                        {m.available ? "" : ` – unavailable: ${m.reason ?? "not available now"}`}
                      </option>
                    ))}
                  </select>
                </label>
              )}
              <div className="row" style={{ gap: 12, flexWrap: "wrap" }}>
                <button
                  className="btn btn-primary"
                  type="button"
                  disabled={!picked?.available}
                  onClick={() =>
                    picked &&
                    ask({
                      title: `Transcribe now with ${picked.label}?`,
                      message:
                        "It stops waiting for Indic-Transcribe. Speakers, summary and action points are then made from this transcript. You can still run Indic-Transcribe on it later as a new version.",
                      confirmLabel: `Use ${picked.label}`,
                      danger: false,
                      onConfirm: async () => {
                        try {
                          await api.useTranscriptionModel(conversationId, picked.provider);
                          toast(`Transcribing with ${picked.label}.`);
                          onChosen();
                        } catch (err) {
                          setError(err as Error);
                        }
                      },
                    })
                  }
                >
                  Transcribe now
                </button>
              </div>
            </div>
          )}
        </fieldset>
      ) : (
        <p className="faint" style={{ margin: 0, fontSize: 13, fontWeight: 700 }}>
          The owner or an editor of this meeting can choose another model now.
        </p>
      )}
      <ErrorAlert error={error} />
      {dialog}
    </section>
  );
}
