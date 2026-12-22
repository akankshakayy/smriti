import { RefreshCw } from "lucide-react";
import { useState } from "react";

import * as api from "../api/endpoints";
import { toast, toastError } from "../lib/toast";

/** Summarize again (10.67): a new summary with the current prompt (no "Speaker N",
 *  owners only when certain). The old one is kept; items a person edited stay as
 *  they are. Editors only. */
export function SummarizeAgainButton({ conversationId, outdated, onQueued }: {
  conversationId: string;
  outdated: boolean;
  onQueued: () => void;
}) {
  const [busy, setBusy] = useState(false);
  async function run() {
    setBusy(true);
    try {
      await api.summarizeAgain(conversationId);
      toast("Summarizing again: the new summary appears here in a few minutes. Your edits are kept.");
      onQueued();
    } catch (err) {
      toastError(err, "Couldn't summarize again");
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="row" style={{ gap: 8, alignItems: "center", flexWrap: "wrap", marginTop: 12 }}>
      <button type="button" className="btn btn-sm" disabled={busy} onClick={() => void run()}>
        <RefreshCw size={14} className={busy ? "spin" : undefined} /> Summarize again
      </button>
      {outdated && (
        <span className="faint">Made before the latest summary rules (people named only when certain).</span>
      )}
    </div>
  );
}

/** Meetings list: refresh my recent meetings' summaries in one go. */
export function SummarizeRecentButton() {
  const [busy, setBusy] = useState(false);
  async function run() {
    setBusy(true);
    try {
      const r = await api.summarizeRecentAgain(14);
      toast(
        r.queued
          ? `Summarizing ${r.queued} recent meeting(s) again. Your edits are kept.`
          : "Every recent summary is already up to date.",
      );
    } catch (err) {
      toastError(err, "Couldn't summarize again");
    } finally {
      setBusy(false);
    }
  }
  return (
    <button type="button" className="btn btn-sm" disabled={busy} onClick={() => void run()}
            title="Meetings of the last 14 days you own or edit whose summary was made with older rules">
      <RefreshCw size={14} className={busy ? "spin" : undefined} /> Refresh recent summaries
    </button>
  );
}
