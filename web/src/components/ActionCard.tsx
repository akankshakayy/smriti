import { CalendarClock, Check, CircleSlash, Link2, X } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";

import * as api from "../api/endpoints";
import type { ActionDeadline, ActionPoint, ActionStatus, AssigneeStatus } from "../api/types";
import { useUser } from "../auth/AuthContext";
import { formatDate } from "../lib/format";
import { InlineEdit } from "./InlineEdit";
import { SourcesButton } from "./SourcesButton";

export const STATUS_LABEL: Record<ActionStatus | AssigneeStatus, string> = {
  open: "Open", in_progress: "In progress", blocked: "Blocked", overdue: "Overdue", done: "Done",
  dropped: "Dropped", pending: "Pending",
};  // prettier-ignore
export const STATUS_TONE: Record<ActionStatus, string> = {
  open: "pill", in_progress: "pill pill-sky", blocked: "pill pill-sun", overdue: "pill pill-danger",
  done: "pill pill-mint", dropped: "pill",
};  // prettier-ignore
const ASSIGNEE_STATUSES: AssigneeStatus[] = ["pending", "in_progress", "blocked", "done"];

/** The cited moment in the recording. */
const momentUrl = (conversationId: string, segmentId?: string) =>
  `/conversations/${conversationId}${segmentId ? `?seg=${segmentId}` : ""}`;

/** "stated", "set by Smriti – please accept", "changed by X", ... with the date. */
export function deadlineLabel(d: ActionDeadline | null): { text: string; needsAcceptance: boolean } {
  if (!d) return { text: "No deadline", needsAcceptance: false };
  const when = d.due_date ? formatDate(d.due_date) : "no date";
  if (d.source === "stated") {
    return { text: `Stated: “${d.stated_as}”${d.due_date ? ` · ${when}` : ""}`, needsAcceptance: false };
  }
  if (d.source === "smriti_set") {
    return d.acceptance === "accepted"
      ? { text: `Set by Smriti · accepted by ${d.accepted_by_name ?? "the assignee"} · ${when}`, needsAcceptance: false }
      : { text: `Set by Smriti – please accept · ${when}`, needsAcceptance: true };
  }
  return { text: `Changed by ${d.set_by_name ?? "someone"} · ${when}`, needsAcceptance: false };
}

/** One action point with its assignees, deadline (Accept / Change for your own),
 *  pending proposals (Confirm / Reject) and sources. Used by the action board and
 *  the meeting page (plans 10.10, 14.4). `act` runs a change and stores the answer. */
