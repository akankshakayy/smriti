import { RefreshCw } from "lucide-react";

import { formatDateTime, timeAgo } from "../lib/format";

/** "Processed 5 min ago": when the meeting's processing last finished a stage
 *  (plan 14.5). Nothing while no stage has finished. */
export function Freshness({ at, now }: { at: string | null | undefined; now?: Date }) {
  if (!at) return null;
  return (
    <span className="pill pill-mint freshness" title={`Last processing step finished ${formatDateTime(at)}`}>
      <RefreshCw size={12} /> Processed {timeAgo(at, now)}
    </span>
  );
}
