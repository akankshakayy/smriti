import { Mic2, Plus, Users, X } from "lucide-react";
import { useEffect, useState } from "react";

import { useConfirm } from "./ConfirmDialog";
import * as api from "../api/endpoints";
import type { Attendee, AttendeeInput, DirectoryUser, SuggestedUser } from "../api/types";
import { ErrorAlert } from "./ui";
import { toast, toastError } from "../lib/toast";

/** Pick Smriti users (from the directory) or type a guest's name. */
export function AttendeePicker({ onAdd, disabled }: { onAdd: (who: AttendeeInput, label: string) => void; disabled?: boolean }) {
  const [text, setText] = useState("");
  const [found, setFound] = useState<DirectoryUser[]>([]);

  async function search(q: string) {
    setText(q);
    if (q.trim().length < 2) return setFound([]);
    try {
      setFound(await api.searchUsers(q.trim()));
    } catch {
      setFound([]);
    }
  }

  function addGuest() {
    if (!text.trim()) return;
    onAdd({ display_name: text.trim() }, text.trim());
    setText("");
    setFound([]);
  }

  return (
    <div className="stack" style={{ gap: 6 }}>
      <div className="row" style={{ gap: 6 }}>
        <input className="input input-sm" aria-label="Find a colleague or type a guest's name" placeholder="Name or username"
               value={text} onChange={(e) => void search(e.target.value)} disabled={disabled}
               onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); addGuest(); } }} />
        <button className="btn btn-sm" type="button" onClick={addGuest} disabled={disabled || !text.trim()} title="Add as a guest (by name)">
          <Plus size={14} /> Guest
        </button>
      </div>
      {found.length > 0 && (
        <ul className="attendee-results">
          {found.map((u) => (
            <li key={u.id}>
              <button type="button" className="btn btn-sm btn-ghost" disabled={disabled}
                      onClick={() => { onAdd({ user_id: u.id }, u.display_name || u.username); setText(""); setFound([]); }}>
                <Plus size={13} /> {u.display_name || u.username} <span className="faint">@{u.username}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}  // prettier-ignore

/** People I usually meet (10.31): one tap adds them. Those already added are hidden. */
export function SuggestedAttendees({ exclude, onAdd, disabled }: {
  exclude: Set<string>; onAdd: (who: AttendeeInput, label: string) => void; disabled?: boolean;
}) {
  const [people, setPeople] = useState<SuggestedUser[]>([]);
  useEffect(() => {
    api.suggestedAttendees().then((r) => setPeople(Array.isArray(r) ? r : [])).catch(() => setPeople([]));
  }, []);
  const shown = people.filter((p) => !exclude.has(p.id));
  if (shown.length === 0) return null;
  return (
    <div className="row" style={{ gap: 6, flexWrap: "wrap" }} aria-label="Suggested attendees">
      <span className="faint">Suggested:</span>
      {shown.map((p) => (
        <button key={p.id} type="button" className="btn btn-sm btn-ghost" disabled={disabled}
                title={p.shared_meetings > 0
                  ? `${p.shared_meetings} recent meeting${p.shared_meetings === 1 ? "" : "s"} together`
                  : "In your workspace"}
                onClick={() => onAdd({ user_id: p.id }, p.display_name || p.username)}>
          <Plus size={13} /> {p.display_name || p.username}
        </button>
      ))}
    </div>
  );
}  // prettier-ignore

/** Who was in the meeting (plan 10.11). Only attendees can be suggested as speakers,
 *  and only those who enrolled their voice. */
export function AttendeesPanel({ conversationId, attendees, canEdit, onChange }: {
  conversationId: string; attendees: Attendee[]; canEdit: boolean; onChange: (next: Attendee[]) => void;
}) {
  const [error, setError] = useState<string>();
  const [confirmDialog, ask] = useConfirm();

  async function run(action: () => Promise<Attendee[]>) {
    setError(undefined);
    try {
      onChange(await action());
      toast("Attendees updated.");
    } catch (err) {
      setError((err as Error).message);
      toastError(err, "Couldn't update the attendees");
    }
  }

  return (
    <section className="clay card" aria-label="Attendees">
      {confirmDialog}
      <h2 className="card-title"><Users size={19} /> Attendees</h2>
      <ErrorAlert error={error} />
      {attendees.length === 0 && <p className="faint inbox-none">Nobody listed yet.</p>}
      <ul className="attendee-list">
        {attendees.map((a) => (
          <li key={a.id}>
            <span>{a.display_name}</span>
            {!a.user_id && <span className="pill">guest</span>}
            {a.enrolled && <span className="pill pill-mint" title="Enrolled their voice: can be suggested as a speaker"><Mic2 size={12} /> voice</span>}
            {canEdit && (
              <button className="btn btn-icon btn-sm btn-ghost" type="button" aria-label={`Remove ${a.display_name}`}
                      onClick={() => ask({
                        title: `Remove ${a.display_name}?`,
                        message: "They are no longer listed as an attendee; speaker matching is checked again.",
                        confirmLabel: "Remove",
                        onConfirm: () => run(() => api.removeAttendee(conversationId, a.id)),
                      })}>
                <X size={13} />
              </button>
            )}
          </li>
        ))}
      </ul>
      {canEdit && (
        <>
          <SuggestedAttendees exclude={new Set(attendees.flatMap((a) => (a.user_id ? [a.user_id] : [])))}
                              onAdd={(who) => void run(() => api.addAttendees(conversationId, [who]))} />
          <AttendeePicker onAdd={(who) => void run(() => api.addAttendees(conversationId, [who]))} />
        </>
      )}
    </section>
  );
}  // prettier-ignore
