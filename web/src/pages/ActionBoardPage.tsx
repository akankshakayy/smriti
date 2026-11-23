import { CalendarClock, Check, CircleSlash, Link2, ListChecks, X } from "lucide-react";
import { useMemo, useState } from "react";
import { Link } from "react-router-dom";

import * as api from "../api/endpoints";
import type { ActionDeadline, ActionPoint, ActionStatus, AssigneeStatus } from "../api/types";
import { useUser } from "../auth/AuthContext";
import { InlineEdit } from "../components/InlineEdit";
import { SourcesButton } from "../components/SourcesButton";
import { Empty, ErrorAlert, Loading } from "../components/ui";
import { formatDate } from "../lib/format";
import { useAsync } from "../lib/useAsync";

type View = "mine" | "all" | "meeting";

const STATUS_LABEL: Record<ActionStatus | AssigneeStatus, string> = {
  open: "Open", in_progress: "In progress", blocked: "Blocked", overdue: "Overdue", done: "Done",
  dropped: "Dropped", pending: "Pending",
};  // prettier-ignore
const STATUS_TONE: Record<ActionStatus, string> = {
  open: "pill", in_progress: "pill pill-sky", blocked: "pill pill-sun", overdue: "pill pill-danger",
  done: "pill pill-mint", dropped: "pill",
};  // prettier-ignore
const FILTERS: (ActionStatus | "all")[] = ["all", "open", "in_progress", "blocked", "overdue", "done"];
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

export function ActionBoardPage() {
  const [view, setView] = useState<View>("mine");
  const [status, setStatus] = useState<ActionStatus | "all">("all");
  const list = useAsync(
    () => api.listActionPoints({ mine: view === "mine", action_status: status === "all" ? undefined : status }),
    [view, status],
  );
  const [points, setPoints] = useState<Record<string, ActionPoint>>({});
  const [error, setError] = useState<string>();

  // Rows replaced by the API's answer after an action (keeps the list's order).
  const shown = useMemo(() => (list.data ?? []).map((p) => points[p.id] ?? p), [list.data, points]);
  const groups = useMemo(() => {
    const map = new Map<string, ActionPoint[]>();
    shown.forEach((p) => {
      const key = p.origin_conversation_title ?? p.origin_conversation_id;
      map.set(key, [...(map.get(key) ?? []), p]);
    });
    return [...map.entries()];
  }, [shown]);

  async function act(run: () => Promise<ActionPoint>) {
    setError(undefined);
    try {
      const updated = await run();
      setPoints((prev) => ({ ...prev, [updated.id]: updated }));
    } catch (err) {
      setError((err as Error).message);
    }
  }

  return (
    <>
      <header className="page-head">
        <div>
          <h1 className="page-title">Action points</h1>
          <p className="page-sub">
            Tasks from your meetings, each with the moment it was said. Deadlines show where they came from;
            only stated or accepted ones can become overdue.
          </p>
        </div>
      </header>

      <div className="row" style={{ flexWrap: "wrap", gap: 12, marginBottom: 18 }}>
        <div className="chips clay-sunken" role="group" aria-label="View">
          {(["mine", "all", "meeting"] as View[]).map((v) => (
            <button key={v} type="button" className={`chip${view === v ? " active" : ""}`} aria-pressed={view === v}
                    onClick={() => setView(v)}>
              {v === "mine" ? "Mine" : v === "all" ? "All I can see" : "By meeting"}
            </button>
          ))}
        </div>
        <div className="chips clay-sunken" role="group" aria-label="Status">
          {FILTERS.map((s) => (
            <button key={s} type="button" className={`chip${status === s ? " active" : ""}`} aria-pressed={status === s}
                    onClick={() => setStatus(s)}>
              {s === "all" ? "Any status" : STATUS_LABEL[s]}
            </button>
          ))}
        </div>
      </div>

      <ErrorAlert error={error ?? list.error} />
      {list.loading && !list.data && <Loading label="Loading action points" />}
      {list.data?.length === 0 && (
        <div className="clay">
          <Empty icon={<ListChecks size={30} />} title="No action points here">
            They appear after a meeting is processed, with the lines they come from.
          </Empty>
        </div>
      )}

      {view === "meeting" ? (
        groups.map(([title, items]) => (
          <section key={title} className="stack" style={{ gap: 12, marginBottom: 22 }}>
            <h2 className="card-title">{title}</h2>
            {items.map((p) => <ActionCard key={p.id} point={p} act={act} />)}
          </section>
        ))
      ) : (
        <div className="stack" style={{ gap: 12 }}>
          {shown.map((p) => <ActionCard key={p.id} point={p} act={act} />)}
        </div>
      )}
    </>
  );
}

function ActionCard({ point: p, act }: { point: ActionPoint; act: (run: () => Promise<ActionPoint>) => Promise<void> }) {
  const user = useUser();
  const mine = p.assignees.filter((a) => a.user_id === user.id && a.confirmed);
  const deadline = deadlineLabel(p.deadline);
  const [changing, setChanging] = useState(false);
  const [newDate, setNewDate] = useState("");
  const pending = p.proposals.filter((x) => x.state === "pending");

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
          <Link className="faint action-source" to={momentUrl(p.origin_conversation_id, p.evidence_segment_ids[0])}>
            <Link2 size={13} /> From “{p.origin_conversation_title ?? "a meeting"}”: hear where it was said
          </Link>
          <SourcesButton segmentIds={p.evidence_segment_ids} />
        </div>
        <span className={STATUS_TONE[p.status]} data-status={p.status}>{STATUS_LABEL[p.status]}</span>
      </div>

      <ul className="assignees">
        {p.assignees.length === 0 && <li className="faint">No assignee was named.</li>}
        {p.assignees.map((a) => (
          <li key={a.id}>
            <strong>{a.display_name}</strong>
            {!a.confirmed && <span className="pill pill-sun">name not confirmed</span>}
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
      {p.blocked_by.length > 0 && (
        <p className="faint" style={{ fontSize: 13, margin: "8px 0 0" }}>
          <CircleSlash size={13} /> Waits on {p.blocked_by.length} other action point{p.blocked_by.length === 1 ? "" : "s"}.
        </p>
      )}
    </article>
  );
}
