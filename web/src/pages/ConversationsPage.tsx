import { AudioLines, CheckCircle2, Clock3, MonitorSpeaker, Plus, Sparkles, Users } from "lucide-react";
import { useMemo, useState, type FormEvent } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";

import * as api from "../api/endpoints";
import type { AttendeeInput, Conversation, MeetingType } from "../api/types";
import { AttendeePicker, SuggestedAttendees } from "../components/AttendeesPanel";
import { useUser } from "../auth/AuthContext";
import { Freshness } from "../components/Freshness";
import { Empty, ErrorAlert, Loading, Modal, StatusPill } from "../components/ui";
import { formatDate, greeting } from "../lib/format";
import { displayStatus, hasText, MEETING_LABEL, pipelineStatus, type PipelineStatus } from "../lib/status";
import { useAsync, useInterval } from "../lib/useAsync";
import { usePageTitle } from "../lib/title";
import { MeetingsArt } from "../components/Art";
import { SummarizeRecentButton } from "../components/SummarizeAgain";

// "transcribed": has text to read; "transcribing": the worker is still on it (its jobs say running).
type Filter = "all" | MeetingType | "transcribed" | "transcribing";

const FILTERS: { key: Filter; label: string }[] = [
  { key: "all", label: "All" },
  { key: "online", label: "Online" },
  { key: "in_room", label: "In-room" },
  { key: "transcribed", label: "Transcribed" },
  { key: "transcribing", label: "In progress" },
];

function matches(c: Conversation, filter: Filter): boolean {
  if (filter === "all") return true;
  if (filter === "online" || filter === "in_room") return c.meeting_type === filter;
  const status = pipelineStatus(c);
  return filter === "transcribed" ? hasText(status) : c.pipeline_state === "running";
}

export function ConversationsPage() {
  usePageTitle("Meetings");
  const user = useUser();
  const { data, error, loading, reload } = useAsync(api.listConversations, []);
  const [filter, setFilter] = useState<Filter>("all");
  const [creating, setCreating] = useState(false);
  // e.g. "“Weekly sync” was deleted." after deleting a meeting.
  const notice = (useLocation().state as { notice?: string } | null)?.notice;

  const conversations = useMemo(() => data ?? [], [data]);
  const counts = useMemo(() => {
    const by = (s: PipelineStatus) => conversations.filter((c) => pipelineStatus(c) === s).length;
    return {
      total: conversations.length,
      transcribed: conversations.filter((c) => hasText(pipelineStatus(c))).length,
      transcribing: conversations.filter((c) => c.pipeline_state === "running").length,
      awaiting: by("awaiting_audio"),
    };
  }, [conversations]);
  const shown = conversations.filter((c) => matches(c, filter));

  // Keep in-progress cards live; failed or finished ones don't change on their own.
  useInterval(() => void reload(), 8000, counts.transcribing > 0);

  return (
    <>
      <header className="page-head">
        <div>
          <h1 className="page-title">
            {greeting()}, {(user.display_name || user.username).split(" ")[0]}
          </h1>
          <p className="page-sub">Here's what your meetings remember.</p>
        </div>
        <div className="spacer" />
        <SummarizeRecentButton />
        <button className="btn btn-primary" onClick={() => setCreating(true)}>
          <Plus size={18} /> New meeting
        </button>
      </header>

      <section className="stats" aria-label="Overview">
        <Stat i={0} tone="" icon={<AudioLines size={22} />} value={counts.total} label="Meetings" />
        <Stat i={1} tone="orb-mint" icon={<CheckCircle2 size={22} />} value={counts.transcribed} label="Transcribed" />
        <Stat i={2} tone="orb-sky" icon={<Sparkles size={22} />} value={counts.transcribing} label="In progress" />
        <Stat i={3} tone="orb-sun" icon={<Clock3 size={22} />} value={counts.awaiting} label="Awaiting audio" />
      </section>

      <div className="toolbar">
        <div className="chips clay-sunken" role="tablist" aria-label="Filter meetings">
          {FILTERS.map((f) => (
            <button
              key={f.key}
              role="tab"
              aria-selected={filter === f.key}
              className={`chip ${filter === f.key ? "active" : ""}`}
              onClick={() => setFilter(f.key)}
            >
              {f.label}
            </button>
          ))}
        </div>
      </div>

      {notice && (
        <div className="alert alert-info" role="status" style={{ marginBottom: 16 }}>
          <CheckCircle2 size={18} /> {notice}
        </div>
      )}
      <ErrorAlert error={error} />
      {loading && !data ? (
        <Loading label="Loading meetings" />
      ) : shown.length === 0 ? (
        <div className="clay">
          <Empty art={<MeetingsArt />} title={conversations.length ? "Nothing matches this filter" : "No meetings yet"}>
            {conversations.length
              ? "Try another filter."
              : "Record a meeting with the desktop app, or create one here and upload its audio."}
          </Empty>
        </div>
      ) : (
        <div className="grid-cards">
          {shown.map((c, i) => (
            <MeetingCard key={c.id} conversation={c} index={i} mine={c.owner_id === user.id} />
          ))}
        </div>
      )}

      {creating && <NewMeetingModal onClose={() => setCreating(false)} />}
    </>
  );
}

