import { Check, GitMerge, HelpCircle, Pencil, RefreshCw, Scissors, Sparkles, UserRound, UserX, Users, X } from "lucide-react";
import { useState } from "react";

import * as api from "../api/endpoints";
import type { EditorSpeaker, Segment, SpeakerEditorView } from "../api/types";
import { ErrorAlert } from "./ui";
import { toast, toastError } from "../lib/toast";

const STATE: Record<EditorSpeaker["state"], { label: string; tone: string }> = {
  confirmed: { label: "Confirmed", tone: "pill pill-mint" },
  unknown: { label: "Unknown", tone: "pill" },
  not_enrolled: { label: "Not enrolled", tone: "pill pill-sky" },
  mixed: { label: "Two people mixed", tone: "pill pill-sun" },
  unconfirmed: { label: "Not named yet", tone: "pill pill-sun" },
  me: { label: "Recorded by", tone: "pill pill-violet" },
};

/** Who each speaker is (plans 10.13, 10.14): names confirmed by people, Smriti's
 *  suggestion with its score (attendees who enrolled their voice, never a guess),
 *  and the editor: rename, accept or reject, merge, mark unknown, or mark a person who
 *  has no voiceprint as "Not enrolled" (10.43; a name for this meeting only, 10.47,
 *  never linked to a voice). Every change makes
 *  a corrected version; the recognized lines stay as they were. */
export function SpeakerEditor({
  conversationId,
  view,
  canEdit,
  onChange,
  ownerName,
  lines = [],
  onReidentify,
}: {
  conversationId: string;
  view: SpeakerEditorView;
  canEdit: boolean;
  onChange: (next: SpeakerEditorView) => void;
  ownerName: string;
  /** The current transcript lines (to choose lines when splitting a speaker). */
  lines?: Segment[];
  /** Called once Re-identify speakers is queued (the page then follows its progress). */
  onReidentify?: () => void;
}) {
  const [error, setError] = useState<string>();
  const [busy, setBusy] = useState(false);
  const [expected, setExpected] = useState(view.expected_speakers ? String(view.expected_speakers) : "");
  const [queued, setQueued] = useState<number>();

  async function run(action: () => Promise<SpeakerEditorView>) {
    setError(undefined);
    setBusy(true);
    try {
      onChange(await action());
      toast("Speakers updated.");
    } catch (err) {
      setError((err as Error).message);
      toastError(err, "Couldn't update the speakers");
    } finally {
      setBusy(false);
    }
  }

  async function reidentify() {
    const n = Number(expected || view.speakers_hint || 0);
    if (!n) return;
    setError(undefined);
    setBusy(true);
    try {
      await api.reidentifySpeakers(conversationId, n);
      setQueued(n);
      onReidentify?.();
      toast(`Re-identifying speakers (target ${n}).`);
    } catch (err) {
      setError((err as Error).message);
      toastError(err, "Couldn't re-identify the speakers");
    } finally {
      setBusy(false);
    }
  }

  const count = canEdit && (
    <div className="row speaker-count" style={{ gap: 8, flexWrap: "wrap", marginBottom: 12 }}>
      <label className="row" style={{ gap: 6, fontSize: 13, fontWeight: 700 }}>
        <Users size={14} /> Number of speakers
        <input className="input input-sm" type="number" min={1} max={30} style={{ width: 70 }} aria-label="Number of speakers"
               placeholder={view.speakers_hint ? String(view.speakers_hint) : "?"} value={expected} onChange={(e) => setExpected(e.target.value)} />
      </label>
      <button className="btn btn-sm btn-ghost" type="button" disabled={busy}
              onClick={() => run(() => api.setExpectedSpeakers(conversationId, expected ? Number(expected) : null))}>Save</button>
      {view.has_transcript && (
        <button className="btn btn-sm" type="button" disabled={busy || !(expected || view.speakers_hint)} onClick={() => void reidentify()}>
          <RefreshCw size={13} /> Re-identify speakers
        </button>
      )}
      <span className="faint my-hint">
        A target, not a limit: more voices are kept if heard. Re-identify labels the speakers again (no new transcript); speakers
        you named, marked not enrolled or moved lines to are kept as they are.
      </span>
      {queued && <span className="faint my-hint" role="status">Re-identifying speakers (target {queued})… this page updates when it is done.</span>}
    </div>
  );

  if (!view.speakers.length) {
    return (
      <>
        {count}
        <p className="faint inbox-none">Speakers appear here once the meeting has been processed.</p>
      </>
    );
  }
  return (
    <div className="speaker-editor">
      <ErrorAlert error={error} />
      {count}
      <ul className="inbox-list">
        {view.speakers.map((s) => (
          <SpeakerRow key={s.label} s={s} view={view} canEdit={canEdit} busy={busy} ownerName={ownerName}
                      run={run} conversationId={conversationId} lines={lines.filter((l) => l.speaker_label === s.label)} />
        ))}
      </ul>
      <p className="faint my-hint" style={{ marginTop: 10 }}>
        Suggestions come only from attendees who chose to enroll their voice, and only when the
        match is clear: enough clear speech, above the threshold, well ahead of anyone else, and
        the same voice throughout. Otherwise the speaker stays unknown, with the reason. A
        suggestion never assigns anything until a person confirms it.
      </p>
    </div>
  );
}

