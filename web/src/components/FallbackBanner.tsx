import { RefreshCw, TriangleAlert } from "lucide-react";
import { useState } from "react";

import * as api from "../api/endpoints";
import type { Conversation } from "../api/types";
import { ErrorAlert } from "./ui";

/** Why the first speech provider did not transcribe this meeting (plan 4.11). */
export const FALLBACK_REASONS: Record<string, string> = {
  credits_exhausted: "Sarvam had no credits left",
  rate_limited: "Sarvam kept rate-limiting requests",
  outage: "Sarvam was unavailable",
  not_configured: "Sarvam is not set up",
  not_allowed_for_cloud: "this meeting is not approved for cloud transcription",
};

const PROVIDER_NAMES: Record<string, string> = { faster_whisper: "Whisper", sarvam: "Sarvam", indic_worker: "Indic worker" };

/** Shown when the current transcript came from a fallback provider. The owner (or an
 *  admin) can re-transcribe with Sarvam: a new version, later steps rerun on it. */
export function FallbackBanner({
  conversation,
  canRetranscribe,
  onQueued,
}: {
  conversation: Conversation;
  canRetranscribe: boolean;
  onQueued: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const [queued, setQueued] = useState(false);
  const reason = conversation.transcription_fallback;
  if (!reason) return null;
  const provider = PROVIDER_NAMES[conversation.transcribed_with ?? ""] ?? conversation.transcribed_with ?? "another engine";

  async function retranscribe() {
    setBusy(true);
    setError(undefined);
    try {
      await api.retranscribeWithSarvam(conversation.id);
      setQueued(true);
      onQueued();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="clay card fallback-banner" role="status">
      <p className="fallback-title">
        <TriangleAlert size={17} /> Transcribed with fallback ({provider})
      </p>
      <p className="muted fallback-note">
        Because {FALLBACK_REASONS[reason] ?? reason.replace(/_/g, " ")}. Speaker turns and accuracy may differ from
        Sarvam.
      </p>
      <ErrorAlert error={error} />
      {queued ? (
        <p className="muted fallback-note">Re-transcription with Sarvam is queued; the later steps follow it.</p>
      ) : (
        canRetranscribe &&
        reason !== "not_allowed_for_cloud" && (
          <button type="button" className="btn btn-sm" disabled={busy} onClick={retranscribe}>
            <RefreshCw size={14} /> {busy ? "Queuing…" : "Re-transcribe with Sarvam"}
          </button>
        )
      )}
    </div>
  );
}
