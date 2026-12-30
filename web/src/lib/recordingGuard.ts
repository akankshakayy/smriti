/**
 * Keeps a running recording from ending unnoticed (plan 12.11). On 30-Dec a recorder ran
 * for 2 seconds and nobody noticed for 16 minutes: the warning was only on the page.
 */

/** A peak above this (-34 dBFS) shows the microphone is live: speech across a room is
 *  above it, the hiss of a muted or wrong microphone below. */
export const MIC_LIVE_LEVEL = 0.02;
/** Silent for this long after starting or continuing: warn at once. */
export const MIC_CHECK_MS = 4_000;

export type MicState = "checking" | "live" | "silent";

/** Listens to the first seconds of each recording part. */
export class MicCheck {
  state: MicState = "checking";

  constructor(private readonly startedAt: number) {}

  /** The new state when it changes, else undefined. A later sound clears the warning. */
  tick(now: number, level: number): MicState | undefined {
    if (this.state === "live") return undefined;
    if (level > MIC_LIVE_LEVEL) return (this.state = "live");
    if (this.state === "checking" && now - this.startedAt >= MIC_CHECK_MS) return (this.state = "silent");
    return undefined;
  }
}

/** Heard and felt by someone who is not looking at the page. */
export function soundAlarm(): void {
  try {
    navigator.vibrate?.([400, 200, 400]);
  } catch {
    // not on this device
  }
  try {
    const context = new AudioContext();
    const tone = context.createOscillator();
    const volume = context.createGain();
    volume.gain.value = 0.2;
    tone.frequency.value = 880;
    tone.connect(volume).connect(context.destination);
    tone.onended = () => void context.close();
    tone.start();
    tone.stop(context.currentTime + 0.7);
  } catch {
    // The warning on the page and in the tab's title stay.
  }
}
