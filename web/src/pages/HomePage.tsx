import {
  CalendarCheck, CheckCheck, CircleSlash, ClipboardList, History, Mic, MessageCircleQuestion,
  Send, Settings2, ShieldAlert, Trash2, UserCheck, Wrench,
} from "lucide-react";  // prettier-ignore
import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { Link, useNavigate } from "react-router-dom";

import * as api from "../api/endpoints";
import type { ActionPoint, Blocker, MyHome, MyMeeting, MyPreferences, Notice, PointRef } from "../api/types";
import { useUser } from "../auth/AuthContext";
import { ActionCard, STATUS_LABEL, STATUS_TONE, deadlineLabel } from "../components/ActionCard";
import { ThemeToggle } from "../components/ThemeToggle";
import { ErrorAlert, Loading } from "../components/ui";
import { formatDate, formatDateTime } from "../lib/format";
import { markRedirected, refreshCounts, shouldRedirectOnLanding } from "../lib/landing";
import { useAsync } from "../lib/useAsync";
import { NewMeetingModal } from "./ConversationsPage";

const SUMMARY_STATUS: Record<MyMeeting["summary_status"], { label: string; tone: string }> = {
  ready: { label: "Summary ready", tone: "pill pill-mint" },
  processing: { label: "Processing", tone: "pill pill-sky" },
  failed: { label: "Processing failed", tone: "pill pill-danger" },
  not_yet: { label: "No summary yet", tone: "pill" },
};

/** My Smriti (plan 14.8): what is mine to do, to decide and to know, from meetings I
 *  may see. Facts only: no scores, no rankings of people. */
export function HomePage() {
  const user = useUser();
  const navigate = useNavigate();
  const home = useAsync(() => api.getMyHome(), []);
  const prefs = useAsync(() => api.getMyPreferences(), []);
  const [error, setError] = useState<string>();
  const [recording, setRecording] = useState(false);

  // First landing only: go to the start page the user chose.
  useEffect(() => {
    if (prefs.data?.home_page === "conversations" && shouldRedirectOnLanding()) {
      markRedirected();
      navigate("/conversations", { replace: true });
    } else if (prefs.data) {
      markRedirected();
    }
  }, [prefs.data, navigate]);

  async function act(run: () => Promise<unknown>) {
    setError(undefined);
    try {
      await run();
      await home.reload();
      refreshCounts();
    } catch (err) {
      setError((err as Error).message);
    }
  }
  const actOnPoint = (run: () => Promise<ActionPoint>) => act(run);

  const data = home.data;
  return (
    <>
      <header className="page-head">
        <div>
          <h1 className="page-title">My Smriti</h1>
          <p className="page-sub">
            {(user.display_name || user.username).split(" ")[0]}, here is what is yours to do, decide and know, from
            meetings you can open. Facts from what was said, with sources.
          </p>
        </div>
        <button className="btn btn-primary" type="button" onClick={() => setRecording(true)}>
          <Mic size={17} /> Record or upload
        </button>
      </header>
      <ErrorAlert error={error} />
      <ErrorAlert error={home.error} />
      {home.loading && !data && <Loading label="Gathering your day" />}

      {data && (
        <div className="my-grid">
          <MyDay day={data.my_day} act={actOnPoint} />
          <MyBlockers blockers={data.blockers} />
          <ToConfirm items={data.to_confirm} act={act} />
          <MyMeetings meetings={data.meetings} onRecord={() => setRecording(true)} />
          <AskMyWork />
          <Commitments points={data.commitments} />
          <Preferences prefs={prefs.data} error={prefs.error} onSaved={() => void prefs.reload()} />
        </div>
      )}
      {recording && <NewMeetingModal onClose={() => setRecording(false)} />}
    </>
  );
}

function Section({ id, title, icon, count, children }: {
  id: string; title: string; icon: ReactNode; count?: number; children: ReactNode;
}) {
  return (
    <section className={`clay card my-section my-${id}`} aria-label={title}>
      <h2 className="card-title">
        {icon} {title}
        {!!count && <span className="pill pill-sun">{count}</span>}
      </h2>
      {children}
    </section>
  );
}  // prettier-ignore

