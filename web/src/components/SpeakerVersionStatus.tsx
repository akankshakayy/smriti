/** Where a new speaker version stands, on the Speakers tab whichever view is open
 *  (plan 10.71). The time left is an estimate from the speed of earlier versions. */
import { CircleCheck, LoaderCircle, RotateCcw, TriangleAlert } from "lucide-react";
import type { SpeakerVersionView } from "../api/speakerVersions";
import { minutesText } from "../lib/duration";
import { formatTime } from "../lib/format";

const READY_NOTICE_MS = 24 * 3600 * 1000;

export function versionStatusText(v: SpeakerVersionView, now: number): string {
  if (v.status === "queued") return `Waiting for the server to start separating speakers (asked ${formatTime(v.created_at)})`;
  if (v.status === "matching") return "Speakers separated. Matching the voices against enrolled people…";
  const started = v.started_at ? ` started ${formatTime(v.started_at)}` : "";
  if (!v.expected_at) return `Separating speakers…${started}`;
  const left = (new Date(v.expected_at).getTime() - now) / 1000;
  return `Separating speakers…${started}, ${left > 60 ? `about ${minutesText(left)} left` : "taking longer than expected"}`;
}

export function SpeakerVersionStatus({
  version, showing, onShow, onRetry, now = Date.now(),
}: {
  version: SpeakerVersionView; showing: boolean; onShow: () => void; onRetry?: () => void; now?: number;
}) {
  if (version.status === "ready") {
    if (showing || !version.finished_at || now - new Date(version.finished_at).getTime() > READY_NOTICE_MS) return null;
    return (
      <div className="alert alert-info" role="status">
        <CircleCheck size={18} aria-hidden />
        <span>
          <strong>New version ready</strong>, finished {formatTime(version.finished_at)}. The current speakers are unchanged.
        </span>
        <div className="spacer" />
        <button className="btn btn-sm" onClick={onShow}>Show it</button>
      </div>
    );
  }
  if (version.status === "failed")
    return (
      <div className="alert alert-warn" role="alert">
        <TriangleAlert size={18} aria-hidden />
        <span>The new speaker version did not finish. The current speakers are unchanged.</span>
        <div className="spacer" />
        {onRetry && (
          <button className="btn btn-sm" onClick={onRetry}>
            <RotateCcw size={16} aria-hidden /> Retry
          </button>
        )}
      </div>
    );
  return (
    <div className="alert alert-info" role="status">
      <LoaderCircle size={18} className="spin" aria-hidden />
      <span>{versionStatusText(version, now)}</span>
    </div>
  );
}
