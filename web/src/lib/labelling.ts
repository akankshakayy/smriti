/** Labelling mode (plans 10.54-10.55): the answer key being edited, with undo and redo.
 *  Nothing here assumes a number of speakers: a line's speaker is a person (any Smriti
 *  user), a guest numbered for this meeting only, overlap, unsure or none. */

export type SpeakerKind = "person" | "guest" | "overlap" | "unsure" | "none";

export interface KeySpeaker {
  kind: SpeakerKind;
  user_id?: string;
  guest?: number;
}

export interface KeyLine {
  id: string;
  source: "mic" | "system";
  start_ms: number;
  end_ms: number;
  speaker: KeySpeaker;
  text: string;
  was?: string | null;
}

export type Range = [number, number];

export interface KeyState {
  lines: KeyLine[];
  labelled: Range[];
}

export interface History {
  present: KeyState;
  past: KeyState[];
  future: KeyState[];
  /** Bumped by every edit (autosave watches it). */
  revision: number;
}

export type Edit =
  | { type: "speaker"; ids: string[]; speaker: KeySpeaker }
  | { type: "times"; id: string; start_ms: number; end_ms: number }
  | { type: "text"; id: string; text: string }
  | { type: "add"; after?: string; source: "mic" | "system"; at_ms?: number }
  | { type: "delete"; id: string }
  | { type: "split"; id: string; word: number }
  | { type: "merge"; id: string }
  | { type: "label"; range: Range; on: boolean };

export type Action = Edit | { type: "undo" } | { type: "redo" } | { type: "reset"; state: KeyState };

const MAX_UNDO = 200;
const MIN_MS = 100;

let counter = 0;
export function newId(): string {
  counter += 1;
  return `n${Date.now().toString(36)}${counter.toString(36)}`;
}

export function sortLines(lines: KeyLine[]): KeyLine[] {
  return [...lines].sort((a, b) => a.start_ms - b.start_ms || a.source.localeCompare(b.source) || a.end_ms - b.end_ms);
}

export function mergeRanges(ranges: Range[]): Range[] {
  const sorted = ranges.filter(([s, e]) => e > s).sort((a, b) => a[0] - b[0]);
  const out: Range[] = [];
  for (const [s, e] of sorted) {
    const last = out[out.length - 1];
    if (last && s <= last[1]) last[1] = Math.max(last[1], e);
    else out.push([s, e]);
  }
  return out;
}

function removeRange(ranges: Range[], [s, e]: Range): Range[] {
  const out: Range[] = [];
  for (const [a, b] of ranges) {
    if (b <= s || a >= e) out.push([a, b]);
    else {
      if (a < s) out.push([a, s]);
      if (b > e) out.push([e, b]);
    }
  }
  return out;
}

/** Where a split at word `word` falls: proportional to the characters before it. */
export function splitPoint(line: KeyLine, word: number): { ms: number; left: string; right: string } | null {
  const words = line.text.trim().split(/\s+/).filter(Boolean);
  if (word <= 0 || word >= words.length) return null;
  const left = words.slice(0, word).join(" ");
  const right = words.slice(word).join(" ");
  const share = left.length / (left.length + right.length + 1);
  const ms = Math.round(line.start_ms + (line.end_ms - line.start_ms) * share);
  if (ms - line.start_ms < MIN_MS || line.end_ms - ms < MIN_MS) return null;
  return { ms, left, right };
}