function Stat({ i, tone, icon, value, label }: { i: number; tone: string; icon: React.ReactNode; value: number; label: string }) {
  return (
    <div className="stat clay rise" style={{ "--i": i } as React.CSSProperties}>
      <div className={`orb ${tone}`}>{icon}</div>
      <div>
        <div className="stat-value">{value}</div>
        <div className="stat-label">{label}</div>
      </div>
    </div>
  );
}

function MeetingCard({ conversation: c, index, mine }: { conversation: Conversation; index: number; mine: boolean }) {
  const online = c.meeting_type === "online";
  return (
    <Link
      to={`/conversations/${c.id}`}
      className="meeting-card clay rise"
      style={{ "--i": Math.min(index, 12) } as React.CSSProperties}
    >
      <div className="row" style={{ alignItems: "flex-start" }}>
        <div className="orb">
          {online ? <MonitorSpeaker size={22} /> : <Users size={22} />}
        </div>
        <div className="spacer" />
        <StatusPill status={displayStatus(pipelineStatus(c), c.pipeline_state)} />
      </div>
      <div className="meeting-card-title">{c.title}</div>
      <div className="meeting-card-foot">
        <span>{MEETING_LABEL[c.meeting_type]}</span>
        <span className="faint">•</span>
        <span>{formatDate(c.created_at)}</span>
        <div className="spacer" />
        <Freshness at={c.processed_at} />
        {!mine && <span className="pill">Shared</span>}
      </div>
    </Link>
  );
}

export function NewMeetingModal({ onClose }: { onClose: () => void }) {
  const navigate = useNavigate();
  const [title, setTitle] = useState("");
  const [type, setType] = useState<MeetingType>("online");
  const [error, setError] = useState<string>();
  const [busy, setBusy] = useState(false);
  // Who is in the meeting (plan 10.11): only attendees can be suggested as speakers.
  const [attendees, setAttendees] = useState<{ who: AttendeeInput; label: string }[]>([]);
  const addAttendee = (who: AttendeeInput, label: string) =>
    setAttendees((prev) =>
      prev.some((p) => p.who.user_id && p.who.user_id === who.user_id) ? prev : [...prev, { who, label }],
    );

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    try {
      const created = await api.createConversation(title.trim(), type, attendees.map((a) => a.who));
      navigate(`/conversations/${created.id}`);
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  }

  return (
    <Modal title="New meeting" onClose={onClose}>
      <form className="stack" onSubmit={submit}>
        <label className="field">
          <span className="field-label">Title</span>
          <input
            className="input"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            placeholder="e.g. Weekly product sync"
            maxLength={300}
            required
            autoFocus
          />
        </label>
        <div className="field">
          <span className="field-label">Where did it happen?</span>
          <div className="type-picker">
            <TypeOption
              selected={type === "online"}
              onSelect={() => setType("online")}
              icon={<MonitorSpeaker size={20} />}
              tone=""
              title="Online"
              text="Two tracks: your microphone and the system audio."
            />
            <TypeOption
              selected={type === "in_room"}
              onSelect={() => setType("in_room")}
              icon={<Users size={20} />}
              tone=""
              title="In the room"
              text="One microphone track for everyone present."
            />
          </div>
        </div>
        <div className="field">
          <span className="field-label">Who is in it? (you are added)</span>
          {attendees.length > 0 && (
            <ul className="attendee-list">
              {attendees.map((a, i) => (
                <li key={`${a.label}-${i}`}>
                  <span>{a.label}</span>
                  {!a.who.user_id && <span className="pill">guest</span>}
                  <button className="btn btn-icon btn-sm btn-ghost" type="button" aria-label={`Remove ${a.label}`}
                          onClick={() => setAttendees((prev) => prev.filter((_, j) => j !== i))}>×</button>
                </li>
              ))}
            </ul>
          )}
          <SuggestedAttendees exclude={new Set(attendees.flatMap((a) => (a.who.user_id ? [a.who.user_id] : [])))}
                              onAdd={addAttendee} />
          <AttendeePicker onAdd={addAttendee} />
        </div>
        <ErrorAlert error={error} />
        <div className="row" style={{ justifyContent: "flex-end", marginTop: 4 }}>
          <button type="button" className="btn btn-ghost" onClick={onClose}>
            Cancel
          </button>
          <button className="btn btn-primary" disabled={busy || !title.trim()}>
            Create and add audio
          </button>
        </div>
      </form>
    </Modal>
  );
}

function TypeOption(props: {
  selected: boolean;
  onSelect: () => void;
  icon: React.ReactNode;
  tone: string;
  title: string;
  text: string;
}) {
  return (
    <button type="button" className="type-option" aria-pressed={props.selected} onClick={props.onSelect}>
      <div className={`orb ${props.tone}`} style={{ width: 40, height: 40, borderRadius: 14 }}>
        {props.icon}
      </div>
      <div style={{ fontWeight: 850 }}>{props.title}</div>
      <div className="muted" style={{ fontSize: 13, fontWeight: 650 }}>
        {props.text}
      </div>
    </button>
  );
}
