import { Check, GitMerge, HelpCircle, Pencil, Sparkles, UserRound, X } from "lucide-react";
import { useState } from "react";

import * as api from "../api/endpoints";
import type { EditorSpeaker, SpeakerEditorView } from "../api/types";
import { ErrorAlert } from "./ui";

const STATE: Record<EditorSpeaker["state"], { label: string; tone: string }> = {
  confirmed: { label: "Confirmed", tone: "pill pill-mint" },
  unknown: { label: "Unknown", tone: "pill" },
  unconfirmed: { label: "Not named yet", tone: "pill pill-sun" },
  me: { label: "Recorded by", tone: "pill pill-violet" },
};

/** Who each speaker is (plans 10.13, 10.14): names confirmed by people, Smriti's
 *  suggestion with its score (attendees who enrolled their voice, never a guess),
 *  and the editor: rename, accept or reject, merge, mark unknown. Every change makes
 *  a corrected version; the recognized lines stay as they were. */
export function SpeakerEditor({
  conversationId,
  view,
  canEdit,
  onChange,
  ownerName,
}: {
  conversationId: string;
  view: SpeakerEditorView;
  canEdit: boolean;
  onChange: (next: SpeakerEditorView) => void;
  ownerName: string;
}) {
  const [error, setError] = useState<string>();
  const [busy, setBusy] = useState(false);

  async function run(action: () => Promise<SpeakerEditorView>) {
    setError(undefined);
    setBusy(true);
    try {
      onChange(await action());
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  if (!view.speakers.length) {
    return <p className="faint inbox-none">Speakers appear here once the meeting has been processed.</p>;
  }
  return (
    <div className="speaker-editor">
      <ErrorAlert error={error} />
      <ul className="inbox-list">
        {view.speakers.map((s) => (
          <SpeakerRow key={s.label} s={s} view={view} canEdit={canEdit} busy={busy} ownerName={ownerName}
                      run={run} conversationId={conversationId} />
        ))}
      </ul>
      <p className="faint my-hint" style={{ marginTop: 10 }}>
        Suggestions come only from attendees who chose to enroll their voice, and only above the
        match threshold. A suggestion never assigns anything until a person confirms it.
      </p>
    </div>
  );
}

function SpeakerRow({ s, view, canEdit, busy, ownerName, run, conversationId }: {
  s: EditorSpeaker; view: SpeakerEditorView; canEdit: boolean; busy: boolean; ownerName: string;
  run: (action: () => Promise<SpeakerEditorView>) => Promise<void>; conversationId: string;
}) {
  const [renaming, setRenaming] = useState(false);
  const [name, setName] = useState("");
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
        <div className="faint inbox-meta">{s.lines} line{s.lines === 1 ? "" : "s"} · {Math.round(s.seconds)} s of speech</div>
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
          </div>
        )}
      </div>
    </li>
  );
}  // prettier-ignore
