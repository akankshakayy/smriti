/** A live estimate of how much of a recording is speech (voice enrollment, 10.12),
 *  from the microphone level ten times a second. The noise floor adapts: it drops at
 *  once to a quieter reading and creeps up slowly, so a fan or hum stops counting as
 *  speech. Short gaps between words (up to HANG_MS) still count. The server makes
 *  the real check with a voice activity detector; this only guides the person. */
export class SpeechMeter {
  static readonly MIN_LEVEL = 0.012;
  static readonly OVER_FLOOR = 3.5;
  static readonly HANG_MS = 300;

  speechMs = 0;
  private floor: number | null = null;
  private sinceVoiceMs = Infinity;

  /** Feed one reading (RMS of the waveform, 0..1) covering `ms`; true while speaking. */
  update(rms: number, ms: number): boolean {
    // Starts at the quiet threshold, so talking from the first moment still counts.
    this.floor = Math.min(rms, (this.floor ?? SpeechMeter.MIN_LEVEL) * 1.01 + 1e-5);
    const voiced = rms > Math.max(SpeechMeter.MIN_LEVEL, this.floor * SpeechMeter.OVER_FLOOR);
    this.sinceVoiceMs = voiced ? 0 : this.sinceVoiceMs + ms;
    const speaking = this.sinceVoiceMs <= SpeechMeter.HANG_MS;
    if (speaking) this.speechMs += ms;
    return speaking;
  }
}

export function rms(samples: Float32Array): number {
  let sum = 0;
  for (const v of samples) sum += v * v;
  return Math.sqrt(sum / (samples.length || 1));
}
