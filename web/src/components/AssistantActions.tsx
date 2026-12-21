import { Check, CircleAlert, Loader2, X } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";

import * as api from "../api/endpoints";
import { errorMessage } from "../api/client";
import type { AssistantAction } from "../api/types";
import { RECORDER_EVENT } from "./MeetingRecorder";

/** What the page does after a confirmed change (11.8): open a page, stop this page's
 *  recorder, or delete through the meeting's own endpoint with the typed title. */
export async function afterConfirmed(
  action: AssistantAction,
  typedTitle: string,
  navigate: (path: string) => void,
): Promise<string | null> {
  if (action.client === "stop_recording") {
    window.dispatchEvent(new CustomEvent(RECORDER_EVENT, { detail: { action: "stop" } }));
    return null;
  }
  if (action.client === "delete_meeting") {
    const id = String(action.arguments?.conversation_id ?? "");
    const out = await api.deleteConversation(id, typedTitle);
    if (out.status === "pending_approval") return "Deletion requested: it waits for an admin's approval.";
    navigate("/conversations");
    return "The meeting was deleted.";
  }
  if (action.navigate) navigate(action.navigate);
  return null;
}

/** One thing the assistant did or proposes. A change shows exactly what Confirm runs
 *  (text written by the app, not the AI) and nothing happens until the person taps it. */
export function AssistantActionCard({
  action,
  onDecided,
  onNavigate,
}: {
  action: AssistantAction;
  onDecided: (action: AssistantAction, typedTitle: string) => Promise<void>;
  onNavigate: () => void;
}) {
  const [title, setTitle] = useState("");
  const [busy, setBusy] = useState<"approve" | "reject" | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function decide(decision: "approve" | "reject") {
    if (!action.approval_id) return;
    setBusy(decision);
    setError(null);
    try {
      const args = decision === "approve" && action.needs_title ? { ...(action.arguments ?? {}), confirm_title: title } : undefined;
      await api.decideApproval(action.approval_id, decision, args);
      await onDecided(action, title);
    } catch (e) {
      setError(errorMessage(e, "Could not save your decision. Please try again."));
    } finally {
      setBusy(null);
    }
  }

  if (action.status === "awaiting_confirmation") {
    const blocked = action.needs_title && !title.trim();
    return (
      <div className="assistant-confirm" role="group" aria-label={`Confirm: ${action.title}`}>
        <p className="assistant-confirm-title">{action.title}?</p>
        {action.needs_title && (
          <label className="field">
            <span className="faint">Type the meeting&apos;s title to confirm</span>
            <input className="input" value={title} onChange={(e) => setTitle(e.target.value)} autoComplete="off" />
          </label>
        )}
        {error && (
          <p className="danger-text" role="alert">
            {error}
          </p>
        )}
        <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
          <button
            type="button"
            className={`btn btn-sm ${action.needs_title ? "btn-danger" : "btn-primary"}`}
            disabled={busy !== null || blocked}
            onClick={() => void decide("approve")}
          >
            {busy === "approve" ? <Loader2 size={14} className="spin" /> : <Check size={14} />} Confirm
          </button>
          <button type="button" className="btn btn-sm btn-ghost" disabled={busy !== null} onClick={() => void decide("reject")}>
            <X size={14} /> Cancel
          </button>
        </div>
      </div>
    );
  }
  if (action.status === "cancelled") {
    return <p className="faint assistant-action">Cancelled: {action.title}. Nothing changed.</p>;
  }
  if (action.status === "refused" || action.status === "error") {
    return (
      <p className="assistant-action danger-text">
        <CircleAlert size={14} aria-hidden /> Not done{action.risk === "write" ? `: ${action.title}` : ""}. {action.error}
      </p>
    );
  }
  // Done.
  return (
    <div className="assistant-action">
      {action.done && (
        <p>
          <Check size={14} aria-hidden className="mint-text" /> {action.done}
        </p>
      )}
      {action.items.length > 0 && (
        <ul className="assistant-items">
          {action.items.map((item, i) => (
            <li key={`${item.link ?? item.title}-${i}`}>
              {item.link ? (
                <Link to={item.link} onClick={onNavigate}>
                  {item.title}
                </Link>
              ) : (
                <span>{item.title}</span>
              )}
              {item.detail && <span className="faint"> · {item.detail}</span>}
            </li>
          ))}
        </ul>
      )}
      {action.items.length === 0 && !action.done && action.navigate && (
        <Link className="chip" to={action.navigate} onClick={onNavigate}>
          Open
        </Link>
      )}
      {action.items.length === 0 && !action.done && !action.navigate && action.risk === "read" && (
        <p className="faint">Nothing found.</p>
      )}
    </div>
  );
}
