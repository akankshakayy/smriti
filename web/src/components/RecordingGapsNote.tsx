import { Loader2, TriangleAlert } from "lucide-react";
import { useState } from "react";

import * as api from "../api/endpoints";
import type { Conversation } from "../api/types";
import { formatTime } from "../lib/format";
import { missedText, type Gap } from "../lib/recordingGap";
import { ErrorAlert } from "./ui";

const DAY_MS = 24 * 3600 * 1000;

export function gapReason(gap: Pick<Gap, "reason">): string {
  if (gap.reason === "slept") return "The device or browser went to sleep.";
  if (gap.reason === "no_sound") return "The microphone gave no sound; a call or another app may have used it.";
  return "The recording stopped by itself.";
}

const at = (ms: number) => formatTime(new Date(ms).toISOString());

export function gapTimes(gap: Gap): string {
  return gap.end ? `${at(gap.start)}–${at(gap.end)}` : `from ${at(gap.start)}`;
}

/** 12.10: the meeting page says when nothing was recorded, so nobody takes the
 *  transcript for the whole meeting. */
export function RecordingGapsNote({
  conversation,
  isOwner,
  onChange,
}: {
  conversation: Conversation;
  isOwner: boolean;
  onChange: () => Promise<void>;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const gaps: Gap[] = (conversation.recording_gaps ?? []).map((g) => ({
    start: Date.parse(g.started_at),
    end: g.ended_at ? Date.parse(g.ended_at) : undefined,
    reason: g.reason,
  }));
  if (gaps.length === 0) return null;
  const total = gaps.reduce((sum, g) => sum + (g.end ? g.end - g.start : 0), 0);
  const never = gaps.find((g) => !g.end);
  const recent = Date.now() - gaps[gaps.length - 1].start < DAY_MS;

  async function goOn() {
    setBusy(true);
    setError(undefined);
    try {
      await api.continueRecording(conversation.id);
      await onChange();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="clay card fallback-banner" role="status" style={{ marginBottom: 16 }}>
      <p className="fallback-title">
        <TriangleAlert size={17} />{" "}
        {total > 0 ? `Not recorded: about ${missedText(total)} of this meeting` : "The recording stopped early"}
      </p>
      <p className="muted fallback-note">
        {gaps.map((g) => `${gapTimes(g)}: ${gapReason(g)}`).join(" ")}{" "}
        {never && "It was not continued. "}
        What was said then is missing from the transcript and the summary.
      </p>
      <ErrorAlert error={error} />
      {isOwner && recent && conversation.recording_completed_at && (
        <button className="btn btn-sm" type="button" disabled={busy} onClick={() => void goOn()}>
          {busy && <Loader2 size={14} className="spin" />} Continue recording
        </button>
      )}
    </div>
  );
}
