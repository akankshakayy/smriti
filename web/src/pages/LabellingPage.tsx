/** Labelling mode (plans 10.54-10.57): who spoke each line, line by line, on phone and
 *  laptop. Any number of speakers; guests are numbered for this meeting only. Every
 *  save is a new version of the meeting's answer key (autosaved). */
import { Fragment, useCallback, useEffect, useMemo, useReducer, useRef, useState, type PointerEvent as ReactPointerEvent } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import {
  ArrowLeft,
  ChevronLeft,
  ChevronRight,
  CircleCheck,
  CircleHelp,
  Combine,
  FileUp,
  GraduationCap,
  History as HistoryIcon,
  Pause,
  Play,
  Plus,
  Redo2,
  Scissors,
  Search,
  Trash2,
  TriangleAlert,
  Undo2,
  UserPlus,
  Users,
} from "lucide-react";
import * as keyApi from "../api/answerKey";
import type { AnswerKeyView, KeyPerson, KeyRun, KeyScore, KeyVersion } from "../api/answerKey";
import * as api from "../api/endpoints";
import { ApiError } from "../api/client";
import { useConfirm } from "../components/ConfirmDialog";
import { isActive, KeyRunRow, RunningNotice } from "../components/KeyRuns";
import { ErrorAlert, Loading, Modal } from "../components/ui";
import {
  clock,
  guestsUsed,
  isLabelled,
  nextGuest,
  parseClock,
  reducer,
  sameSpeaker,
  start,
  type Edit,
  type KeyLine,
  type KeySpeaker,
  type Range,
} from "../lib/labelling";
import { usePageTitle } from "../lib/title";
import { toast, toastError } from "../lib/toast";
import { useAsync, useInterval } from "../lib/useAsync";

const STRETCH_MS = 5 * 60 * 1000;
const AUTOSAVE_MS = 1500;
const WINDOW_PAD_MS = 4000;
const MAX_WINDOW_MS = 170_000;
const STRETCH_PLAY_MS = 60_000;

type SaveState = "saved" | "unsaved" | "saving" | "conflict" | "error";

export function speakerName(s: KeySpeaker, people: Map<string, KeyPerson>): string {
  switch (s.kind) {
    case "person":
      return people.get(s.user_id ?? "")?.name ?? "Someone";
    case "guest":
      return `Guest ${s.guest}`;
    case "overlap":
      return "Overlap";
    case "unsure":
      return "Unsure";
    default:
      return "Not labelled";
  }
}

function chipClass(s: KeySpeaker): string {
  if (s.kind === "person") return "pill pill-violet";
  if (s.kind === "none") return "pill pill-sun";
  if (s.kind === "overlap" || s.kind === "unsure") return "pill pill-sky";
  return "pill";
}

export function LabellingPage() {
  const { id = "" } = useParams();
  const conversation = useAsync(() => api.getConversation(id), [id]);
  const key = useAsync(() => keyApi.getAnswerKey(id), [id]);
  usePageTitle("Label speakers", conversation.data?.title);
  if (key.error || conversation.error)
    return (
      <div className="page-enter stack">
        <BackLink id={id} />
        <ErrorAlert error={key.error ?? conversation.error} />
      </div>
    );
  if (!key.data || !conversation.data) return <Loading label="Loading the answer key" />;
  return <Editor id={id} title={conversation.data.title} initial={key.data} reload={key.reload} />;
}

function BackLink({ id }: { id: string }) {
  return (
    <Link className="btn btn-ghost btn-sm" to={`/conversations/${id}?tab=speakers`}>
      <ArrowLeft size={16} aria-hidden /> Back to the meeting
    </Link>
  );
}