function None({ children }: { children: ReactNode }) {
  return <p className="faint inbox-none">{children}</p>;
}

function PointLink({ point }: { point: PointRef }) {
  return (
    <Link to={`/conversations/${point.origin_conversation_id}`} className="my-point-link">
      {point.title}
    </Link>
  );
}

function MyDay({ day, act }: { day: MyHome["my_day"]; act: (run: () => Promise<ActionPoint>) => Promise<void> }) {
  const groups: { key: string; title: string; items: ActionPoint[]; empty: string }[] = [
    { key: "overdue", title: "Overdue", items: day.overdue, empty: "Nothing overdue." },
    { key: "today", title: `Due today (${formatDate(day.today)})`, items: day.due_today, empty: "Nothing due today." },
    { key: "week", title: `Due this week (to ${formatDate(day.week_ends)})`, items: day.due_this_week, empty: "Nothing else due this week." },
    { key: "accept", title: "Deadlines set by Smriti – waiting for you", items: day.awaiting_acceptance, empty: "No deadlines to accept." },
  ];  // prettier-ignore
  const total = groups.reduce((n, g) => n + g.items.length, 0);
  return (
    <Section id="day" title="My day" icon={<CalendarCheck size={19} />} count={total}>
      <p className="faint my-note">Only stated or accepted deadlines make something due or overdue.</p>
      {groups.map((g) => (
        <div key={g.key} className="my-group" aria-label={g.title}>
          <h3 className={`my-group-title${g.key === "overdue" && g.items.length ? " danger-text" : ""}`}>{g.title}</h3>
          {g.items.length === 0 ? (
            <None>{g.empty}</None>
          ) : (
            <div className="stack" style={{ gap: 12 }}>
              {g.items.map((p) => <ActionCard key={`${g.key}-${p.id}`} point={p} act={act} />)}
            </div>
          )}
        </div>
      ))}
    </Section>
  );
}

function BlockerRow({ b, mine }: { b: Blocker; mine: boolean }) {
  const other = b.waiting_on;
  return (
    <li className="inbox-item">
      <div className="my-item-body">
        <div className="inbox-text">
          {mine ? <PointLink point={b.point} /> : <><PointLink point={b.point} /> ({b.point.origin_conversation_title ?? "a meeting"})</>}
        </div>
        <div className="faint inbox-meta">
          {b.kind === "status" && "You marked it blocked; no blocking action point was recorded."}
          {b.kind === "dependency" && other && !other.visible && "Waits on an action point you cannot open."}
          {b.kind === "dependency" && other?.visible && other.point && (
            <>
              {mine ? "Waits on " : "Waits on your "}
              <PointLink point={other.point} />
              {other.assignees.length > 0 && <> – {other.assignees.join(", ")}</>}
              {" "}<span className={STATUS_TONE[other.point.status]}>{STATUS_LABEL[other.point.status]}</span>
            </>
          )}
          {" · since "}{formatDateTime(b.since)}
        </div>
      </div>
    </li>
  );
}  // prettier-ignore

function MyBlockers({ blockers }: { blockers: MyHome["blockers"] }) {
  return (
    <Section id="blockers" title="My blockers" icon={<CircleSlash size={19} />}
             count={blockers.blocking_me.length + blockers.waiting_on_me.length}>
      <h3 className="my-group-title">What I am waiting on</h3>
      {blockers.blocking_me.length === 0 ? <None>Nothing is blocking you.</None> : (
        <ul className="inbox-list">{blockers.blocking_me.map((b, i) => <BlockerRow key={`b${i}`} b={b} mine />)}</ul>
      )}
      <h3 className="my-group-title">Others waiting on me</h3>
      {blockers.waiting_on_me.length === 0 ? <None>Nobody is waiting on you.</None> : (
        <ul className="inbox-list">{blockers.waiting_on_me.map((b, i) => <BlockerRow key={`w${i}`} b={b} mine={false} />)}</ul>
      )}
    </Section>
  );
}  // prettier-ignore

