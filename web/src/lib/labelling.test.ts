import { describe, expect, it } from "vitest";
import {
  clock,
  guestsUsed,
  isLabelled,
  nextGuest,
  parseClock,
  reducer,
  splitPoint,
  start,
  toPayload,
  type KeyLine,
  type KeyState,
} from "./labelling";

function line(id: string, s: number, e: number, text = "", source: "mic" | "system" = "mic"): KeyLine {
  return { id, source, start_ms: s, end_ms: e, speaker: { kind: "none" }, text };
}

const base: KeyState = {
  lines: [line("a", 0, 4000, "one two three four"), line("b", 4000, 6000, "five"), line("c", 1000, 2000, "sys", "system"), line("d", 7000, 9000, "six")],
  labelled: [],
};

describe("labelling editor", () => {
  it("handles any number of speakers and guests", () => {
    const lines = Array.from({ length: 30 }, (_, i) => line(`l${i}`, i * 1000, i * 1000 + 900));
    let h = start({ lines, labelled: [] });
    lines.forEach((l, i) => {
      h = reducer(h, { type: "speaker", ids: [l.id], speaker: { kind: "guest", guest: i + 1 } });
    });
    expect(guestsUsed(h.present.lines)).toHaveLength(30);
    expect(nextGuest(h.present.lines)).toBe(31);
    h = reducer(h, { type: "speaker", ids: ["l4"], speaker: { kind: "person", user_id: "u1" } });
    expect(nextGuest(h.present.lines)).toBe(5);
  });

  it("splits at a word and merges back on the same track", () => {
    let h = start(base);
    h = reducer(h, { type: "speaker", ids: ["a"], speaker: { kind: "guest", guest: 2 } });
    h = reducer(h, { type: "split", id: "a", word: 2 });
    const [first, second] = h.present.lines.filter((l) => l.source === "mic");
    expect(first.text).toBe("one two");
    expect(second.text).toBe("three four");
    expect(first.end_ms).toBe(second.start_ms);
    expect(second.speaker).toEqual({ kind: "guest", guest: 2 });
    // Merge skips the system line between them in time.
    h = reducer(h, { type: "merge", id: first.id });
    const merged = h.present.lines.find((l) => l.id === "a")!;
    expect(merged.text).toBe("one two three four");
    expect(merged.end_ms).toBe(4000);
    expect(h.present.lines).toHaveLength(4);
    expect(splitPoint(line("x", 0, 1000, "one"), 1)).toBeNull();
  });

  it("adds, deletes and edits times and text, keeping order", () => {
    let h = start(base);
    h = reducer(h, { type: "add", after: "b", source: "mic" });
    const added = h.present.lines.find((l) => !["a", "b", "c", "d"].includes(l.id))!;
    expect(added.start_ms).toBe(6000);
    expect(added.end_ms).toBe(7000);
    h = reducer(h, { type: "times", id: "d", start_ms: 500, end_ms: 800 });
    expect(h.present.lines[0].id).toBe("a");
    expect(h.present.lines[1].id).toBe("d");
    h = reducer(h, { type: "times", id: "d", start_ms: 500, end_ms: 550 });
    expect(h.present.lines.find((l) => l.id === "d")!.end_ms).toBe(800); // too short: refused
    h = reducer(h, { type: "text", id: "b", text: "changed" });
    h = reducer(h, { type: "delete", id: "c" });
    expect(h.present.lines.map((l) => l.id)).not.toContain("c");
    expect(h.present.lines.find((l) => l.id === "b")!.text).toBe("changed");
  });

  it("undoes and redoes every edit", () => {
    let h = start(base);
    h = reducer(h, { type: "speaker", ids: ["a", "b"], speaker: { kind: "overlap" } });
    h = reducer(h, { type: "delete", id: "d" });
    h = reducer(h, { type: "undo" });
    expect(h.present.lines.map((l) => l.id)).toContain("d");
    h = reducer(h, { type: "undo" });
    expect(h.present.lines[0].speaker.kind).toBe("none");
    expect(reducer(h, { type: "undo" })).toBe(h); // nothing left
    h = reducer(h, { type: "redo" });
    expect(h.present.lines[0].speaker.kind).toBe("overlap");
    h = reducer(h, { type: "text", id: "a", text: "new" });
    expect(h.future).toHaveLength(0); // a new edit drops the redo stack
    expect(h.revision).toBe(6);
  });

  it("marks and unmarks fully labelled stretches", () => {
    let h = start(base);
    h = reducer(h, { type: "label", range: [0, 5000], on: true });
    h = reducer(h, { type: "label", range: [4000, 9000], on: true });
    expect(h.present.labelled).toEqual([[0, 9000]]);
    h = reducer(h, { type: "label", range: [2000, 3000], on: false });
    expect(h.present.labelled).toEqual([[0, 2000], [3000, 9000]]);
    expect(isLabelled(h.present.labelled, 3000, 8000)).toBe(true);
    expect(isLabelled(h.present.labelled, 1000, 4000)).toBe(false);
  });

  it("reads and writes times and builds the payload without hints", () => {
    expect(parseClock("1:23.5")).toBe(83500);
    expect(parseClock("0:01:23.5")).toBe(83500);
    expect(parseClock("83.5")).toBe(83500);
    expect(parseClock("abc")).toBeNull();
    expect(clock(83500)).toBe("1:23.5");
    expect(clock(3723400)).toBe("1:02:03.4");
    const payload = toPayload({ lines: [{ ...line("a", 0, 1000), was: "Speaker 1" }], labelled: [] }, 3);
    expect(payload.lines[0]).not.toHaveProperty("was");
    expect(payload.base_number).toBe(3);
  });
});
