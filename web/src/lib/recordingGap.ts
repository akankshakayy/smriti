/**
 * Notices when a recording misses sound (plan 12.10).
 *
 * A sleeping laptop, a locked phone or another app taking the microphone stops the
 * sound without any error: on 30-Dec 24 minutes of a meeting were missing and nothing
 * said so. The audio clock runs only while sound is really processed, so the wall clock
 * running ahead of it is the time that was missed. A busy page only delays ticks; its
 * audio clock catches up, and that is not a gap.
 */

/** Shorter than this is not worth a warning. */
export const GAP_MS = 5_000;

export type GapReason = "slept" | "no_sound" | "stopped";

export interface Gap {
  /** Wall-clock ms; `end` undefined while nothing is recorded yet again. */
  start: number;
  end?: number;
  reason: GapReason;
}

export class GapDetector {
  private wall: number;
  private audio: number;
  /** Time missed since sound last kept up, and when that began. */
  private behind = 0;
  private since = 0;
  private slept = false;
  private open?: Gap;

  constructor(now: number, audioMs: number) {
    this.wall = now;
    this.audio = audioMs;
  }

  /** `audioMs`: the audio clock; `deaf`: the browser says the microphone gives nothing.
   *  Returns the gap when it is first noticed and again, with its end, when it is over. */
  tick(now: number, audioMs: number, deaf = false): Gap | undefined {
    const passed = Math.max(0, now - this.wall);
    const heard = deaf ? 0 : Math.max(0, audioMs - this.audio);
    const start = this.wall;
    this.wall = now;
    this.audio = audioMs;
    const missed = passed - heard;
    const keepsUp = heard >= passed / 2;

    if (missed > passed / 2 && passed > 0) {
      if (this.behind === 0) {
        this.since = start;
        this.slept = false;
      }
      this.behind += missed;
      if (missed >= GAP_MS) this.slept = true; // one long silence between two ticks
    } else if (keepsUp && this.behind > 0) {
      // Sound that arrives faster than time passes makes up for a delay.
      this.behind = Math.max(0, this.behind + Math.min(0, missed));
      if (this.open) return this.close(now - heard);
      if (missed > -passed / 2) this.behind = 0;
    }

    if (this.behind < GAP_MS) return undefined;
    // After a sleep the clock runs again at this very tick: the gap is already over.
    if (this.slept && !deaf && !this.open) {
      const gap: Gap = { start: this.since, end: this.since + this.behind, reason: "slept" };
      this.behind = 0;
      return gap;
    }
    if (!this.open) {
      this.open = { start: this.since, reason: "no_sound" };
      return { ...this.open };
    }
    return undefined;
  }

  private close(end: number): Gap {
    const gap = { ...this.open!, end: Math.max(end, this.open!.start) };
    this.open = undefined;
    this.behind = 0;
    return gap;
  }

  /** The microphone or the recorder ended for good: a gap runs from here. */
  stop(now: number): Gap {
    const gap: Gap = { start: this.open?.start ?? now, reason: "stopped" };
    this.open = undefined;
    this.behind = 0;
    return gap;
  }
}

/** "24 minutes", "1 minute", "20 seconds". */
export function missedText(ms: number): string {
  const minutes = Math.round(ms / 60_000);
  if (minutes >= 1) return `${minutes} minute${minutes === 1 ? "" : "s"}`;
  const seconds = Math.max(1, Math.round(ms / 1000));
  return `${seconds} second${seconds === 1 ? "" : "s"}`;
}