function NoticeRow({ n, act }: { n: Notice; act: (run: () => Promise<unknown>) => Promise<void> }) {
  const meeting = n.conversation_id ? (
    <Link to={`/conversations/${n.conversation_id}`}>“{n.conversation_title ?? "your meeting"}”</Link>
  ) : "your meeting";
  if (n.kind === "deletion_pending") {
    return (
      <li className="inbox-item">
        <Trash2 size={17} />
        <div className="my-item-body">
          <div className="inbox-text">Deletion of {meeting} waits for an administrator's approval.</div>
          <div className="faint inbox-meta">Requested {formatDateTime(n.created_at)}</div>
        </div>
      </li>
    );
  }
  return (
    <li className="inbox-item">
      <ShieldAlert size={17} />
      <div className="my-item-body">
        <div className="inbox-text">
          An administrator{n.details.admin_username ? ` (${String(n.details.admin_username)})` : ""} was given
          read-only emergency access to {meeting}.
        </div>
        <div className="faint inbox-meta">
          {n.details.reason ? <>Reason: {String(n.details.reason)} · </> : null}{formatDateTime(n.created_at)}
        </div>
      </div>
      {n.notification_id && (
        <button className="btn btn-sm btn-ghost" type="button" onClick={() => act(() => api.markNotificationRead(n.notification_id!))}>
          Mark read
        </button>
      )}
    </li>
  );
}  // prettier-ignore

function ToConfirm({ items, act }: { items: MyHome["to_confirm"]; act: (run: () => Promise<unknown>) => Promise<void> }) {
  const count = items.speakers.reduce((n, s) => n + s.speaker_labels.length, 0) + items.proposals.length +
    items.approvals.length + items.notices.length;
  return (
    <Section id="confirm" title="To confirm" icon={<UserCheck size={19} />} count={count}>
      {count === 0 && <None>Nothing waits for you.</None>}
      <ul className="inbox-list">
        {items.speakers.map((s) => (
          <li key={s.conversation_id} className="inbox-item">
            <UserCheck size={17} />
            <div className="my-item-body">
              <div className="inbox-text">
                Name {s.speaker_labels.join(", ")} in <Link to={`/conversations/${s.conversation_id}`}>“{s.conversation_title}”</Link>
              </div>
              <div className="faint inbox-meta">
                {s.action_point_count} action point{s.action_point_count === 1 ? "" : "s"} wait for a confirmed name before they can be assigned.
              </div>
            </div>
          </li>
        ))}
        {items.proposals.map((p) => (
          <li key={p.id} className="inbox-item">
            <CheckCheck size={17} />
            <div className="my-item-body">
              <div className="inbox-text">
                “{p.action_point_title}”{p.assignee_name ? ` (${p.assignee_name})` : ""}: <strong>{STATUS_LABEL[p.proposed_status]}</strong>?
              </div>
              <div className="faint inbox-meta">
                Said in <Link to={`/conversations/${p.conversation_id}?seg=${p.segment_ids[0] ?? ""}`}>“{p.conversation_title ?? "a later meeting"}”</Link>: <q>{p.quote}</q>
              </div>
            </div>
            <div className="row" style={{ gap: 6 }}>
              <button className="btn btn-sm btn-primary" type="button" onClick={() => act(() => api.decideProposal(p.id, "confirm"))}>Confirm</button>
              <button className="btn btn-sm btn-ghost" type="button" onClick={() => act(() => api.decideProposal(p.id, "reject"))}>Reject</button>
            </div>
          </li>
        ))}
        {items.approvals.map((a) => (
          <li key={a.id} className="inbox-item">
            <Wrench size={17} />
            <div className="my-item-body">
              <div className="inbox-text">An agent wants to use “{a.tool_name}” for you ({a.risk}).</div>
              <div className="faint inbox-meta">{formatDateTime(a.created_at)} · <Link to="/inbox">Review in Inbox</Link></div>
            </div>
          </li>
        ))}
        {items.notices.map((n, i) => <NoticeRow key={n.notification_id ?? `n${i}`} n={n} act={act} />)}
      </ul>
    </Section>
  );
}  // prettier-ignore

