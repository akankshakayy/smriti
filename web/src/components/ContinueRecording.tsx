import { Loader2, PlusCircle, X } from "lucide-react";
import { lazy, Suspense, useState } from "react";

import * as api from "../api/endpoints";
import type { Conversation, Track } from "../api/types";
import { UploadPanel } from "./UploadPanel";
import { ErrorAlert, Loading } from "./ui";
import { toastError } from "../lib/toast";

const MeetingRecorder = lazy(() => import("./MeetingRecorder").then((m) => ({ default: m.MeetingRecorder })));

interface Props {
  conversation: Conversation;
  tracks: Track[];
  isOwner: boolean;
  canEdit: boolean;
  onChange: () => Promise<void>;
}

/** Continue an interrupted recording, or add audio to a finished meeting (plan 10.22).
 *  The new audio becomes the next part of the same meeting, after what was recorded;
 *  only it is transcribed, then speakers, summary and action points are updated. */
export function ContinueRecording({ conversation, tracks, isOwner, canEdit, onChange }: Props) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const parts = conversation.recording_parts ?? 1;
  const open = !conversation.recording_completed_at;
  const part = parts - 1;

  async function run(action: () => Promise<unknown>) {
    setBusy(true);
    setError(undefined);
    try {
      await action();
      await onChange();
    } catch (err) {
      setError((err as Error).message);
      toastError(err);
    } finally {
      setBusy(false);
    }
  }

  if (!open) {
    if (!isOwner) return null;
    return (
      <section className="clay card rise" aria-label="Continue recording">
        <div className="row" style={{ flexWrap: "wrap", gap: 12 }}>
          <div style={{ minWidth: 0, flex: "1 1 260px" }}>
            <div style={{ fontWeight: 850 }}>Recording stopped too early?</div>
            <div className="faint" style={{ fontSize: 13, fontWeight: 700 }}>
              Continue recording or add audio: it is added after what was recorded, only the new audio is
              transcribed, and the transcript, speakers, summary and action points are updated.
              {parts > 1 && ` This meeting has ${parts} parts.`}
            </div>
          </div>
          <button className="btn btn-sm" type="button" disabled={busy} onClick={() => void run(() => api.continueRecording(conversation.id))}>
            {busy ? <Loader2 size={14} className="spin" /> : <PlusCircle size={14} />} Continue recording or add audio
          </button>
        </div>
        <ErrorAlert error={error} />
      </section>
    );
  }

  // The recording is open on a later part: record or upload it, or close without adding.
  if (part < 1 || !canEdit) return null;
  const partTracks = tracks.filter((t) => (t.part ?? 0) === part);
  return (
    <div className="stack" style={{ gap: 16 }} aria-label="Adding audio">
      <div className="alert alert-info" role="status">
        <PlusCircle size={18} /> Adding part {part + 1} to this meeting. Record or upload the rest of it below.
        {partTracks.length === 0 && (
          <button
            className="btn btn-sm btn-ghost"
            type="button"
            disabled={busy}
            onClick={() => void run(() => api.completeRecording(conversation.id))}
          >
            <X size={14} /> Cancel, nothing to add
          </button>
        )}
      </div>
      <ErrorAlert error={error} />
      {partTracks.length === 0 && (
        <Suspense fallback={<Loading label="Loading the recorder" />}>
          <MeetingRecorder conversation={conversation} onDone={onChange} />
        </Suspense>
      )}
      <UploadPanel conversation={conversation} tracks={partTracks} onChange={onChange} adding />
    </div>
  );
}