export function apply(state: KeyState, edit: Edit): KeyState {
  const lines = state.lines;
  const index = (id: string) => lines.findIndex((l) => l.id === id);
  switch (edit.type) {
    case "speaker": {
      const ids = new Set(edit.ids);
      return { ...state, lines: lines.map((l) => (ids.has(l.id) ? { ...l, speaker: { ...edit.speaker } } : l)) };
    }
    case "times": {
      const start = Math.max(0, Math.round(edit.start_ms));
      const end = Math.round(edit.end_ms);
      if (end - start < MIN_MS) return state;
      return { ...state, lines: sortLines(lines.map((l) => (l.id === edit.id ? { ...l, start_ms: start, end_ms: end } : l))) };
    }
    case "text":
      return { ...state, lines: lines.map((l) => (l.id === edit.id ? { ...l, text: edit.text } : l)) };
    case "add": {
      const i = edit.after ? index(edit.after) : -1;
      const prev = i >= 0 ? lines[i] : undefined;
      const start = prev ? prev.end_ms : Math.max(0, Math.round(edit.at_ms ?? 0));
      const nextStart = lines.slice(i + 1).find((l) => l.source === (prev?.source ?? edit.source))?.start_ms;
      const end = nextStart !== undefined && nextStart - start >= MIN_MS ? Math.min(nextStart, start + 3000) : start + 2000;
      const line: KeyLine = { id: newId(), source: prev?.source ?? edit.source, start_ms: start, end_ms: end, speaker: { kind: "none" }, text: "" };
      return { ...state, lines: sortLines([...lines, line]) };
    }
    case "delete":
      return { ...state, lines: lines.filter((l) => l.id !== edit.id) };
    case "split": {
      const i = index(edit.id);
      if (i < 0) return state;
      const line = lines[i];
      const at = splitPoint(line, edit.word);
      if (!at) return state;
      const a: KeyLine = { ...line, end_ms: at.ms, text: at.left };
      const b: KeyLine = { ...line, id: newId(), start_ms: at.ms, text: at.right, speaker: { ...line.speaker } };
      return { ...state, lines: sortLines([...lines.slice(0, i), a, b, ...lines.slice(i + 1)]) };
    }
    case "merge": {
      // With the next line on the same track; the first line's speaker is kept.
      const i = index(edit.id);
      if (i < 0) return state;
      const line = lines[i];
      const j = lines.findIndex((l, k) => k > i && l.source === line.source);
      if (j < 0) return state;
      const next = lines[j];
      const merged: KeyLine = {
        ...line,
        end_ms: Math.max(line.end_ms, next.end_ms),
        text: [line.text, next.text].filter(Boolean).join(" "),
      };
      return { ...state, lines: lines.filter((_, k) => k !== j).map((l, k) => (k === i ? merged : l)) };
    }
    case "label":
      return {
        ...state,
        labelled: edit.on ? mergeRanges([...state.labelled, edit.range]) : removeRange(state.labelled, edit.range),
      };
  }
}

export function start(state: KeyState): History {
  return { present: state, past: [], future: [], revision: 0 };
}

export function reducer(history: History, action: Action): History {
  switch (action.type) {
    case "undo": {
      const prev = history.past[history.past.length - 1];
      if (!prev) return history;
      return { present: prev, past: history.past.slice(0, -1), future: [history.present, ...history.future], revision: history.revision + 1 };
    }
    case "redo": {
      const next = history.future[0];
      if (!next) return history;
      return { present: next, past: [...history.past, history.present], future: history.future.slice(1), revision: history.revision + 1 };
    }
    case "reset":
      return start(action.state);
    default: {
      const present = apply(history.present, action);
      if (present === history.present) return history;
      return { present, past: [...history.past, history.present].slice(-MAX_UNDO), future: [], revision: history.revision + 1 };
    }
  }
}

/** The lowest guest number not used yet. */
export function nextGuest(lines: KeyLine[]): number {
  const used = new Set(lines.filter((l) => l.speaker.kind === "guest").map((l) => l.speaker.guest));
  let n = 1;
  while (used.has(n)) n += 1;
  return n;
}

export function guestsUsed(lines: KeyLine[]): number[] {
  return [...new Set(lines.filter((l) => l.speaker.kind === "guest" && l.speaker.guest).map((l) => l.speaker.guest as number))].sort((a, b) => a - b);
}

export function sameSpeaker(a: KeySpeaker, b: KeySpeaker): boolean {
  return a.kind === b.kind && (a.user_id ?? null) === (b.user_id ?? null) && (a.guest ?? null) === (b.guest ?? null);
}

export function isLabelled(ranges: Range[], start: number, end: number): boolean {
  return ranges.some(([s, e]) => s <= start && end <= e);
}

/** "1:23.4" or "0:01:23.4" or "83.4" → ms; null when not a time. */
export function parseClock(value: string): number | null {
  const m = value.trim().match(/^(?:(\d+):)?(?:(\d+):)?(\d+(?:\.\d+)?)$/);
  if (!m) return null;
  const parts = [m[1], m[2], m[3]].filter((x) => x !== undefined).map(Number);
  return Math.round(parts.reduce((acc, p) => acc * 60 + p, 0) * 1000);
}

export function clock(ms: number): string {
  const total = Math.max(0, ms) / 1000;
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = (total % 60).toFixed(1).padStart(4, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`;
}

/** What the API takes (the "was" hint is not stored). */
export function toPayload(state: KeyState, base: number | null) {
  return {
    lines: state.lines.map(({ was: _was, ...l }) => l),
    labelled: state.labelled,
    base_number: base,
  };
}