function MyMeetings({ meetings, onRecord }: { meetings: MyMeeting[]; onRecord: () => void }) {
  return (
    <Section id="meetings" title="My meetings" icon={<ClipboardList size={19} />}>
      {meetings.length === 0 ? (
        <div className="stack" style={{ gap: 10 }}>
          <None>No meetings yet that you own or spoke in under a confirmed name.</None>
          <button className="btn btn-sm" type="button" onClick={onRecord}><Mic size={15} /> Record or upload a meeting</button>
        </div>
      ) : (
        <ul className="inbox-list">
          {meetings.map((m) => (
            <li key={m.id} className="inbox-item">
              <div className="my-item-body">
                <div className="inbox-text"><Link to={`/conversations/${m.id}`}>{m.title}</Link></div>
                <div className="faint inbox-meta">
                  {formatDate(m.created_at)} · {m.role === "owner" ? "You recorded it" : "You spoke in it"}
                </div>
                {m.my_action_points.length > 0 && (
                  <ul className="my-mini">
                    {m.my_action_points.map((p) => (
                      <li key={p.id}><span className={STATUS_TONE[p.status]}>{STATUS_LABEL[p.status]}</span> {p.title}</li>
                    ))}
                  </ul>
                )}
              </div>
              <span className={SUMMARY_STATUS[m.summary_status].tone}>{SUMMARY_STATUS[m.summary_status].label}</span>
            </li>
          ))}
        </ul>
      )}
      <Link to="/conversations" className="faint my-more">All meetings</Link>
    </Section>
  );
}  // prettier-ignore

function Commitments({ points }: { points: ActionPoint[] }) {
  const open = points.filter((p) => p.status !== "done" && p.status !== "dropped").length;
  return (
    <Section id="commitments" title="My commitments" icon={<History size={19} />}>
      {points.length === 0 ? <None>Nothing is assigned to you yet.</None> : (
        <>
          <p className="faint my-note">{open} open, {points.length - open} done or dropped.</p>
          <ul className="inbox-list">
            {points.map((p) => (
              <li key={p.id} className="inbox-item">
                <div className="my-item-body">
                  <div className="inbox-text">
                    <Link to={`/conversations/${p.origin_conversation_id}?seg=${p.evidence_segment_ids[0] ?? ""}`}>{p.title}</Link>
                  </div>
                  <div className="faint inbox-meta">
                    From “{p.origin_conversation_title ?? "a meeting"}” · {deadlineLabel(p.deadline).text}
                  </div>
                  {p.deadline_history.length > 1 && (
                    <details className="my-history">
                      <summary>Deadline history ({p.deadline_history.length})</summary>
                      <ul>
                        {p.deadline_history.map((d) => (
                          <li key={d.id}>{formatDateTime(d.created_at)}: {deadlineLabel(d).text}{d.active ? "" : " (replaced)"}</li>
                        ))}
                      </ul>
                    </details>
                  )}
                </div>
                <span className={STATUS_TONE[p.status]}>{STATUS_LABEL[p.status]}</span>
              </li>
            ))}
          </ul>
        </>
      )}
      <Link to="/actions" className="faint my-more">Action board</Link>
    </Section>
  );
}  // prettier-ignore

