/** One recording out of a MediaRecorder's chunks (voice enrollment, 10.41).
 *
 *  However the browser hands the audio over (one chunk at the end, a chunk every
 *  second, or, on some phones, pieces that each start a new file), the person gets ONE
 *  recording: every chunk is decoded and the audio joined in order, mixed to mono,
 *  resampled to 16 kHz (what the server works at) and written as a single WAV file.
 *  A WAV states its length, so the preview shows the full duration (MediaRecorder's
 *  WebM does not), and the server measures speech across all of it. Longer than
 *  `maxSeconds`: trimmed at the end, never split. */

export const RATE = 16000;

/** Decoded audio: one Float32Array per channel at `sampleRate`. */
export interface Pcm {
  channels: Float32Array[];
  sampleRate: number;
}

export type Decode = (data: ArrayBuffer) => Promise<Pcm>;

export interface Joined {
  blob: Blob;
  /** Length of the joined recording, after trimming. */
  seconds: number;
  /** Length before trimming (what was recorded). */
  recordedSeconds: number;
  trimmed: boolean;
}

/** The browser's decoder (Chrome, Safari, Firefox: WebM/Opus, MP4/AAC, Ogg). */
export const browserDecode: Decode = async (data) => {
  const Ctx: typeof AudioContext | undefined =
    window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
  if (!Ctx) throw new Error("no audio decoder");
  const context = new Ctx();
  try {
    // The callback form too: older Safari has no promise from decodeAudioData.
    const buffer = await new Promise<AudioBuffer>((resolve, reject) => {
      const p = context.decodeAudioData(data, resolve, reject);
      if (p && typeof p.then === "function") p.then(resolve, reject);
    });
    const channels = Array.from({ length: buffer.numberOfChannels }, (_, i) => buffer.getChannelData(i));
    return { channels, sampleRate: buffer.sampleRate };
  } finally {
    void context.close?.().catch(() => undefined);
  }
};

export function toMono(pcm: Pcm): Float32Array {
  const [first, ...rest] = pcm.channels;
  if (!first) return new Float32Array(0);
  if (!rest.length) return first;
  const out = new Float32Array(first.length);
  for (const ch of pcm.channels) for (let i = 0; i < out.length; i++) out[i] += (ch[i] ?? 0) / pcm.channels.length;
  return out;
}

/** Linear-interpolation resampling (speech, 16 kHz: plenty for a voiceprint). */
export function resample(samples: Float32Array, from: number, to: number = RATE): Float32Array {
  if (from === to || !samples.length) return samples;
  const length = Math.max(1, Math.round((samples.length * to) / from));
  const out = new Float32Array(length);
  const step = from / to;
  for (let i = 0; i < length; i++) {
    const x = i * step;
    const a = Math.floor(x);
    const b = Math.min(a + 1, samples.length - 1);
    out[i] = samples[a] + (samples[b] - samples[a]) * (x - a);
  }
  return out;
}

export function concat(parts: Float32Array[]): Float32Array {
  const out = new Float32Array(parts.reduce((n, p) => n + p.length, 0));
  let at = 0;
  for (const p of parts) {
    out.set(p, at);
    at += p.length;
  }
  return out;
}

/** 16-bit PCM mono WAV. */
export function encodeWav(samples: Float32Array, rate: number = RATE): Blob {
  const buffer = new ArrayBuffer(44 + samples.length * 2);
  const v = new DataView(buffer);
  const text = (at: number, s: string) => [...s].forEach((c, i) => v.setUint8(at + i, c.charCodeAt(0)));
  text(0, "RIFF");
  v.setUint32(4, 36 + samples.length * 2, true);
  text(8, "WAVE");
  text(12, "fmt ");
  v.setUint32(16, 16, true);
  v.setUint16(20, 1, true); // PCM
  v.setUint16(22, 1, true); // mono
  v.setUint32(24, rate, true);
  v.setUint32(28, rate * 2, true);
  v.setUint16(32, 2, true);
  v.setUint16(34, 16, true);
  text(36, "data");
  v.setUint32(40, samples.length * 2, true);
  for (let i = 0; i < samples.length; i++) {
    const s = Math.max(-1, Math.min(1, samples[i]));
    v.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  return new Blob([buffer], { type: "audio/wav" });
}

async function decodeTo16k(blob: Blob, decode: Decode): Promise<Float32Array> {
  const pcm = await decode(await blob.arrayBuffer());
  return resample(toMono(pcm), pcm.sampleRate);
}

/** One WAV recording from all of `chunks` (in order), at most `maxSeconds` long.
 *
 *  The chunks are first decoded together (a normal recording: the first chunk holds
 *  the header, the rest continue it). If that yields clearly less audio than was
 *  recorded (`elapsedSeconds`), the browser cut the recording into pieces that are
 *  files of their own: each is decoded and they are joined in order. Whichever gives
 *  more audio is used. Null only if nothing could be decoded. */
export async function joinRecording(
  chunks: Blob[],
  type: string,
  maxSeconds: number,
  elapsedSeconds: number,
  decode: Decode = browserDecode,
): Promise<Joined | null> {
  if (!chunks.length) return null;
  let audio: Float32Array | null = null;
  try {
    audio = await decodeTo16k(new Blob(chunks, { type }), decode);
  } catch {
    audio = null;
  }
  const short = (a: Float32Array | null) => !a || a.length / RATE < elapsedSeconds - 2;
  if (chunks.length > 1 && short(audio)) {
    // Each piece on its own; a piece that is only a continuation fails and is skipped
    // (its audio is in the joined decode above, if that worked).
    const pieces: Float32Array[] = [];
    for (const chunk of chunks) {
      try {
        pieces.push(await decodeTo16k(new Blob([chunk], { type }), decode));
      } catch {
        /* a continuation, not a file of its own */
      }
    }
    const joined = concat(pieces);
    if (joined.length > (audio?.length ?? 0)) audio = joined;
  }
  if (!audio || !audio.length) return null;
  const recordedSeconds = audio.length / RATE;
  const limit = Math.floor(maxSeconds * RATE);
  const trimmed = audio.length > limit;
  const kept = trimmed ? audio.subarray(0, limit) : audio;
  return { blob: encodeWav(kept), seconds: kept.length / RATE, recordedSeconds, trimmed };
}

export function formatLength(seconds: number): string {
  const s = Math.round(seconds);
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}