function Editor({ id, title, initial, reload }: { id: string; title: string; initial: AnswerKeyView; reload: () => Promise<void> }) {
  const [history, dispatch] = useReducer(reducer, { lines: initial.lines, labelled: initial.labelled }, start);
  const [baseNumber, setBaseNumber] = useState<number | null>(initial.number);
  const [savedBy, setSavedBy] = useState({ by: initial.created_by, at: initial.created_at });
  const [saveState, setSaveState] = useState<SaveState>("saved");
  const [params, setParams] = useSearchParams();
  const [selected, setSelected] = useState<string | null>(null);
  const [pickerFor, setPickerFor] = useState<string[] | null>(null);
  const [source, setSource] = useState<"all" | "mic" | "system">("all");
  const [onlyUnlabelled, setOnlyUnlabelled] = useState(false);
  const [panel, setPanel] = useState<"versions" | "import" | "scores" | null>(null);
  const [confirmUi, confirm] = useConfirm();
  // Score now / Learn voices (10.71): what runs, polled while something does.
  const runs = useAsync(() => keyApi.getKeyRuns(id), [id]);
  const activeRun = runs.data?.find(isActive);
  const [asking, setAsking] = useState(false);
  const busy = asking || !!activeRun;
  useInterval(() => void runs.reload(), 3000, !!activeRun);
  const wasActive = useRef<string | null>(null);
  useEffect(() => {
    const before = runs.data?.find((r) => r.id === wasActive.current);
    if (before && !isActive(before)) toast(before.state === "done" ? "Finished – see Scores" : "It did not finish – see Scores");
    wasActive.current = activeRun?.id ?? null;
  }, [runs.data]); // eslint-disable-line react-hooks/exhaustive-deps
  const ask = (what: "score" | "learn") => {
    setAsking(true);
    void (what === "score" ? keyApi.scoreAnswerKey(id) : keyApi.learnFromAnswerKey(id))
      .then((r) => {
        if (!r.queued.length) toast("Something is already running for this answer key");
        setPanel("scores");
        return runs.reload();
      })
      .catch((err) => toastError(err))
      .finally(() => setAsking(false));
  };
  const askLearn = () =>
    confirm({
      title: "Learn voices from this answer key?",
      message: "Voiceprints of enrolled people learn from their clean speech in the fully labelled stretches. Each change is kept only if wrong names on held-out speech do not rise, and can be rolled back on My voice. Guests never get a voiceprint.",
      confirmLabel: "Learn voices",
      onConfirm: () => ask("learn"),
    });
  const { lines, labelled } = history.present;
  const people = useMemo(() => new Map(initial.people.map((p) => [p.user_id, p])), [initial.people]);
  const duration = Math.max(initial.duration_ms, ...lines.map((l) => l.end_ms), 1);
  const stretches = Math.max(1, Math.ceil(duration / STRETCH_MS));
  const stretch = Math.min(stretches - 1, Math.max(0, Number(params.get("at") ?? 0) || 0));
  const range: Range = [stretch * STRETCH_MS, Math.min(duration, (stretch + 1) * STRETCH_MS)];
  const stretchDone = isLabelled(labelled, range[0], range[1]);
  const inStretch = useMemo(
    () => lines.filter((l) => l.start_ms < range[1] && l.end_ms > range[0] && (source === "all" || l.source === source)),
    [lines, range[0], range[1], source], // eslint-disable-line react-hooks/exhaustive-deps
  );
  const shown = onlyUnlabelled ? inStretch.filter((l) => l.speaker.kind === "none") : inStretch;
  const unlabelledHere = inStretch.filter((l) => l.speaker.kind === "none").length;
  const current = lines.find((l) => l.id === selected) ?? null;

  // Speakers of this stretch in order of first appearance: the quick buttons (1-9).
  const quick = useMemo(() => {
    const out: KeySpeaker[] = [];
    for (const l of inStretch) if (l.speaker.kind !== "none" && !out.some((s) => sameSpeaker(s, l.speaker))) out.push(l.speaker);
    return out.slice(0, 9);
  }, [inStretch]);

  const edit = useCallback((e: Edit) => dispatch(e), []);
  const goTo = (n: number) => {
    setParams((p) => {
      const next = new URLSearchParams(p);
      next.set("at", String(n));
      return next;
    });
    setSelected(null);
  };

  // --- autosave ------------------------------------------------------------------
  const saving = useRef(false);
  const latest = useRef(history);
  latest.current = history;
  const baseRef = useRef(baseNumber);
  baseRef.current = baseNumber;
  const savedRevision = useRef(0);
  const save = useCallback(async () => {
    if (saving.current) return;
    saving.current = true;
    const snapshot = latest.current;
    setSaveState("saving");
    try {
      const out = await keyApi.saveAnswerKey(id, snapshot.present, baseRef.current);
      baseRef.current = out.number;
      setBaseNumber(out.number);
      setSavedBy({ by: "you", at: out.created_at });
      savedRevision.current = snapshot.revision;
      setSaveState(latest.current.revision === snapshot.revision ? "saved" : "unsaved");
    } catch (err) {
      setSaveState(err instanceof ApiError && err.status === 409 ? "conflict" : "error");
      if (!(err instanceof ApiError && err.status === 409)) toastError(err, "Couldn't save");
    } finally {
      saving.current = false;
    }
  }, [id]);
  useEffect(() => {
    if (history.revision === savedRevision.current || saveState === "conflict") return;
    setSaveState((s) => (s === "saving" ? s : "unsaved"));
    const timer = window.setTimeout(() => void save(), AUTOSAVE_MS);
    return () => window.clearTimeout(timer);
  }, [history.revision, save, saveState]);
  useEffect(() => {
    const warn = (e: BeforeUnloadEvent) => {
      if (latest.current.revision !== savedRevision.current) e.preventDefault();
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, []);

  const keepMine = async () => {
    // Someone saved meanwhile: save mine as the newest version (theirs stays in the history).
    const fresh = await keyApi.getAnswerKey(id);
    baseRef.current = fresh.number;
    setBaseNumber(fresh.number);
    setSaveState("unsaved");
    await save();
  };

  // --- audio ----------------------------------------------------------------------
  const audio = useRef<HTMLAudioElement | null>(null);
  const clip = useRef<{ url: string; start: number } | null>(null);
  const [playing, setPlaying] = useState<number | null>(null);
  const [playingKey, setPlayingKey] = useState<string | null>(null);
  const stop = () => {
    audio.current?.pause();
    setPlaying(null);
    setPlayingKey(null);
  };
  const play = async (src: string, from: number, to: number, tag: string) => {
    stop();
    try {
      const url = await keyApi.clipUrl(id, src, Math.max(0, from), to);
      if (clip.current) URL.revokeObjectURL(clip.current.url);
      clip.current = { url, start: Math.max(0, from) };
      if (!audio.current) audio.current = new Audio();
      const el = audio.current;
      el.src = url;
      el.ontimeupdate = () => setPlaying((clip.current?.start ?? 0) + el.currentTime * 1000);
      el.onended = () => stop();
      setPlayingKey(tag);
      await el.play();
    } catch (err) {
      setPlayingKey(null);
      toastError(err, "Couldn't play that");
    }
  };
  useEffect(() => () => {
    audio.current?.pause();
    if (clip.current) URL.revokeObjectURL(clip.current.url);
  }, []);
  const playLine = (l: KeyLine) => (playingKey === `line:${l.id}` ? stop() : void play(l.source, l.start_ms - 150, l.end_ms + 150, `line:${l.id}`));
  const playFrom = (l: KeyLine) =>
    playingKey === `from:${l.id}` ? stop() : void play(l.source, l.start_ms, l.start_ms + STRETCH_PLAY_MS, `from:${l.id}`);

  // --- keyboard (laptop) ----------------------------------------------------------
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      if (target && (target.closest("input, textarea, select, [role=dialog]") || target.isContentEditable)) return;
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z") {
        e.preventDefault();
        dispatch({ type: e.shiftKey ? "redo" : "undo" });
        return;
      }
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "y") {
        e.preventDefault();
        dispatch({ type: "redo" });
        return;
      }
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      const i = shown.findIndex((l) => l.id === selected);
      if (e.key === "j" || e.key === "ArrowDown") {
        e.preventDefault();
        setSelected(shown[Math.min(shown.length - 1, i + 1)]?.id ?? null);
      } else if (e.key === "k" || e.key === "ArrowUp") {
        e.preventDefault();
        setSelected(shown[Math.max(0, i - 1)]?.id ?? null);
      } else if (current && e.key === " ") {
        e.preventDefault();
        playLine(current);
      } else if (current && /^[1-9]$/.test(e.key) && quick[Number(e.key) - 1]) {
        edit({ type: "speaker", ids: [current.id], speaker: quick[Number(e.key) - 1] });
        setSelected(shown[Math.min(shown.length - 1, i + 1)]?.id ?? current.id);
      } else if (current && e.key === "Enter") {
        e.preventDefault();
        setPickerFor([current.id]);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  const removeLine = (l: KeyLine) =>
    confirm({
      title: "Delete this line?",
      message: "The line leaves the answer key. You can undo it.",
      confirmLabel: "Delete line",
      danger: true,
      onConfirm: () => {
        edit({ type: "delete", id: l.id });
        setSelected(null);
      },
    });

  return (
    <div className="page-enter label-page">
      {confirmUi}
      <header className="label-head">
        <BackLink id={id} />
        <div className="label-title">
          <h1>Label speakers</h1>
          <p className="muted">{title}</p>
        </div>
        <div className="row label-tools">
          <button className="btn btn-icon btn-sm" onClick={() => dispatch({ type: "undo" })} disabled={!history.past.length} aria-label="Undo" title="Undo (Ctrl+Z)">
            <Undo2 size={18} aria-hidden />
          </button>
          <button className="btn btn-icon btn-sm" onClick={() => dispatch({ type: "redo" })} disabled={!history.future.length} aria-label="Redo" title="Redo (Ctrl+Shift+Z)">
            <Redo2 size={18} aria-hidden />
          </button>
          <SaveBadge state={saveState} number={baseNumber} by={savedBy.by} />
        </div>
      </header>

      {saveState === "conflict" && (
        <div className="alert alert-warn" role="alert">
          <TriangleAlert size={18} aria-hidden />
          <span>Someone else saved this answer key while you were editing.</span>
          <div className="spacer" />
          <button className="btn btn-sm" onClick={() => void reload().then(() => window.location.reload())}>Load theirs</button>
          <button className="btn btn-sm btn-primary" onClick={() => void keepMine()}>Keep mine as newest</button>
        </div>
      )}

      {activeRun && panel !== "scores" && <RunningNotice run={activeRun} onOpen={() => setPanel("scores")} />}

      <nav className="label-stretch card" aria-label="Stretch">
        <button className="btn btn-icon btn-sm" onClick={() => goTo(stretch - 1)} disabled={stretch === 0} aria-label="Previous 5 minutes">
          <ChevronLeft size={18} aria-hidden />
        </button>
        <label className="label-stretch-pick">
          <span className="sr-only">Stretch</span>
          <select className="select select-sm" value={stretch} onChange={(e) => goTo(Number(e.target.value))}>
            {Array.from({ length: stretches }, (_, n) => {
              const from = n * STRETCH_MS;
              const to = Math.min(duration, from + STRETCH_MS);
              const done = isLabelled(labelled, from, to);
              return (
                <option key={n} value={n}>
                  {clock(from).replace(/\.\d$/, "")}–{clock(to).replace(/\.\d$/, "")}
                  {done ? " ✓ labelled" : ""}
                </option>
              );
            })}
          </select>
        </label>
        <button className="btn btn-icon btn-sm" onClick={() => goTo(stretch + 1)} disabled={stretch >= stretches - 1} aria-label="Next 5 minutes">
          <ChevronRight size={18} aria-hidden />
        </button>
        <div className="spacer" />
        {initial.sources.length > 1 && (
          <select className="select select-sm" value={source} onChange={(e) => setSource(e.target.value as typeof source)} aria-label="Track">
            <option value="all">Both tracks</option>
            <option value="mic">Microphone</option>
            <option value="system">Computer audio</option>
          </select>
        )}
        <label className="label-check">
          <input type="checkbox" checked={onlyUnlabelled} onChange={(e) => setOnlyUnlabelled(e.target.checked)} /> Only not labelled
        </label>
      </nav>

      {current && (
        <Waveform
          id={id}
          line={current}
          lines={lines}
          people={people}
          playing={playing}
          onTimes={(s, e) => edit({ type: "times", id: current.id, start_ms: s, end_ms: e })}
        />
      )}

      {quick.length > 0 && (
        <div className="label-quick" role="group" aria-label="Speakers in this stretch">
          <span className="muted">{current ? "Tap to set the selected line:" : "Select a line, then tap a speaker:"}</span>
          {quick.map((s, n) => (
            <button
              key={`${s.kind}${s.user_id ?? ""}${s.guest ?? ""}`}
              className={`btn btn-sm ${current && sameSpeaker(current.speaker, s) ? "btn-primary" : ""}`}
              disabled={!current}
              onClick={() => current && edit({ type: "speaker", ids: [current.id], speaker: s })}
            >
              <kbd className="label-kbd">{n + 1}</kbd> {speakerName(s, people)}
            </button>
          ))}
        </div>
      )}

      <section className="card label-lines" aria-label="Lines">
        {shown.length === 0 && <p className="muted">{onlyUnlabelled ? "Every line here has a speaker." : "No lines in this stretch."}</p>}
        <ol className="label-list">
          {shown.map((l) => (
            <LineRow
              key={l.id}
              line={l}
              people={people}
              selected={l.id === selected}
              playingNow={playing !== null && playingKey !== null && playing >= l.start_ms && playing < l.end_ms}
              playingThis={playingKey === `line:${l.id}`}
              playingFrom={playingKey === `from:${l.id}`}
              showSource={initial.sources.length > 1}
              onSelect={() => setSelected(l.id === selected ? null : l.id)}
              onPick={() => setPickerFor([l.id])}
              onPlay={() => playLine(l)}
              onPlayFrom={() => playFrom(l)}
              edit={edit}
              onDelete={() => removeLine(l)}
            />
          ))}
        </ol>
        <button className="btn btn-sm" onClick={() => edit({ type: "add", after: shown[shown.length - 1]?.id, source: source === "all" ? initial.sources[0] ?? "mic" : source, at_ms: range[0] })}>
          <Plus size={16} aria-hidden /> Add a line
        </button>
      </section>

      <section className="card stack label-done" aria-label="This stretch">
        <label className="label-check">
          <input
            type="checkbox"
            checked={stretchDone}
            onChange={(e) => {
              if (e.target.checked && unlabelledHere)
                confirm({
                  title: "Mark as fully labelled?",
                  message: `${unlabelledHere} line${unlabelledHere === 1 ? " has" : "s have"} no speaker yet. Fully labelled means every line here is right; not labelled lines are left out of scoring.`,
                  confirmLabel: "Mark fully labelled",
                  onConfirm: () => edit({ type: "label", range, on: true }),
                });
              else edit({ type: "label", range, on: e.target.checked });
            }}
          />
          <span>
            <strong>This stretch is fully labelled</strong>
            <span className="muted"> — only fully labelled stretches are scored and learned from.</span>
          </span>
        </label>
        <p className="muted">
          {labelled.length
            ? `Fully labelled: ${labelled.map(([s, e]) => `${clock(s)}–${clock(e)}`).join(", ")}`
            : "Nothing is marked fully labelled yet."}
        </p>
      </section>

      <section className="card label-more" aria-label="Answer key">
        <div className="row wrap">
          <button className="btn btn-sm" onClick={() => setPanel("versions")}>
            <HistoryIcon size={16} aria-hidden /> Versions
          </button>
          <button className="btn btn-sm" onClick={() => setPanel("import")}>
            <FileUp size={16} aria-hidden /> Import a file
          </button>
          <button className="btn btn-sm" onClick={() => setPanel("scores")}>
            <CircleCheck size={16} aria-hidden /> Scores
          </button>
          <button className="btn btn-sm" disabled={busy || !labelled.length || saveState !== "saved"} onClick={() => ask("score")}>
            <Users size={16} aria-hidden /> Score now
          </button>
          <button className="btn btn-sm" disabled={busy || !labelled.length || saveState !== "saved"} onClick={askLearn}>
            <GraduationCap size={16} aria-hidden /> Learn voices
          </button>
        </div>
        <p className="muted label-help">
          Laptop: <kbd className="label-kbd">J</kbd>/<kbd className="label-kbd">K</kbd> move, <kbd className="label-kbd">Space</kbd> play,{" "}
          <kbd className="label-kbd">1</kbd>–<kbd className="label-kbd">9</kbd> set a speaker and move on, <kbd className="label-kbd">Enter</kbd> pick anyone,{" "}
          <kbd className="label-kbd">Ctrl+Z</kbd> undo. Changes save by themselves.
        </p>
      </section>

      {pickerFor && (
        <PersonPicker
          people={initial.people}
          lines={lines}
          current={lines.find((l) => l.id === pickerFor[0])?.speaker}
          onClose={() => setPickerFor(null)}
          onPick={(s) => {
            edit({ type: "speaker", ids: pickerFor, speaker: s });
            setPickerFor(null);
          }}
        />
      )}
      {panel === "versions" && <VersionsPanel id={id} onClose={() => setPanel(null)} />}
      {panel === "scores" && <ScoresPanel id={id} runs={runs.data} runsError={runs.error} busy={busy} onRetry={(r) => (r.kind === "learn" ? askLearn() : ask("score"))} onClose={() => setPanel(null)} />}
      {panel === "import" && (
        <ImportPanel
          id={id}
          sources={initial.sources}
          onClose={() => setPanel(null)}
          onDone={() => {
            toast("File imported as a new version");
            window.location.reload();
          }}
        />
      )}
      <span className="sr-only" aria-live="polite">
        {saveState === "saved" && baseNumber ? `Saved version ${baseNumber}` : ""}
      </span>
    </div>
  );
}

function SaveBadge({ state, number, by }: { state: SaveState; number: number | null; by: string | null }) {
  if (state === "saving") return <span className="pill pill-sky">Saving…</span>;
  if (state === "unsaved") return <span className="pill pill-sky">Saving soon</span>;
  if (state === "error" || state === "conflict")
    return <span className="pill pill-danger">{state === "conflict" ? "Not saved – see above" : "Not saved – retrying on next change"}</span>;
  if (!number) return <span className="pill">Draft – nothing saved yet</span>;
  return (
    <span className="pill pill-mint">
      <CircleCheck size={14} aria-hidden /> Saved v{number}
      {by && by !== "you" ? ` by ${by}` : ""}
    </span>
  );
}

function LineRow({
  line,
  people,
  selected,
  playingNow,
  playingThis,
  playingFrom,
  showSource,
  onSelect,
  onPick,
  onPlay,
  onPlayFrom,
  edit,
  onDelete,
}: {
  line: KeyLine;
  people: Map<string, KeyPerson>;
  selected: boolean;
  playingNow: boolean;
  playingThis: boolean;
  playingFrom: boolean;
  showSource: boolean;
  onSelect: () => void;
  onPick: () => void;
  onPlay: () => void;
  onPlayFrom: () => void;
  edit: (e: Edit) => void;
  onDelete: () => void;
}) {
  const [splitting, setSplitting] = useState(false);
  const [text, setText] = useState(line.text);
  useEffect(() => setText(line.text), [line.text]);
  const words = line.text.trim().split(/\s+/).filter(Boolean);
  return (
    <li className={`label-line${selected ? " is-selected" : ""}${playingNow ? " is-playing" : ""}`}>
      <div className="label-line-main">
        <button className="btn btn-icon btn-sm" onClick={onPlay} aria-label={playingThis ? "Stop" : "Play this line"}>
          {playingThis ? <Pause size={16} aria-hidden /> : <Play size={16} aria-hidden />}
        </button>
        <button className="label-line-body" onClick={onSelect} aria-expanded={selected}>
          <span className="label-time">
            {clock(line.start_ms)}–{clock(line.end_ms)}
            {showSource ? ` · ${line.source === "mic" ? "mic" : "computer"}` : ""}
          </span>
          <span className="label-text">{line.text || <em className="muted">no text</em>}</span>
        </button>
        <button className={`${chipClass(line.speaker)} label-chip`} onClick={onPick} aria-label={`Speaker: ${speakerName(line.speaker, people)}. Change`}>
          {line.speaker.kind === "none" && <CircleHelp size={14} aria-hidden />}
          {speakerName(line.speaker, people)}
        </button>
      </div>
      {selected && (
        <div className="label-line-edit stack">
          {line.was && <p className="muted">Smriti heard this as {line.was}.</p>}
          <TimeFields line={line} edit={edit} />
          <label className="field">
            <span className="field-label">Text</span>
            <textarea
              className="input"
              rows={2}
              value={text}
              onChange={(e) => setText(e.target.value)}
              onBlur={() => text !== line.text && edit({ type: "text", id: line.id, text })}
            />
          </label>
          {splitting && (
            <div className="label-split" role="group" aria-label="Split before which word">
              <span className="muted">Tap the word the new line starts with:</span>
              <div className="row wrap">
                {words.slice(1).map((w, n) => (
                  <button
                    key={n}
                    className="btn btn-sm"
                    onClick={() => {
                      edit({ type: "split", id: line.id, word: n + 1 });
                      setSplitting(false);
                    }}
                  >
                    {w}
                  </button>
                ))}
              </div>
            </div>
          )}
          <div className="row wrap">
            <button className="btn btn-sm" onClick={onPlayFrom}>
              {playingFrom ? <Pause size={16} aria-hidden /> : <Play size={16} aria-hidden />} {playingFrom ? "Stop" : "Play from here (1 min)"}
            </button>
            <button className="btn btn-sm" onClick={() => setSplitting((s) => !s)} disabled={words.length < 2}>
              <Scissors size={16} aria-hidden /> Split
            </button>
            <button className="btn btn-sm" onClick={() => edit({ type: "merge", id: line.id })}>
              <Combine size={16} aria-hidden /> Merge with next
            </button>
            <button className="btn btn-sm" onClick={() => edit({ type: "add", after: line.id, source: line.source })}>
              <Plus size={16} aria-hidden /> Add line after
            </button>
            <button className="btn btn-sm btn-ghost danger-text" onClick={onDelete}>
              <Trash2 size={16} aria-hidden /> Delete
            </button>
          </div>
        </div>
      )}
    </li>
  );
}

function TimeFields({ line, edit }: { line: KeyLine; edit: (e: Edit) => void }) {
  const [from, setFrom] = useState(clock(line.start_ms));
  const [to, setTo] = useState(clock(line.end_ms));
  useEffect(() => {
    setFrom(clock(line.start_ms));
    setTo(clock(line.end_ms));
  }, [line.start_ms, line.end_ms]);
  const commit = () => {
    const s = parseClock(from);
    const e = parseClock(to);
    if (s === null || e === null || e <= s) {
      toast("Times look like 1:23.4 and the end comes after the start", "error");
      setFrom(clock(line.start_ms));
      setTo(clock(line.end_ms));
      return;
    }
    if (s !== line.start_ms || e !== line.end_ms) edit({ type: "times", id: line.id, start_ms: s, end_ms: e });
  };
  return (
    <div className="row wrap label-times">
      <label className="field">
        <span className="field-label">Starts</span>
        <input className="input input-sm" inputMode="decimal" value={from} onChange={(e) => setFrom(e.target.value)} onBlur={commit} onKeyDown={(e) => e.key === "Enter" && commit()} />
      </label>
      <label className="field">
        <span className="field-label">Ends</span>
        <input className="input input-sm" inputMode="decimal" value={to} onChange={(e) => setTo(e.target.value)} onBlur={commit} onKeyDown={(e) => e.key === "Enter" && commit()} />
      </label>
    </div>
  );
}

/** The selected line on its stretch of waveform; drag its edges to change the times. */
function Waveform({
  id,
  line,
  lines,
  people,
  playing,
  onTimes,
}: {
  id: string;
  line: KeyLine;
  lines: KeyLine[];
  people: Map<string, KeyPerson>;
  playing: number | null;
  onTimes: (start: number, end: number) => void;
}) {
  const from = Math.max(0, line.start_ms - WINDOW_PAD_MS);
  const to = Math.min(from + MAX_WINDOW_MS, line.end_ms + WINDOW_PAD_MS);
  const [peaks, setPeaks] = useState<number[] | null>(null);
  const [drag, setDrag] = useState<{ edge: "start" | "end"; ms: number } | null>(null);
  const box = useRef<SVGSVGElement | null>(null);
  useEffect(() => {
    let live = true;
    setPeaks(null);
    keyApi
      .getPeaks(id, line.source, from, to, 300)
      .then((p) => live && setPeaks(p.peaks))
      .catch(() => live && setPeaks([]));
    return () => {
      live = false;
    };
  }, [id, line.source, from, to]);
  const span = to - from;
  const x = (ms: number) => ((ms - from) / span) * 1000;
  const startMs = drag?.edge === "start" ? drag.ms : line.start_ms;
  const endMs = drag?.edge === "end" ? drag.ms : line.end_ms;
  const msAt = (e: ReactPointerEvent) => {
    const r = box.current!.getBoundingClientRect();
    return Math.round(from + ((e.clientX - r.left) / r.width) * span);
  };
  const begin = (edge: "start" | "end") => (e: ReactPointerEvent) => {
    (e.target as Element).setPointerCapture(e.pointerId);
    setDrag({ edge, ms: msAt(e) });
  };
  const move = (e: ReactPointerEvent) => {
    if (!drag) return;
    const ms = msAt(e);
    setDrag({ ...drag, ms: drag.edge === "start" ? Math.min(ms, line.end_ms - 100) : Math.max(ms, line.start_ms + 100) });
  };
  const end = () => {
    if (drag) onTimes(drag.edge === "start" ? drag.ms : line.start_ms, drag.edge === "end" ? drag.ms : line.end_ms);
    setDrag(null);
  };
  const neighbours = lines.filter((l) => l.id !== line.id && l.source === line.source && l.end_ms > from && l.start_ms < to);
  return (
    <section className="card label-wave" aria-label="Waveform">
      <div className="row">
        <strong>{speakerName(line.speaker, people)}</strong>
        <span className="muted">
          {clock(startMs)}–{clock(endMs)}
        </span>
        <div className="spacer" />
        <span className="muted label-wave-hint">Drag the handles to move the start or end</span>
      </div>
      <svg ref={box} viewBox="0 0 1000 100" preserveAspectRatio="none" className="label-wave-svg" onPointerMove={move} onPointerUp={end} onPointerCancel={end} role="img" aria-label="Waveform of the selected line">
        {neighbours.map((l) => (
          <rect key={l.id} x={x(l.start_ms)} width={Math.max(1, x(l.end_ms) - x(l.start_ms))} y={0} height={100} className="label-wave-other" />
        ))}
        <rect x={x(startMs)} width={Math.max(1, x(endMs) - x(startMs))} y={0} height={100} className="label-wave-sel" />
        {(peaks ?? []).map((p, n, all) => {
          const w = 1000 / all.length;
          const h = Math.max(1, p * 96);
          return <rect key={n} x={n * w} width={Math.max(0.6, w * 0.7)} y={50 - h / 2} height={h} className="label-wave-bar" />;
        })}
        {playing !== null && playing >= from && playing <= to && <line x1={x(playing)} x2={x(playing)} y1={0} y2={100} className="label-wave-head" />}
        <rect x={x(startMs) - 12} width={24} y={0} height={100} className="label-wave-handle" onPointerDown={begin("start")} aria-label="Start handle" />
        <rect x={x(endMs) - 12} width={24} y={0} height={100} className="label-wave-handle" onPointerDown={begin("end")} aria-label="End handle" />
      </svg>
      {peaks === null && <p className="muted">Loading the waveform…</p>}
    </section>
  );
}

export function PersonPicker({
  people,
  lines,
  current,
  onClose,
  onPick,
}: {
  people: KeyPerson[];
  lines: KeyLine[];
  current?: KeySpeaker;
  onClose: () => void;
  onPick: (s: KeySpeaker) => void;
}) {
  const [q, setQ] = useState("");
  const usedIds = new Set(lines.filter((l) => l.speaker.kind === "person").map((l) => l.speaker.user_id));
  const guests = guestsUsed(lines);
  const term = q.trim().toLowerCase();
  const matches = (p: KeyPerson) => !term || p.name.toLowerCase().includes(term);
  const inMeeting = people.filter((p) => (p.in_meeting || usedIds.has(p.user_id)) && matches(p));
  const others = people.filter((p) => !(p.in_meeting || usedIds.has(p.user_id)) && matches(p));
  const LIMIT = 40;
  const is = (s: KeySpeaker) => current && sameSpeaker(current, s);
  const person = (p: KeyPerson) => (
    <li key={p.user_id}>
      <button className={`picker-item${is({ kind: "person", user_id: p.user_id }) ? " is-current" : ""}`} onClick={() => onPick({ kind: "person", user_id: p.user_id })}>
        <span>{p.name}</span>
        {p.enrolled ? <span className="pill pill-mint">Voice enrolled</span> : <span className="pill">No voiceprint</span>}
      </button>
    </li>
  );
  return (
    <Modal title="Who is speaking?" onClose={onClose}>
      <div className="picker stack">
        <label className="field">
          <span className="field-label">Search people</span>
          <div className="input-icon">
            <Search size={16} aria-hidden />
            <input className="input" autoFocus value={q} onChange={(e) => setQ(e.target.value)} placeholder="Name" />
          </div>
        </label>
        {inMeeting.length > 0 && (
          <>
            <h3 className="picker-head">In this meeting</h3>
            <ul className="picker-list">{inMeeting.map(person)}</ul>
          </>
        )}
        <h3 className="picker-head">Guests (this meeting only, never a voiceprint)</h3>
        <ul className="picker-list">
          {guests.map((g) => (
            <li key={g}>
              <button className={`picker-item${is({ kind: "guest", guest: g }) ? " is-current" : ""}`} onClick={() => onPick({ kind: "guest", guest: g })}>
                Guest {g}
              </button>
            </li>
          ))}
          <li>
            <button className="picker-item" onClick={() => onPick({ kind: "guest", guest: nextGuest(lines) })}>
              <UserPlus size={16} aria-hidden /> Add guest {nextGuest(lines)}
            </button>
          </li>
        </ul>
        <h3 className="picker-head">Not one person</h3>
        <ul className="picker-list">
          <li>
            <button className={`picker-item${is({ kind: "overlap" }) ? " is-current" : ""}`} onClick={() => onPick({ kind: "overlap" })}>
              Overlap <span className="muted">two or more at once</span>
            </button>
          </li>
          <li>
            <button className={`picker-item${is({ kind: "unsure" }) ? " is-current" : ""}`} onClick={() => onPick({ kind: "unsure" })}>
              Unsure <span className="muted">left out of scoring</span>
            </button>
          </li>
          <li>
            <button className="picker-item" onClick={() => onPick({ kind: "none" })}>
              Not labelled
            </button>
          </li>
        </ul>
        <h3 className="picker-head">Everyone else</h3>
        <ul className="picker-list">{others.slice(0, LIMIT).map(person)}</ul>
        {others.length > LIMIT && <p className="muted">{others.length - LIMIT} more – type a name to find them.</p>}
        {!others.length && term && !inMeeting.length && <p className="muted">Nobody called “{q}”. Add them as a guest instead.</p>}
      </div>
    </Modal>
  );
}

function VersionsPanel({ id, onClose }: { id: string; onClose: () => void }) {
  const versions = useAsync(() => keyApi.getKeyVersions(id), [id]);
  return (
    <Modal title="Answer key versions" onClose={onClose}>
      <ErrorAlert error={versions.error} />
      {!versions.data ? (
        <Loading />
      ) : versions.data.length === 0 ? (
        <p className="muted">Nothing saved yet.</p>
      ) : (
        <ul className="picker-list">
          {versions.data.map((v: KeyVersion) => (
            <li key={v.number} className="version-row">
              <strong>v{v.number}</strong> <span className="muted">{v.source === "file" ? "imported file" : "edited"}</span>
              <span>
                {v.created_by ?? "someone"} · {new Date(v.created_at).toLocaleString()}
              </span>
              <span className="muted">
                {v.lines} lines · {Math.round(v.labelled_seconds / 60)} min fully labelled
              </span>
            </li>
          ))}
        </ul>
      )}
    </Modal>
  );
}

function ImportPanel({ id, sources, onClose, onDone }: { id: string; sources: ("mic" | "system")[]; onClose: () => void; onDone: () => void }) {
  const [file, setFile] = useState<File | null>(null);
  const [source, setSource] = useState<"mic" | "system">(sources[0] ?? "mic");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  return (
    <Modal title="Import a time-range file" onClose={onClose}>
      <div className="stack">
        <p className="muted">
          One row per stretch: <code>start, end, person</code> (and optionally <code>mic</code> or <code>system</code>). Times as 83.5, 1:23.5 or 0:01:23.5.
          A Smriti user's name or e-mail is that person; “Guest 2” is a guest; any other name becomes a guest; “overlap” and “unsure” as they are. The whole span of the file is
          marked fully labelled. It is saved as a new version; nothing is lost.
        </p>
        <label className="field">
          <span className="field-label">File (CSV or TSV)</span>
          <input type="file" accept=".csv,.tsv,.txt,text/csv,text/tab-separated-values" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
        </label>
        {sources.length > 1 && (
          <label className="field">
            <span className="field-label">Track when a row does not say</span>
            <select className="select" value={source} onChange={(e) => setSource(e.target.value as "mic" | "system")}>
              <option value="mic">Microphone</option>
              <option value="system">Computer audio</option>
            </select>
          </label>
        )}
        {error && <ErrorAlert error={error} />}
        <div className="row">
          <div className="spacer" />
          <button className="btn" onClick={onClose}>Cancel</button>
          <button
            className="btn btn-primary"
            disabled={!file || busy}
            onClick={() => {
              if (!file) return;
              setBusy(true);
              keyApi
                .importAnswerKey(id, file, source)
                .then(onDone)
                .catch((err: Error) => setError(err.message))
                .finally(() => setBusy(false));
            }}
          >
            Import file
          </button>
        </div>
      </div>
    </Modal>
  );
}

const pct = (v: unknown) => (typeof v === "number" ? `${Math.round(v * 1000) / 10}%` : "–");
const num = (v: unknown) => (typeof v === "number" ? String(v) : "–");

export function ScoreLines({ score }: { score: KeyScore }) {
  const r = score.result as Record<string, never>;
  if (score.kind === "speaker_version") {
    const names = score.result as Record<string, unknown>;
    return (
      <>
        {names.separation ? <ScoreLines score={{ ...score, kind: "separation", result: names.separation as Record<string, unknown> }} /> : null}
        <dl className="score-list">
          <dt>Speech given a wrong name</dt>
          <dd>{pct(r.wrong_rate)}</dd>
          <dt>Voices named / named wrong</dt>
          <dd>
            {num(r.voices_named)} / {num(r.voices_wrong)}
          </dd>
        </dl>
      </>
    );
  }
  if (score.kind === "separation")
    return (
      <dl className="score-list">
        <dt>Speech wrongly separated</dt>
        <dd>{pct(r.error_rate)}</dd>
        <dt>Missed / false / confusion</dt>
        <dd>
          {pct(r.missed_speech)} / {pct(r.false)} / {pct(r.confusion)}
        </dd>
        <dt>People vs speakers found</dt>
        <dd>
          {num(r.people)} people, {num(r.speakers)} speakers (count error {num(r.count_error)})
        </dd>
        <dt>Speakers holding two or more people</dt>
        <dd>{num(r.speakers_holding_two_or_more)}</dd>
        <dt>People split across speakers</dt>
        <dd>{num(r.people_split)}</dd>
        <dt>Left out (overlap / unsure / not labelled)</dt>
        <dd>
          {num(r.overlap_seconds)} s / {num(r.unsure_seconds)} s / {num(r.unlabelled_seconds)} s
        </dd>
      </dl>
    );
  if (score.kind === "matching")
    return (
      <dl className="score-list">
        <dt>Correct names</dt>
        <dd>{num(r.correct)}</dd>
        <dt className="danger-text">Wrong names</dt>
        <dd>
          {num(r.wrong_names)} ({num(r.wrong_names_to_guests)} given to guests)
        </dd>
        <dt>“Could be A or B”</dt>
        <dd>{num(r.could_be_a_or_b)}</dd>
        <dt>Unknown</dt>
        <dd>{num(r.unknown)}</dd>
        <dt>Speakers looked at</dt>
        <dd>
          {num(r.speakers)} ({num(r.enrolled_speakers)} enrolled, {num(r.not_enrolled_speakers)} not)
        </dd>
      </dl>
    );
  const before = (r.held_out_before ?? {}) as Record<string, unknown>;
  const after = (r.held_out_after ?? {}) as Record<string, unknown>;
  return (
    <dl className="score-list">
      <dt>Voiceprints updated</dt>
      <dd>
        {num(r.applied)} of {num(r.candidates)}
      </dd>
      <dt>Held-out right names</dt>
      <dd>
        {num(before.correct)} before → {num(after.correct)} after ({num(before.trials)} trials)
      </dd>
      <dt>Held-out wrong names</dt>
      <dd>
        {num(before.wrong)} before → {num(after.wrong)} after
      </dd>
      <dt>Not updated</dt>
      <dd>
        {Object.entries((r.skipped ?? {}) as Record<string, number>)
          .map(([k, v]) => `${v} ${k.replace(/_/g, " ")}`)
          .join(", ") || "none"}
      </dd>
    </dl>
  );
}

function ScoresPanel({ id, runs, runsError, busy, onRetry, onClose }: {
  id: string; runs: KeyRun[] | undefined; runsError: Error | undefined; busy: boolean; onRetry: (run: KeyRun) => void; onClose: () => void;
}) {
  // Reloaded whenever a run ends, so its numbers appear by themselves.
  const finished = runs?.filter((r) => !isActive(r)).map((r) => r.id).join() ?? "";
  const scores = useAsync(() => keyApi.getKeyScores(id), [id, finished]);
  const titles: Record<KeyScore["kind"], string> = {
    separation: "Speaker separation", matching: "Voice matching", learning: "Learning",
    speaker_version: "New speaker version", voiceprints: "Voiceprints before and after learning", audio: "How well the speech can be heard",
  };
  return (
    <Modal title="Scores on the fully labelled stretches" onClose={onClose}>
      <ErrorAlert error={runsError ?? scores.error} />
      {!!runs?.length && (
        <ul className="key-runs" aria-label="Runs" aria-live="polite">
          {runs.slice(0, 5).map((r) => (
            <KeyRunRow key={r.id} run={r} onRetry={onRetry} blocked={busy} />
          ))}
        </ul>
      )}
      {!scores.data ? (
        <Loading />
      ) : scores.data.length === 0 ? (
        <p className="muted">{busy ? "The scores appear here when it is done." : "No scores yet. Mark a stretch fully labelled, then Score now."}</p>
      ) : (
        <div className="stack">
          {scores.data.map((s, n) => (
            <section key={n} className="stack">
              <h3 className="picker-head">
                {titles[s.kind]} · key v{s.key_number} · {new Date(s.created_at).toLocaleString()}
              </h3>
              {s.kind === "audio" ? <AudioFacts result={s.result as unknown as AudioResult} /> : s.kind === "voiceprints" ? <VoiceprintCheck result={s.result as unknown as CheckResult} /> : <ScoreLines score={s} />}
            </section>
          ))}
        </div>
      )}
    </Modal>
  );
}

type AudioResult = {
  blocks: { from_minute: number; source: string; people: { person: string; seconds: number; above_noise_db: number; missed_seconds: number }[] }[];
};

/** 10.72: how far each person's speech is above the room's noise, and what was missed. */
function AudioFacts({ result }: { result: AudioResult }) {
  return (
    <div className="stack">
      {result.blocks.map((b, n) => (
        <div key={n}>
          <strong>Minutes {b.from_minute}–{b.from_minute + 5}</strong>
          <dl className="score-list">
            {b.people.map((p) => (
              <Fragment key={p.person}>
                <dt>Person {p.person.slice(1)}, {Math.round(p.seconds)} s of speech</dt>
                <dd>{Math.round(p.above_noise_db)} dB above noise, {Math.round(p.missed_seconds)} s missed</dd>
              </Fragment>
            ))}
          </dl>
        </div>
      ))}
    </div>
  );
}

type Counts = { correct: number; wrong: number; could_be_a_or_b: number; unknown: number; total: number };
type CheckRow = {
  from_minute?: number; taught?: boolean; day?: string; used_for_learning?: boolean;
  results: Record<string, Record<"enrolled" | "before" | "after", { trials: Counts }>>;
};
type CheckResult = { production_uses: string; blocks: CheckRow[]; meetings: CheckRow[] };

/** 10.71: the same speech, matched with the voiceprints before and after learning. */
function VoiceprintCheck({ result }: { result: CheckResult }) {
  const rows = [...(result.blocks ?? []), ...(result.meetings ?? [])];
  return (
    <div className="stack">
      <p className="muted">
        Every 10 seconds of a person’s speech, before → after.
        {result.production_uses === "enrolled" ? " Naming in meetings still uses the enrollment recordings only, not what was learned." : ""}
      </p>
      {rows.map((row, n) => {
        const r = row.results.no_attendees;
        const pair = (k: keyof Counts) => `${r.before.trials[k]} → ${r.after.trials[k]}`;
        return (
          <div key={n}>
            <strong>
              {row.day
                ? `Meeting of ${row.day}${row.used_for_learning ? " (had taught these voices before)" : ""}`
                : `Minutes ${row.from_minute}–${(row.from_minute ?? 0) + 5} (${row.taught ? "learned from" : "held out"})`}
            </strong>
            <dl className="score-list">
              <dt>Correct names</dt>
              <dd>{pair("correct")}</dd>
              <dt className="danger-text">Wrong names</dt>
              <dd>{pair("wrong")}</dd>
              <dt>“Could be A or B”</dt>
              <dd>{pair("could_be_a_or_b")}</dd>
              <dt>Unknown</dt>
              <dd>{pair("unknown")}</dd>
            </dl>
          </div>
        );
      })}
      {!result.meetings?.length && <p className="muted">No other meeting has these people confirmed by name yet.</p>}
    </div>
  );
}