export function ActionCard({
  point: p,
  act,
  showOrigin = true,
}: {
  point: ActionPoint;
  act: (run: () => Promise<ActionPoint>) => Promise<void>;
  /** Off on the meeting page itself. */
  showOrigin?: boolean;
}) {
  const user = useUser();
  const mine = p.assignees.filter((a) => a.user_id === user.id && a.confirmed);
  const deadline = deadlineLabel(p.deadline);
  const [changing, setChanging] = useState(false);
  const [newDate, setNewDate] = useState("");
  const pending = p.proposals.filter((x) => x.state === "pending");
  const waitsOn = p.blocked_by.length + (p.hidden_blocked_by ?? 0);

  return (
    <article className={`clay card action-card${p.status === "overdue" ? " is-overdue" : ""}`} aria-label={p.title}>
      <div className="row" style={{ gap: 10, alignItems: "flex-start" }}>
        <div style={{ minWidth: 0, flex: 1 }}>
          <h3 className="action-title">
            <InlineEdit label={`title of ${p.title}`} initial={p.title} canEdit={!!p.can_edit}
                        onSave={(title) => act(() => api.editActionTitle(p.id, title))}>
              {p.title}
            </InlineEdit>
          </h3>
          {showOrigin && (
            <Link className="faint action-source" to={momentUrl(p.origin_conversation_id, p.evidence_segment_ids[0])}>
              <Link2 size={13} /> From “{p.origin_conversation_title ?? "a meeting"}”: hear where it was said
            </Link>
          )}
          <SourcesButton segmentIds={p.evidence_segment_ids} />
        </div>
        <span className={STATUS_TONE[p.status]} data-status={p.status}>{STATUS_LABEL[p.status]}</span>
      </div>

      <ul className="assignees">
        {p.assignees.length === 0 && <li className="faint">No assignee was named.</li>}
        {p.assignees.map((a) => (
          <li key={a.id}>
            {/* 10.67: an unconfirmed owner is never shown as "Speaker N". */}
            <strong>{a.confirmed ? a.display_name : "Owner: to be confirmed"}</strong>
            {mine.includes(a) ? (
              <select className="select select-sm" aria-label={`My status for ${p.title}`} value={a.status}
                      onChange={(e) => act(() => api.setAssigneeStatus(p.id, a.id, e.target.value as AssigneeStatus))}>
                {ASSIGNEE_STATUSES.map((s) => <option key={s} value={s}>{STATUS_LABEL[s]}</option>)}
              </select>
            ) : (
              <span className="faint">{STATUS_LABEL[a.status]}</span>
            )}
          </li>
        ))}
      </ul>

      <div className={`deadline${p.status === "overdue" ? " overdue" : ""}`}>
        <CalendarClock size={15} /> <span title={p.deadline?.reason ?? p.deadline?.quote ?? undefined}>{deadline.text}</span>
        {p.deadline?.source === "stated" && p.deadline.evidence_segment_ids[0] && (
          <Link className="faint" to={momentUrl(p.origin_conversation_id, p.deadline.evidence_segment_ids[0])}> (where)</Link>
        )}
        {mine.length > 0 && (
          <span className="row" style={{ gap: 6, marginLeft: "auto" }}>
            {deadline.needsAcceptance && (
              <button className="btn btn-sm btn-primary" type="button" onClick={() => act(() => api.acceptDeadline(p.id))}>
                <Check size={14} /> Accept
              </button>
            )}
            {changing ? (
              <>
                <input className="input input-sm" type="date" aria-label={`New deadline for ${p.title}`} value={newDate}
                       onChange={(e) => setNewDate(e.target.value)} />
                <button className="btn btn-sm" type="button" disabled={!newDate}
                        onClick={() => { setChanging(false); act(() => api.changeDeadline(p.id, newDate)); }}>
                  Save
                </button>
              </>
            ) : (
              <button className="btn btn-sm btn-ghost" type="button" onClick={() => setChanging(true)}>Change</button>
            )}
          </span>
        )}
      </div>

      {pending.length > 0 && (
        <div className="proposals">
          {pending.map((x) => (
            <div key={x.id} className="proposal clay-sunken">
              <div>
                Proposed from <Link to={momentUrl(x.conversation_id, x.segment_ids[0])}>“{x.conversation_title ?? "a later meeting"}”</Link>:{" "}
                <strong>{STATUS_LABEL[x.proposed_status]}</strong>, because it was said: <q>{x.quote}</q>
              </div>
              <div className="row" style={{ gap: 6, marginTop: 8 }}>
                <button className="btn btn-sm btn-primary" type="button" onClick={() => act(() => api.decideProposal(x.id, "confirm"))}>
                  <Check size={14} /> Confirm
                </button>
                <button className="btn btn-sm btn-ghost" type="button" onClick={() => act(() => api.decideProposal(x.id, "reject"))}>
                  <X size={14} /> Reject
                </button>
              </div>
            </div>
          ))}
        </div>
      )}
      {waitsOn > 0 && (
        <p className="faint" style={{ fontSize: 13, margin: "8px 0 0" }}>
          <CircleSlash size={13} /> Waits on {waitsOn} other action point{waitsOn === 1 ? "" : "s"}
          {p.hidden_blocked_by ? ` (${p.hidden_blocked_by} you cannot open)` : ""}.
        </p>
      )}
    </article>
  );
}