function AskMyWork() {
  const navigate = useNavigate();
  const [text, setText] = useState("");
  const [error, setError] = useState<string>();
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(undefined);
    try {
      const q = await api.askQuestion({ question: text.trim(), scope: "mine" });
      navigate(`/ask?q=${q.id}&scope=mine`);
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  }

  return (
    <Section id="ask" title="Ask about my work" icon={<MessageCircleQuestion size={19} />}>
      <p className="faint my-note">Searches only your meetings: ones you recorded, spoke in, or where your action points come from.</p>
      <form className="row" style={{ gap: 8 }} onSubmit={submit}>
        <input className="input" aria-label="Question about my work" placeholder="e.g. What did I promise the vendor?"
               value={text} onChange={(e) => setText(e.target.value)} minLength={3} maxLength={1000} />
        <button className="btn btn-primary" disabled={busy || text.trim().length < 3}><Send size={15} /> Ask</button>
      </form>
      <ErrorAlert error={error} />
    </Section>
  );
}  // prettier-ignore

function Preferences({ prefs, error, onSaved }: { prefs: MyPreferences | undefined; error: Error | undefined; onSaved: () => void }) {
  const [saveError, setSaveError] = useState<string>();
  const [saved, setSaved] = useState(false);

  async function save(change: Parameters<typeof api.saveMyPreferences>[0]) {
    setSaveError(undefined);
    setSaved(false);
    try {
      await api.saveMyPreferences(change);
      setSaved(true);
      onSaved();
    } catch (err) {
      setSaveError((err as Error).message);
    }
  }

  return (
    <Section id="prefs" title="My preferences" icon={<Settings2 size={19} />}>
      <ErrorAlert error={error} />
      <ErrorAlert error={saveError} />
      {!prefs ? <Loading label="Loading preferences" /> : (
        <div className="my-prefs-grid">
          <label className="field">
            <span className="field-label">Summary language</span>
            <select className="select" aria-label="Summary language" value={prefs.summary_language ?? ""}
                    onChange={(e) => save({ summary_language: (e.target.value || null) as MyPreferences["summary_language"] })}>
              <option value="">Organization default ({prefs.default_summary_language})</option>
              <option value="English">English</option>
              <option value="Hindi">Hindi</option>
            </select>
            <span className="faint my-hint">New summaries of meetings you record. Existing ones stay as they are.</span>
          </label>
          <label className="field">
            <span className="field-label">Notification channel</span>
            <select className="select" aria-label="Notification channel" value={prefs.notification_channel}
                    onChange={(e) => save({ notification_channel: e.target.value as MyPreferences["notification_channel"] })}>
              <option value="in_app">In the app</option>
              <option value="email">Email (coming soon)</option>
              <option value="teams">Teams (coming soon)</option>
            </select>
            {!prefs.delivery_available.includes(prefs.notification_channel) && (
              <span className="faint my-hint">Saved. Until delivery there is built, notifications stay in the app.</span>
            )}
          </label>
          <label className="field">
            <span className="field-label">Daily digest time</span>
            <input className="input" type="time" aria-label="Daily digest time" value={prefs.digest_time?.slice(0, 5) ?? ""}
                   onChange={(e) => save({ digest_time: e.target.value ? `${e.target.value}:00` : null })} />
            {!prefs.digest_available && <span className="faint my-hint">Saved for later: the digest is coming soon.</span>}
          </label>
          <label className="field">
            <span className="field-label">Start page</span>
            <select className="select" aria-label="Start page" value={prefs.home_page}
                    onChange={(e) => save({ home_page: e.target.value as MyPreferences["home_page"] })}>
              <option value="my_smriti">My Smriti</option>
              <option value="conversations">Conversations</option>
            </select>
          </label>
          <label className="field">
            <span className="field-label">Action board opens on</span>
            <select className="select" aria-label="Action board opens on" value={prefs.action_board_view}
                    onChange={(e) => save({ action_board_view: e.target.value as MyPreferences["action_board_view"] })}>
              <option value="mine">Mine</option>
              <option value="all">All I can see</option>
              <option value="meeting">By meeting</option>
            </select>
          </label>
          <div className="field">
            <span className="field-label">Theme</span>
            <ThemeToggle />
          </div>
          {saved && <p className="faint my-hint" role="status">Saved.</p>}
        </div>
      )}
    </Section>
  );
}  // prettier-ignore
