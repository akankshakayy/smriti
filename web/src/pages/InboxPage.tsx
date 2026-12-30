import { Bell, Check, CheckCheck, Link2, Pencil, ShieldCheck, Wrench, X } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";

import * as api from "../api/endpoints";
import type { AdminApprovalRequest, AppNotification, PendingProposal, ToolApproval } from "../api/types";
import { useOptionalUser } from "../auth/AuthContext";
import { STATUS_LABEL } from "../components/ActionCard";
import { Empty, ErrorAlert, Loading } from "../components/ui";
import { failureReason } from "../lib/failures";
import { formatDateTime } from "../lib/format";
import { STAGE_LABEL } from "../lib/status";
import { useAsync } from "../lib/useAsync";
import { usePageTitle } from "../lib/title";
import { toast, toastError } from "../lib/toast";
import { InboxArt } from "../components/Art";
import { MeetingEmailInbox } from "../components/MeetingEmails";

/** One place for what waits on me (plan 14.6): tool calls agents want to make for
 *  me, status changes proposed from later meetings, and notifications. */
export function InboxPage() {
  usePageTitle("Inbox");
  const approvals = useAsync(() => api.listMyApprovals(), []);
  const proposals = useAsync(() => api.listPendingProposals(), []);
  const notifications = useAsync(() => api.listNotifications(), []);
  const isAdmin = useOptionalUser()?.role === "admin";
  const requests = useAsync(
    () => (isAdmin ? api.listApprovalRequests("pending") : Promise.resolve([] as AdminApprovalRequest[])),
    [isAdmin],
  );
  const [done, setDone] = useState<Set<string>>(new Set());
  const [read, setRead] = useState<Record<string, string>>({});
  const [error, setError] = useState<string>();

  async function run(id: string, action: () => Promise<unknown>) {
    setError(undefined);
    try {
      await action();
      setDone((prev) => new Set(prev).add(id));
      toast("Decision saved.");
    } catch (err) {
      setError((err as Error).message);
      toastError(err, "Couldn't save the decision");
    }
  }

  async function markRead(n: AppNotification) {
    setError(undefined);
    try {
      const updated = await api.markNotificationRead(n.id);
      setRead((prev) => ({ ...prev, [n.id]: updated.read_at ?? new Date().toISOString() }));
    } catch (err) {
      setError((err as Error).message);
      toastError(err, "Couldn't mark it read");
    }
  }

  const waitingApprovals = (approvals.data ?? []).filter((a) => !done.has(a.id));
  const waitingProposals = (proposals.data ?? []).filter((p) => !done.has(p.id));
  const waitingRequests = (requests.data ?? []).filter((r) => !done.has(r.id));
  const notes = (notifications.data ?? []).map((n) => ({ ...n, read_at: read[n.id] ?? n.read_at }));
  const unread = notes.filter((n) => !n.read_at);

  return (
    <>
      <header className="page-head">
        <div>
          <h1 className="page-title">Approvals and notifications</h1>
          <p className="page-sub">What waits on you: nothing an agent wants to change and no proposed status runs until you decide.</p>
        </div>
      </header>
      <ErrorAlert error={error} />

      <section className="clay card" aria-label="Tool approvals" style={{ marginBottom: 20 }}>
        <h2 className="card-title">
          <Wrench size={19} /> Tool calls waiting for you
          {waitingApprovals.length > 0 && <span className="pill pill-sun">{waitingApprovals.length}</span>}
        </h2>
        <ErrorAlert error={approvals.error} />
        {approvals.loading && !approvals.data && <Loading label="Loading approvals" />}
        {approvals.data && waitingApprovals.length === 0 && <p className="faint inbox-none">Nothing to approve.</p>}
        <ul className="inbox-list">
          {waitingApprovals.map((a) => <ApprovalRow key={a.id} approval={a} run={run} />)}
        </ul>
      </section>

      {isAdmin && (
        <section className="clay card" aria-label="Admin requests" style={{ marginBottom: 20 }}>
          <h2 className="card-title">
            <ShieldCheck size={19} /> Admin requests
            {waitingRequests.filter((r) => r.can_decide).length > 0 && (
              <span className="pill pill-sun">{waitingRequests.filter((r) => r.can_decide).length}</span>
            )}
          </h2>
          <p className="faint">Changes another admin asked for. A second admin approves them; nobody approves their own.</p>
          <ErrorAlert error={requests.error} />
          {requests.loading && !requests.data && <Loading label="Loading admin requests" />}
          {requests.data && waitingRequests.length === 0 && <p className="faint inbox-none">No admin requests waiting.</p>}
          <ul className="inbox-list">
            {waitingRequests.map((r) => (
              <li key={r.id} className="inbox-item" aria-label={r.summary}>
                <div style={{ minWidth: 0, flex: "1 1 260px" }}>
                  <div className="inbox-text">{r.summary}</div>
                  <div className="faint inbox-meta">
                    Asked by {r.requested_by_name ?? "an admin"} · {formatDateTime(r.created_at)}
                  </div>
                </div>
                {r.can_decide ? (
                  <div className="row" style={{ gap: 8 }}>
                    <button type="button" className="btn btn-sm btn-primary" onClick={() => run(r.id, () => api.decideApprovalRequest(r.id, "approve"))}>
                      <Check size={14} /> Approve
                    </button>
                    <button type="button" className="btn btn-sm btn-ghost" onClick={() => run(r.id, () => api.decideApprovalRequest(r.id, "reject"))}>
                      <X size={14} /> Reject
                    </button>
                  </div>
                ) : (
                  <span className="faint inbox-meta">Waiting for another admin</span>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}

      <MeetingEmailInbox />

      <section className="clay card" aria-label="Proposed updates" style={{ marginBottom: 20 }}>
        <h2 className="card-title">
          <CheckCheck size={19} /> Proposed action point updates
          {waitingProposals.length > 0 && <span className="pill pill-sun">{waitingProposals.length}</span>}
        </h2>
        <ErrorAlert error={proposals.error} />
        {proposals.loading && !proposals.data && <Loading label="Loading proposals" />}
        {proposals.data && waitingProposals.length === 0 && <p className="faint inbox-none">No proposals waiting.</p>}
        <ul className="inbox-list">
          {waitingProposals.map((p) => <ProposalRow key={p.id} proposal={p} run={run} />)}
        </ul>
      </section>

      <section className="clay card" aria-label="Notifications">
        <h2 className="card-title">
          <Bell size={19} /> Notifications
          {unread.length > 0 && <span className="pill pill-sky">{unread.length} unread</span>}
        </h2>
        <ErrorAlert error={notifications.error} />
        {notifications.loading && !notifications.data && <Loading label="Loading notifications" />}
        {notifications.data?.length === 0 && (
          <Empty art={<InboxArt />} title="No notifications">You'll hear here when something needs you.</Empty>
        )}
        <ul className="inbox-list">
          {notes.map((n) => (
            <li key={n.id} className={`inbox-item${n.read_at ? " is-read" : ""}`} aria-label={notificationText(n)}>
              <div style={{ minWidth: 0, flex: "1 1 260px" }}>
                <div className="inbox-text">{notificationText(n)}</div>
                <div className="faint inbox-meta">
                  {formatDateTime(n.created_at)}
                  {n.conversation_id && <> · <Link to={notificationPath(n)}>open the meeting</Link></>}
                </div>
              </div>
              {n.read_at ? (
                <span className="faint inbox-meta">Read</span>
              ) : (
                <button type="button" className="btn btn-sm btn-ghost" onClick={() => markRead(n)}>
                  <Check size={14} /> Mark as read
                </button>
              )}
            </li>
          ))}
        </ul>
      </section>
    </>
  );
}

type Run = (id: string, action: () => Promise<unknown>) => Promise<void>;

function ApprovalRow({ approval: a, run }: { approval: ToolApproval; run: Run }) {
  const shown = typeof a.arguments === "string" ? a.arguments : JSON.stringify(a.arguments, null, 2);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(shown);
  const [invalid, setInvalid] = useState<string>();

  function approveEdited() {
    let parsed: unknown;
    try {
      parsed = JSON.parse(draft);
    } catch {
      setInvalid("The arguments must be valid JSON.");
      return;
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      setInvalid("The arguments must be a JSON object.");
      return;
    }
    setInvalid(undefined);
    void run(a.id, () => api.decideApproval(a.id, "approve", parsed as Record<string, unknown>));
  }

  return (
    <li className="inbox-item" aria-label={`Tool ${a.tool_name}`}>
      <div style={{ minWidth: 0, flex: "1 1 260px" }}>
        <div className="inbox-text">
          <strong>{a.tool_name}</strong> <span className={`pill ${a.risk === "external" ? "pill-danger" : "pill-sun"}`}>{a.risk}</span>
        </div>
        {editing ? (
          <>
            <textarea
              className="input inbox-args inbox-edit"
              aria-label={`Arguments for ${a.tool_name}`}
              rows={6}
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
            />
            <ErrorAlert error={invalid} />
          </>
        ) : (
          <pre className="inbox-args">{shown}</pre>
        )}
        <div className="faint inbox-meta">Requested {formatDateTime(a.created_at)}</div>
      </div>
      <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
        {editing ? (
          <>
            <button type="button" className="btn btn-sm btn-primary" onClick={approveEdited}>
              <Check size={14} /> Approve with these arguments
            </button>
            <button type="button" className="btn btn-sm btn-ghost" onClick={() => { setEditing(false); setDraft(shown); setInvalid(undefined); }}>
              Cancel
            </button>
          </>
        ) : (
          <>
            <button type="button" className="btn btn-sm btn-primary" onClick={() => run(a.id, () => api.decideApproval(a.id, "approve"))}>
              <Check size={14} /> Approve
            </button>
            {typeof a.arguments !== "string" && (
              <button type="button" className="btn btn-sm btn-ghost" onClick={() => setEditing(true)}>
                <Pencil size={14} /> Edit, then approve
              </button>
            )}
            <button type="button" className="btn btn-sm btn-ghost" onClick={() => run(a.id, () => api.decideApproval(a.id, "reject"))}>
              <X size={14} /> Reject
            </button>
          </>
        )}
      </div>
    </li>
  );
}

function ProposalRow({ proposal: p, run }: { proposal: PendingProposal; run: Run }) {
  return (
    <li className="inbox-item" aria-label={`Proposal for ${p.action_point_title}`}>
      <div style={{ minWidth: 0, flex: "1 1 260px" }}>
        <div className="inbox-text">
          <strong>{p.action_point_title}</strong>
          {p.assignee_name && <span className="faint"> · {p.assignee_name}</span>}: mark as{" "}
          <strong>{STATUS_LABEL[p.proposed_status]}</strong>
        </div>
        <div className="inbox-meta">
          Because it was said: <q>{p.quote}</q>{" "}
          <Link to={`/conversations/${p.conversation_id}${p.segment_ids[0] ? `?seg=${p.segment_ids[0]}&play=1` : ""}`}>
            <Link2 size={12} /> in “{p.conversation_title ?? "a later meeting"}”
          </Link>
        </div>
      </div>
      <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
        <button type="button" className="btn btn-sm btn-primary" onClick={() => run(p.id, () => api.decideProposal(p.id, "confirm"))}>
          <Check size={14} /> Confirm
        </button>
        <button type="button" className="btn btn-sm btn-ghost" onClick={() => run(p.id, () => api.decideProposal(p.id, "reject"))}>
          <X size={14} /> Reject
        </button>
      </div>
    </li>
  );
}

/** Where a notification's link goes: a new speaker version opens on the Speakers tab. */
export function notificationPath(n: AppNotification): string {
  const base = `/conversations/${n.conversation_id}`;
  if (n.kind === "speakers_to_confirm") return `${base}?tab=speakers`;
  return n.kind === "speaker_version_ready" ? `${base}?tab=speakers&speakers=new` : base;
}

/** A notification in words, from what its payload says (never more). */
export function notificationText(n: AppNotification): string {
  const p = n.payload;
  if (n.kind === "break_glass_started") {
    return `An administrator (${String(p.admin_username ?? "unknown")}) opened this meeting under break-glass: “${String(p.reason ?? "")}”.`;
  }
  if (n.kind === "speaker_version_ready") {
    const c = (p.counts ?? {}) as Record<string, number>;
    return `New speaker names are ready to check (joint naming): ${c.named ?? 0} named (${c.sure ?? 0} sure, ${c.likely ?? 0} likely), ${c.could_be_a_or_b ?? 0} could be A or B, ${c.unknown ?? 0} unknown. Nothing changed until you confirm.`;
  }
  if (n.kind === "speakers_to_confirm") {
    const count = Number(p.speakers ?? 0);
    return `Who spoke in this meeting? ${count} speaker${count === 1 ? "" : "s"} to confirm, one short clip each.`;
  }
  if (n.kind === "confirm_speakers") {
    const labels = Array.isArray(p.speaker_labels) ? p.speaker_labels.join(", ") : "some speakers";
    return `Confirm who ${labels} ${Array.isArray(p.speaker_labels) && p.speaker_labels.length === 1 ? "is" : "are"}: action points wait for their names.`;
  }
  if (n.kind === "dependency_update") {
    return `${String(p.message ?? "A blocking action point changed")} (“${String(p.blocker_title ?? "")}” → “${String(p.dependent_title ?? "")}”)`;
  }
  if (n.kind === "asr_fallback") {
    return `Transcription fell back from ${String(p.from ?? "the first provider")} to ${String(p.to ?? "another")} (${String(p.reason ?? "").replace(/_/g, " ")}) for meeting ${String(p.conversation_id ?? "")}.`;
  }
  if (n.kind === "meeting_failed") {
    const step = STAGE_LABEL[String(p.stage) as keyof typeof STAGE_LABEL] ?? "Processing";
    return `A meeting could not be finished: ${step} failed. ${failureReason(p.reason)} The recording is safe; open the meeting to try again.`;
  }
  if (n.kind === "indic_worker_down") {
    return `Indic-Transcribe is down (last heard ${p.down_since ? formatDateTime(String(p.down_since)) : "a while ago"}). New meetings wait for it; on a meeting's page you can choose another model now.`;
  }
  if (n.kind === "indic_worker_back") {
    return `Indic-Transcribe is back after ${Number(p.minutes ?? 0)} minutes. ${Number(p.other_model_meetings ?? 0)} meeting(s) were transcribed by another model meanwhile.`;
  }
  if (n.kind === "asr_auth_failed") {
    return `Sarvam rejected its API key: transcription of meeting ${String(p.conversation_id ?? "")} failed (no fallback). Check SARVAM_API_KEY.`;
  }
  if (n.kind === "sarvam_budget") {
    return `Sarvam usage reached ${String(p.threshold_percent ?? "")}% of this month's budget: ${String(p.used_hours ?? "")} of ${String(p.budget_hours ?? "")} hours (${String(p.month ?? "")}).`;
  }
  if (n.kind === "voice_enrollment") {
    const who = String(p.display_name ?? "Someone");
    const what = p.event === "re_recorded" ? "re-recorded their voice" : p.event === "device_added" ? "added a recording from another device" : "enrolled their voice";
    return `${who} ${what} (${p.quality === "accepted" ? "accepted" : String(p.quality ?? "").replace(/_/g, " ")}).`;
  }
  if (n.kind === "voice_enrollment_digest") {
    return `Voice enrollment on ${String(p.day ?? "")}: ${Number(p.new_enrollments ?? 0)} new, ${Number(p.re_recordings ?? 0)} re-recorded, ${Number(p.needs_re_recording ?? 0)} need re-recording, ${Number(p.deletions ?? 0)} deleted.`;
  }
  if (n.kind === "voice_enroll_reminder") {
    return `${String(p.reminded_by ?? "An administrator")} invites you to enroll your voice (optional): open "My voice" to record about 40 seconds of talking.`;
  }
  if (n.kind === "meeting_email_ask") {
    return "This meeting's summary is ready. Send it in tonight's e-mail? Decide under Meeting e-mails.";
  }
  if (n.kind === "meeting_email_grouping") {
    return `${Number(p.meetings ?? 0)} meetings are approved for tonight's e-mail: choose how to group them under Meeting e-mails${p.held ? " (nothing was sent until you do)" : ""}.`;
  }
  if (n.kind === "meeting_email_sent") {
    return `${Number(p.meetings ?? 0)} meeting(s) were e-mailed to ${Number(p.recipients ?? 0)} recipient(s)${Number(p.failed ?? 0) ? `; ${Number(p.failed)} could not be sent` : ""}.`;
  }
  if (n.kind === "meeting_email_problem") {
    const why = p.reason === "mail_server_not_set" ? "no mail server is set up" : String(p.reason ?? "sending failed").replace(/_/g, " ");
    return `${Number(p.meetings ?? 0)} approved meeting(s) were not e-mailed: ${why}. They will be tried again tomorrow.`;
  }
  if (n.kind === "admin_request") {
    return `An admin asks for your approval: ${String(p.summary ?? "a change")}. Approve or reject it under Admin requests.`;
  }
  return typeof p.message === "string" ? p.message : n.kind.replace(/_/g, " ");
}