function SpeakerRow({ s, view, canEdit, busy, ownerName, run, conversationId, lines }: {
  s: EditorSpeaker; view: SpeakerEditorView; canEdit: boolean; busy: boolean; ownerName: string;
  run: (action: () => Promise<SpeakerEditorView>) => Promise<void>; conversationId: string; lines: Segment[];
}) {
  const [splitting, setSplitting] = useState(false);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [renaming, setRenaming] = useState(false);
  const [guest, setGuest] = useState(false);
  const [name, setName] = useState("");
  const [guestName, setGuestName] = useState("");
  const [into, setInto] = useState("");
  const others = view.speakers.filter((o) => o.label !== s.label && o.state !== "me" && o.source === s.source);
  const people = view.attendees.filter((a) => a.user_id);

  function saveName() {
    const picked = people.find((a) => a.display_name === name.trim());
    setRenaming(false);
    void run(() => api.renameSpeaker(conversationId, s.label,
      picked?.user_id ? { user_id: picked.user_id } : { display_name: name.trim() }));
  }

  return (
    <li className="inbox-item speaker-row" aria-label={s.label}>
      <UserRound size={17} />
      <div className="my-item-body">
        <div className="inbox-text">
          {s.label}
          {s.state === "me" ? <> · <strong>{ownerName}</strong></> : s.name ? <> · <strong>{s.name}</strong></> : null}
          {" "}<span className={STATE[s.state].tone}>{s.state === "me" ? "The person recording" : STATE[s.state].label}</span>
        </div>
        <div className="faint inbox-meta">
          {s.lines} line{s.lines === 1 ? "" : "s"} · {Math.round(s.seconds)} s of speech
          {s.state === "confirmed" && s.enrolled === true && " · voice enrolled"}
          {s.state === "confirmed" && s.enrolled === false && " · no voiceprint"}
          {s.state === "not_enrolled" && " · named for this meeting only, no voiceprint"}
        </div>
        {s.suggestion && (
          <div className="speaker-suggestion">
            <Sparkles size={14} /> Sounds like <strong>{s.suggestion.name}</strong>{" "}
            <span className="faint">(match {Math.round(s.suggestion.score * 100)}%, needs {Math.round(s.suggestion.threshold * 100)}%)</span>
            {canEdit && (
              <span className="row" style={{ gap: 6 }}>
                <button className="btn btn-sm btn-primary" type="button" disabled={busy}
                        onClick={() => run(() => api.decideSpeakerSuggestion(conversationId, s.label, "accept"))}>
                  <Check size={14} /> It's {s.suggestion.name}
                </button>
                <button className="btn btn-sm btn-ghost" type="button" disabled={busy}
                        onClick={() => run(() => api.decideSpeakerSuggestion(conversationId, s.label, "reject"))}>
                  <X size={14} /> Not them
                </button>
              </span>
            )}
          </div>
        )}
        {!s.suggestion && s.match?.outcome === "unknown" && s.match.message && (
          <div className="faint inbox-meta speaker-match-reason">
            <HelpCircle size={13} /> {s.match.message}
            {s.match.score !== null && (
              <> (best match {Math.round(s.match.score * 100)}%
                {s.match.second_score !== null && <>, next {Math.round(s.match.second_score * 100)}%</>}
                {s.match.threshold !== null && <>, needs {Math.round(s.match.threshold * 100)}%</>})</>
            )}
            {" · "}{Math.round(s.match.clean_seconds)} s of clear speech
          </div>
        )}
        {s.invite_suggested && (
          <div className="faint inbox-meta">
            <UserX size={13} /> Named in {s.named_meetings} meetings without a voiceprint.
            {canEdit && (
              <button className="btn btn-sm btn-ghost" type="button" disabled={busy}
                      onClick={() => void api.suggestEnrollInvite(conversationId, s.label).then(
                        (r) => toast(r.already ? "Your admins were already told." : "Your admins were asked to invite them."),
                        (err) => toastError(err, "Couldn't send the suggestion"))}>
                Suggest inviting them to enroll
              </button>
            )}
          </div>
        )}
        {s.merge_with.length > 0 && s.state !== "me" && (
          <div className="faint inbox-meta">
            <GitMerge size={13} /> Probably the same person as {s.merge_with.join(", ")}: consider merging.
          </div>
        )}
        {canEdit && s.state !== "me" && (
          <div className="row speaker-tools">
            {renaming ? (
              <>
                <input className="input input-sm" list={`attendees-${s.label}`} aria-label={`Name for ${s.label}`}
                       placeholder="Attendee or name" value={name} onChange={(e) => setName(e.target.value)} autoFocus />
                <datalist id={`attendees-${s.label}`}>
                  {view.attendees.map((a) => <option key={a.id} value={a.display_name} />)}
                </datalist>
                <button className="btn btn-sm" type="button" disabled={busy || !name.trim()} onClick={saveName}>Save</button>
                <button className="btn btn-sm btn-ghost" type="button" onClick={() => setRenaming(false)}>Cancel</button>
              </>
            ) : (
              <button className="btn btn-sm btn-ghost" type="button" onClick={() => { setName(s.name ?? ""); setRenaming(true); }}>
                <Pencil size={13} /> {s.name ? "Rename" : "Name"}
              </button>
            )}
            {others.length > 0 && (
              <>
                <select className="select select-sm" aria-label={`Merge ${s.label} into`} value={into} onChange={(e) => setInto(e.target.value)}>
                  <option value="">Merge into…</option>
                  {others.map((o) => <option key={o.label} value={o.label}>{o.label}{o.name ? ` (${o.name})` : ""}</option>)}
                </select>
                <button className="btn btn-sm btn-ghost" type="button" disabled={busy || !into}
                        onClick={() => { const target = into; setInto(""); void run(() => api.mergeSpeaker(conversationId, s.label, target)); }}>
                  <GitMerge size={13} /> Merge
                </button>
              </>
            )}
            {s.state !== "unknown" && (
              <button className="btn btn-sm btn-ghost" type="button" disabled={busy}
                      onClick={() => run(() => api.markSpeakerUnknown(conversationId, s.label))}>
                <HelpCircle size={13} /> Unknown
              </button>
            )}
            {guest ? (
              <>
                <input className="input input-sm" aria-label={`Name for ${s.label} in this meeting only`}
                       placeholder="Name, this meeting only (optional)" value={guestName}
                       onChange={(e) => setGuestName(e.target.value)} autoFocus />
                <button className="btn btn-sm" type="button" disabled={busy}
                        onClick={() => { setGuest(false); void run(() => api.markSpeakerNotEnrolled(conversationId, s.label, guestName.trim() || null)); }}>
                  Save as not enrolled
                </button>
                <button className="btn btn-sm btn-ghost" type="button" onClick={() => setGuest(false)}>Cancel</button>
              </>
            ) : (
              <button className="btn btn-sm btn-ghost" type="button" disabled={busy}
                      title="Someone who has not enrolled their voice. No voiceprint is made."
                      onClick={() => { setGuestName(s.state === "not_enrolled" ? s.name ?? "" : ""); setGuest(true); }}>
                <UserX size={13} /> {s.state === "not_enrolled" ? "Not enrolled: edit" : "Not enrolled"}
              </button>
            )}
            {lines.length > 1 && (
              <button className="btn btn-sm btn-ghost" type="button" disabled={busy} onClick={() => { setPicked(new Set()); setSplitting(!splitting); }}>
                <Scissors size={13} /> Split
              </button>
            )}
          </div>
        )}
        {splitting && (
          <div className="speaker-split" aria-label={`Split ${s.label}`}>
            <p className="faint my-hint">Tick the lines spoken by someone else: they become a new speaker.</p>
            <ul className="split-lines">
              {lines.map((l) => (
                <li key={l.id}>
                  <label className="row" style={{ gap: 6 }}>
                    <input type="checkbox" checked={picked.has(l.id)} aria-label={`Line at ${Math.floor(l.start_ms / 60000)}:${String(Math.floor((l.start_ms % 60000) / 1000)).padStart(2, "0")}`}
                           onChange={(e) => { const next = new Set(picked); if (e.target.checked) next.add(l.id); else next.delete(l.id); setPicked(next); }} />
                    <span className="faint">{Math.floor(l.start_ms / 60000)}:{String(Math.floor((l.start_ms % 60000) / 1000)).padStart(2, "0")}</span>
                    <span>{l.text.length > 90 ? `${l.text.slice(0, 90)}…` : l.text}</span>
                  </label>
                </li>
              ))}
            </ul>
            <button className="btn btn-sm btn-primary" type="button" disabled={busy || picked.size === 0 || picked.size === lines.length}
                    onClick={() => { const ids = [...picked]; setSplitting(false); void run(() => api.splitSpeaker(conversationId, s.label, ids)); }}>
              <Scissors size={13} /> Make {picked.size || "the ticked"} line{picked.size === 1 ? "" : "s"} a new speaker
            </button>
          </div>
        )}
      </div>
    </li>
  );
}  // prettier-ignore
