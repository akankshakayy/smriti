import { Trash2 } from "lucide-react";
import { useState } from "react";
import { useNavigate } from "react-router-dom";

import * as api from "../api/endpoints";
import { useAsync } from "../lib/useAsync";
import { ErrorAlert } from "./ui";

/** Owner-only: delete the meeting and everything made from it, after typing its
 *  title. With maker-checker on, the request waits for an admin's approval. */
export function DeleteMeetingPanel({ conversationId, title }: { conversationId: string; title: string }) {
  const navigate = useNavigate();
  const state = useAsync(() => api.getDeletionState(conversationId), [conversationId]);
  const [open, setOpen] = useState(false);
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const [pending, setPending] = useState(false);
  const matches = typed.trim() === title.trim();
  const waiting = pending || state.data?.status === "pending_approval";

  async function confirm() {
    setBusy(true);
    setError(undefined);
    try {
      const result = await api.deleteConversation(conversationId, typed);
      if (result.status === "deleted") {
        navigate("/conversations", { replace: true, state: { notice: `“${title}” was deleted.` } });
        return;
      }
      setPending(true);
      setOpen(false);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="clay card delete-panel" aria-label="Delete meeting">
      <h2 className="card-title">
        <Trash2 size={19} /> Delete meeting
      </h2>
      {waiting ? (
        <p className="muted delete-note" role="status">
          Deletion requested. It waits for an administrator's approval; until then the meeting stays as it is.
        </p>
      ) : !open ? (
        <>
          <p className="muted delete-note">
            Removes the recording, every transcript version, the summary, action points from this meeting, search
            entries and answers that cite it. This cannot be undone.
          </p>
          <button type="button" className="btn btn-sm btn-ghost delete-start" onClick={() => setOpen(true)}>
            <Trash2 size={14} /> Delete this meeting…
          </button>
        </>
      ) : (
        <div className="stack" style={{ gap: 10 }}>
          <label className="delete-note" htmlFor="delete-confirm">
            Type the meeting's title, <strong>{title}</strong>, to confirm.
          </label>
          <input
            id="delete-confirm"
            className="input"
            value={typed}
            autoComplete="off"
            onChange={(e) => setTyped(e.target.value)}
          />
          <ErrorAlert error={error} />
          <div className="row" style={{ gap: 8 }}>
            <button type="button" className="btn btn-sm btn-danger" disabled={!matches || busy} onClick={confirm}>
              <Trash2 size={14} /> {busy ? "Deleting…" : "Delete for good"}
            </button>
            <button type="button" className="btn btn-sm btn-ghost" onClick={() => { setOpen(false); setTyped(""); setError(undefined); }}>
              Cancel
            </button>
          </div>
        </div>
      )}
    </section>
  );
}
