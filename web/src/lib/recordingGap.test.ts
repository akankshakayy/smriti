import { expect, it } from "vitest";

import { GapDetector, missedText, type Gap } from "./recordingGap";

const T0 = 1_000_000;
/** Ticks every 100 ms; `heard(t)` = the audio clock at that moment. */
function run(d: GapDetector, from: number, to: number, heard: (t: number) => number, deaf = false): Gap[] {
  const out: Gap[] = [];
  for (let t = from; t <= to; t += 100) {
    const g = d.tick(T0 + t, heard(t), deaf);
    if (g) out.push(g);
  }
  return out;
}

it("finds a sleep of 24 minutes the moment the page wakes", () => {
  const d = new GapDetector(T0, 0);
  expect(run(d, 100, 60_000, (t) => t)).toEqual([]);
  const slept = 24 * 60_000;
  const gap = d.tick(T0 + 60_000 + slept, 60_020);
  expect(gap).toMatchObject({ start: T0 + 60_000, reason: "slept" });
  expect(gap!.end! - gap!.start).toBeCloseTo(slept, -2);
  expect(run(d, 60_100 + slept, 90_000 + slept, (t) => t - slept)).toEqual([]);
});

it("is quiet when the page was only busy and the sound carried on", () => {
  const d = new GapDetector(T0, 0);
  run(d, 100, 10_000, (t) => t);
  expect(d.tick(T0 + 68_000, 68_000)).toBeUndefined();
  expect(run(d, 68_100, 80_000, (t) => t)).toEqual([]);
});

it("is quiet when a hidden tab ticks once a second or once a minute", () => {
  const d = new GapDetector(T0, 0);
  for (let t = 1000; t < 60_000; t += 1000) expect(d.tick(T0 + t, t)).toBeUndefined();
  for (let t = 120_000; t < 900_000; t += 60_000) expect(d.tick(T0 + t, t)).toBeUndefined();
});

it("is quiet with an audio clock that moves in coarse steps", () => {
  const d = new GapDetector(T0, 0);
  expect(run(d, 100, 120_000, (t) => Math.floor(t / 250) * 250)).toEqual([]);
});

it("warns while the microphone gives nothing, and says when it is back", () => {
  const d = new GapDetector(T0, 0);
  run(d, 100, 10_000, (t) => t);
  const open = run(d, 10_100, 40_000, (t) => t, true);
  expect(open).toEqual([{ start: T0 + 10_000, reason: "no_sound" }]);
  const closed = run(d, 40_100, 50_000, (t) => t);
  expect(closed).toHaveLength(1);
  expect(closed[0]).toMatchObject({ start: T0 + 10_000, end: T0 + 40_000 });
});

it("warns when the audio clock stands still without an error (iPhone interruption)", () => {
  const d = new GapDetector(T0, 0);
  run(d, 100, 10_000, (t) => t);
  expect(run(d, 10_100, 20_000, () => 10_000)).toEqual([{ start: T0 + 10_000, reason: "no_sound" }]);
});

it("puts the length in words", () => {
  expect(missedText(24 * 60_000 + 5000)).toBe("24 minutes");
  expect(missedText(65_000)).toBe("1 minute");
  expect(missedText(20_000)).toBe("20 seconds");
});
