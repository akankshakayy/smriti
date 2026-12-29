/** Confirm speakers (plan 10.74): after a meeting, one speaker at a time: hear a short
 *  clip, then tap who it is. Every answer is a normal speaker edit; confirming someone
 *  who enrolled also improves their voiceprint, so nobody has to record again. */
import { useEffect, useRef, useState } from "react";
import { Check, CircleCheck, Pause, Play, RefreshCw, SkipForward } from "lucide-react";

import { clipUrl } from "../api/answerKey";
import * as api from "../api/endpoints";
import type { DirectoryUser, EditorSpeaker, SpeakerClips, SpeakerEditorView, SuggestedUser } from "../api/types";
import { toast, toastError } from "../lib/toast";

type Person = { user_id: string; name: string };

/** People to tap: this meeting's attendees, then the people I usually meet. */
export function peopleToTap(view: SpeakerEditorView, usual: SuggestedUser[]): Person[] {
  const out: Person[] = [];
  const add = (user_id: string | null, name: string) => {
    if (user_id && !out.some((p) => p.user_id === user_id)) out.push({ user_id, name });
  };
  view.attendees.forEach((a) => add(a.user_id, a.display_name));
  usual.forEach((u) => add(u.id, u.display_name || u.username));
  return out;
}

export function ConfirmSpeakers({ conversationId, view, onChange, onReidentify }: {
  conversationId: string; view: SpeakerEditorView; onChange: (next: SpeakerEditorView) => void; onReidentify?: () => void;
}) {
  const [clips, setClips] = useState<SpeakerClips>({});
  const [usual, setUsual] = useState<SuggestedUser[]>([]);
  const [skipped, setSkipped] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [people, setPeople] = useState("");
  const waiting = view.speakers.filter((s) => s.state === "unconfirmed").sort((a, b) => b.seconds - a.seconds);
  const labels = waiting.map((s) => s.label).join("|");

  useEffect(() => {
    let live = true;
    if (labels) api.getSpeakerClips(conversationId).then((c) => live && setClips(c ?? {})).catch(() => undefined);
    return () => { live = false; };
  }, [conversationId, labels]);
  useEffect(() => {
    api.suggestedAttendees().then((r) => setUsual(Array.isArray(r) ? r : [])).catch(() => setUsual([]));
  }, []);

  const mixed = view.speakers.filter((s) => s.state === "mixed");
  const total = view.speakers.filter((s) => s.state !== "me").length;
  const current = waiting.find((s) => !skipped.includes(s.label));
  if (!waiting.length && !mixed.length) return null;

  async function answer(action: () => Promise<SpeakerEditorView>, said: string) {
    setBusy(true);
    try {
      onChange(await action());
      toast(said);
    } catch (err) {
      toastError(err, "Couldn't save that");
    } finally {
      setBusy(false);
    }
  }

  // Each mixed speaker is at least two people; the person can say how many spoke.
  const atLeast = Math.max(view.speakers.length + mixed.length, view.expected_speakers ?? 0);
  async function separateAgain() {
    setBusy(true);
    try {
      await api.reidentifySpeakers(conversationId, Number(people) || atLeast);
      onReidentify?.();
      toast("Separating the speakers again. The names you confirmed stay.");
    } catch (err) {
      toastError(err, "Couldn't separate the speakers again");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="confirm-speakers" aria-label="Confirm speakers">
      <h3 className="card-title">Who is speaking?</h3>
      {current ? (
        <>
          <p className="muted">
            {total - waiting.length} of {total} speakers done. Your answers also teach Smriti the voices of people who enrolled.
          </p>
          <SpeakerQuestion key={current.label} conversationId={conversationId} speaker={current} view={view} busy={busy}
                           clips={clips[current.label] ?? []} people={peopleToTap(view, usual)} answer={answer}
                           onSkip={() => setSkipped([...skipped, current.label])} />
        </>
      ) : waiting.length > 0 ? (
        <p className="muted">
          {waiting.length} skipped.{" "}
          <button className="btn btn-sm btn-ghost" type="button" onClick={() => setSkipped([])}>Go through them again</button>
        </p>
      ) : (
        <p><CircleCheck size={16} aria-hidden /> Every speaker has an answer.</p>
      )}
      {mixed.length > 0 && (
        <div className="row wrap confirm-mixed">
          <span>{mixed.length === 1 ? "1 speaker is" : `${mixed.length} speakers are`} two people mixed.</span>
          <label className="row" style={{ gap: 6 }}>
            People who spoke
            <input className="input input-sm" type="number" min={2} max={30} style={{ width: 76 }} placeholder={String(atLeast)}
                   value={people} onChange={(e) => setPeople(e.target.value)} />
          </label>
          <button className="btn btn-sm" type="button" disabled={busy} onClick={() => void separateAgain()}>
            <RefreshCw size={14} aria-hidden /> Separate them again
          </button>
        </div>
      )}
    </section>
  );
}  // prettier-ignore

function SpeakerQuestion({ conversationId, speaker: s, view, clips, people, busy, answer, onSkip }: {
  conversationId: string; speaker: EditorSpeaker; view: SpeakerEditorView; clips: SpeakerClips[string]; people: Person[];
  busy: boolean; answer: (action: () => Promise<SpeakerEditorView>, said: string) => Promise<void>; onSkip: () => void;
}) {
  const [find, setFind] = useState("");
  const [found, setFound] = useState<DirectoryUser[]>([]);
  const others = view.speakers.filter((o) => o.label !== s.label && o.state !== "me" && o.state !== "mixed" && o.source === s.source);

  async function search(q: string) {
    setFind(q);
    if (q.trim().length < 2) return setFound([]);
    setFound(await api.searchUsers(q.trim()).catch(() => []));
  }
  const name = (p: Person) =>
    void answer(
      () => p.user_id === s.suggestion?.user_id
        ? api.decideSpeakerSuggestion(conversationId, s.label, "accept")
        : api.renameSpeaker(conversationId, s.label, { user_id: p.user_id }),
      `${s.label} is ${p.name}.`,
    );  // prettier-ignore

  return (
    <div className="confirm-one" role="group" aria-label={s.label}>
      <div className="row wrap">
        <strong>{s.label}</strong>
        <span className="muted">speaks {Math.round(s.seconds)} s</span>
        <ClipButtons conversationId={conversationId} label={s.label} clips={clips} />
      </div>
      <div className="row wrap confirm-names">
        {s.suggestion && (
          <button className="btn btn-primary" type="button" disabled={busy}
                  onClick={() => name({ user_id: s.suggestion!.user_id, name: s.suggestion!.name })}>
            <Check size={16} aria-hidden /> It's {s.suggestion.name}
          </button>
        )}
        {people.filter((p) => p.user_id !== s.suggestion?.user_id).map((p) => (
          <button key={p.user_id} className="btn" type="button" disabled={busy} onClick={() => name(p)}>{p.name}</button>
        ))}
      </div>
      <input className="input input-sm" aria-label={`Find someone else for ${s.label}`} placeholder="Someone else: type a name"
             value={find} onChange={(e) => void search(e.target.value)} />
      {found.length > 0 && (
        <div className="row wrap confirm-names">
          {found.map((u) => (
            <button key={u.id} className="btn" type="button" disabled={busy}
                    onClick={() => name({ user_id: u.id, name: u.display_name || u.username })}>
              {u.display_name || u.username} <span className="faint">@{u.username}</span>
            </button>
          ))}
        </div>
      )}
      <div className="row wrap confirm-names">
        <button className="btn btn-ghost" type="button" disabled={busy}
                onClick={() => void answer(() => api.markSpeakerNotEnrolled(conversationId, s.label, find.trim() || null), `${s.label} is a guest.`)}>
          Guest{find.trim() ? `: ${find.trim()}` : ""}
        </button>
        <button className="btn btn-ghost" type="button" disabled={busy}
                onClick={() => void answer(() => api.markSpeakerMixed(conversationId, s.label), `${s.label} is two people mixed.`)}>
          Two people mixed
        </button>
        {others.length > 0 && (
          <select className="select" aria-label={`${s.label} is the same person as`} value="" disabled={busy}
                  onChange={(e) => { const into = e.target.value; if (into) void answer(() => api.mergeSpeaker(conversationId, s.label, into), `${s.label} joined ${into}.`); }}>
            <option value="">Same person as…</option>
            {others.map((o) => <option key={o.label} value={o.label}>{o.name ? `${o.name} (${o.label})` : o.label}</option>)}
          </select>
        )}
        <button className="btn btn-ghost" type="button" disabled={busy} onClick={onSkip}>
          <SkipForward size={16} aria-hidden /> Skip
        </button>
      </div>
    </div>
  );
}  // prettier-ignore

function ClipButtons({ conversationId, label, clips }: { conversationId: string; label: string; clips: SpeakerClips[string] }) {
  const audio = useRef<HTMLAudioElement | null>(null);
  const url = useRef<string | null>(null);
  const [playing, setPlaying] = useState<number | null>(null);
  useEffect(() => () => {
    audio.current?.pause();
    if (url.current) URL.revokeObjectURL(url.current);
  }, []);

  async function play(i: number) {
    audio.current?.pause();
    if (playing === i) return setPlaying(null);
    try {
      const c = clips[i];
      const next = await clipUrl(conversationId, c.source, c.start_ms, c.end_ms);
      if (url.current) URL.revokeObjectURL(url.current);
      url.current = next;
      audio.current ??= new Audio();
      audio.current.src = next;
      audio.current.onended = () => setPlaying(null);
      setPlaying(i);
      await audio.current.play();
    } catch (err) {
      setPlaying(null);
      toastError(err, "Couldn't play that clip");
    }
  }
  if (!clips.length) return <span className="faint">No clear clip</span>;
  return (
    <>
      {clips.map((_, i) => (
        <button key={i} className={`btn${i ? " btn-ghost" : ""}`} type="button" onClick={() => void play(i)}
                aria-label={`${playing === i ? "Stop" : "Play"} clip ${i + 1} of ${label}`}>
          {playing === i ? <Pause size={16} aria-hidden /> : <Play size={16} aria-hidden />} {i ? `Clip ${i + 1}` : "Listen"}
        </button>
      ))}
    </>
  );
}  // prettier-ignore
