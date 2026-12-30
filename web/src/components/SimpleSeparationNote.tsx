import { TriangleAlert } from "lucide-react";

import type { Conversation } from "../api/types";
import { formatTimestamp } from "../lib/format";

/** 10.78: a stretch where normal speaker separation failed twice is separated in a
 *  simpler way so the meeting still finishes; the page says where, to be checked. */
export function SimpleSeparationNote({ conversation }: { conversation: Conversation }) {
  const windows = conversation.simple_separation ?? [];
  if (windows.length === 0) return null;
  return (
    <div className="clay card fallback-banner" role="status">
      <p className="fallback-title">
        <TriangleAlert size={17} /> Please check who is speaking here
      </p>
      <p className="muted fallback-note">
        Speaker separation failed on {windows.length === 1 ? "one short stretch" : `${windows.length} short stretches`}, so
        a simpler method was used there. Speaker names may be wrong at:{" "}
        {windows.map((w) => `${formatTimestamp(w.start_ms)}–${formatTimestamp(w.end_ms)}`).join(", ")}. The words are not
        affected.
      </p>
    </div>
  );
}
