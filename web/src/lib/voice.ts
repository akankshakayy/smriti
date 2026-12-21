/** Voice commands in the browser (plans 18.9-18.11).
 *
 *  - Never always-on: the microphone opens only when the app has just asked something
 *    or the person taps the mic, and closes as soon as the command ends.
 *  - Voice activity detection runs here: listening ends after a pause, or gives up when
 *    nobody speaks.
 *  - The command goes to Smriti's own on-prem recognizer as a 16 kHz WAV. The browser's
 *    speech recognition is never used: it sends audio to Google.
 *  - Replies are spoken with the device's own voices only (`localService`). A voice that
 *    is a network service (e.g. Chrome's "Google हिन्दी") would send the text away, so it
 *    is skipped, and the reply is shown as text only. */

import { SpeechMeter, rms } from "./speech";
import { RATE, concat, encodeWav, resample } from "./recording";

export type Expect = "nothing" | "yes_no" | "meeting_name" | "meeting_type";

export interface Listening {
  /** 0..1 microphone level, for the listening indicator. */
  onLevel?: (level: number, speaking: boolean) => void;
  /** Give up if nobody starts speaking within this time. */
  startTimeoutMs?: number;
  /** A pause this long after speech ends the command. */
  endSilenceMs?: number;
  maxMs?: number;
  signal?: AbortSignal;
  /** An already open microphone (a running recording): not closed afterwards. */
  stream?: MediaStream;
  /** Speech longer than this is not a command (talk in a meeting): dropped, not sent. */
  dropLongerMs?: number;
}

export interface Heard {
  /** The command as a 16 kHz mono WAV; null when nobody spoke (or it was too long). */
  wav: Blob | null;
  speechMs: number;
  tooLong?: boolean;
}

/** Listen for one command. Opens the microphone (unless given one) and closes it. */
export async function listenOnce(opts: Listening = {}): Promise<Heard> {
  const startTimeoutMs = opts.startTimeoutMs ?? 6000;
  const endSilenceMs = opts.endSilenceMs ?? 800;
  const maxMs = opts.maxMs ?? 8000;
  const own = !opts.stream;
  const stream =
    opts.stream ??
    (await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    }));
  const ctx = new AudioContext();
  const source = ctx.createMediaStreamSource(stream);
  // ScriptProcessor is deprecated but everywhere; a command is a few seconds.
  const node = ctx.createScriptProcessor(2048, 1, 1);
  const meter = new SpeechMeter();
  const parts: Float32Array[] = [];
  const pre: Float32Array[] = []; // the half second before speech starts
  let started = false;
  let silentMs = 0;
  let elapsedMs = 0;
  try {
    return await new Promise<Heard>((resolve) => {
      const finish = () => {
        node.onaudioprocess = null;
        if (!started) return resolve({ wav: null, speechMs: 0 });
        const samples = resample(concat(parts), ctx.sampleRate, RATE);
        resolve({ wav: encodeWav(samples, RATE), speechMs: meter.speechMs });
      };
      opts.signal?.addEventListener("abort", () => {
        started = false;
        finish();
      });
      node.onaudioprocess = (e) => {
        const block = new Float32Array(e.inputBuffer.getChannelData(0));
        const ms = (block.length / ctx.sampleRate) * 1000;
        elapsedMs += ms;
        const level = rms(block);
        const speaking = meter.update(level, ms);
        opts.onLevel?.(Math.min(1, level * 8), speaking);
        if (!started) {
          pre.push(block);
          while (pre.length * ms > 500) pre.shift();
          if (speaking) {
            started = true;
            parts.push(...pre);
          } else if (elapsedMs > startTimeoutMs) return finish();
          return;
        }
        parts.push(block);
        if (opts.dropLongerMs && meter.speechMs > opts.dropLongerMs) {
          node.onaudioprocess = null;
          return resolve({ wav: null, speechMs: meter.speechMs, tooLong: true });
        }
        silentMs = speaking ? 0 : silentMs + ms;
        if (silentMs >= endSilenceMs || elapsedMs >= maxMs) finish();
      };
      source.connect(node);
      node.connect(ctx.destination);
    });
  } finally {
    source.disconnect();
    node.disconnect();
    void ctx.close();
    if (own) stream.getTracks().forEach((t) => t.stop());
  }
}

const DEVANAGARI = /[\u0900-\u097F]/;

/** "hi" for Devanagari text, else "en". */
export function languageOf(text: string): "hi" | "en" {
  return DEVANAGARI.test(text) ? "hi" : "en";
}

/** The device's own voice for a language (never a network voice), or null. */
export function localVoice(lang: "hi" | "en", voices: SpeechSynthesisVoice[]): SpeechSynthesisVoice | null {
  const own = voices.filter((v) => v.localService);
  const exact = lang === "hi" ? ["hi-IN"] : ["en-IN", "en-GB", "en-US"];
  for (const tag of exact) {
    const v = own.find((x) => x.lang.replace("_", "-").toLowerCase() === tag.toLowerCase());
    if (v) return v;
  }
  return own.find((v) => v.lang.toLowerCase().startsWith(lang)) ?? null;
}

let recordingNow = false;
/** Set by the recorder (18.11): while a meeting is recorded Smriti never speaks (its
 *  voice would be in the recording); everything stays on screen as text. */
export function setRecordingActive(on: boolean): void {
  recordingNow = on;
  if (on) stopSpeaking();
}
export const isRecordingActive = (): boolean => recordingNow;

/** Speak `text` with a device voice; resolves when done (at once if none fits, or
 *  while a recording runs). The text is always shown on screen too, by the caller. */
export function speak(text: string): Promise<boolean> {
  const synth = typeof window !== "undefined" ? window.speechSynthesis : undefined;
  if (!synth || !text.trim() || recordingNow) return Promise.resolve(false);
  const voice = localVoice(languageOf(text), synth.getVoices());
  if (!voice) return Promise.resolve(false);
  return new Promise((resolve) => {
    const u = new SpeechSynthesisUtterance(text);
    u.voice = voice;
    u.lang = voice.lang;
    u.rate = 1.05;
    u.onend = () => resolve(true);
    u.onerror = () => resolve(false);
    synth.cancel();
    synth.speak(u);
  });
}

export function stopSpeaking(): void {
  if (typeof window !== "undefined") window.speechSynthesis?.cancel();
}

/** Romanized-ish lower case without marks, for comparing a spoken name with a title. */
function plain(text: string): string {
  return text
    .normalize("NFKD")
    .toLowerCase()
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/[^\p{L}\p{N}]+/gu, " ")
    .trim();
}

function distance(a: string, b: string): number {
  const prev = Array.from({ length: b.length + 1 }, (_, i) => i);
  for (let i = 1; i <= a.length; i++) {
    let diag = prev[0];
    prev[0] = i;
    for (let j = 1; j <= b.length; j++) {
      const keep = prev[j];
      prev[j] = Math.min(prev[j] + 1, prev[j - 1] + 1, diag + (a[i - 1] === b[j - 1] ? 0 : 1));
      diag = keep;
    }
  }
  return prev[b.length];
}

/** Whether a spoken name is the meeting's title (spelling slips allowed, not a
 *  different meeting): at least 85% of the title's letters right. */
export function sameName(spoken: string, title: string): boolean {
  const a = plain(spoken);
  const b = plain(title);
  if (!a || !b) return false;
  return 1 - distance(a, b) / Math.max(a.length, b.length) >= 0.85;
}

/** The meeting title inside a confirmation card's text: Delete “X” and … */
export function quotedTitle(text: string): string | null {
  const m = /“([^”]+)”/.exec(text);
  return m ? m[1] : null;
}
