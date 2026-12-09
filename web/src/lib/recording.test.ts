import { RATE, type Decode, encodeWav, joinRecording, resample } from "./recording";

/** A stand-in for the browser's decoder, on synthetic chunks: "H<s>" starts a file
 *  holding <s> seconds, "C<s>" continues the file before it with <s> seconds more. Like
 *  a real decoder, a joined buffer is read as ONE file: it stops at the next "H" (a
 *  second file inside it is not seen), and a lone "C" cannot be decoded. */
const SOURCE_RATE = 48000;
const fakeDecode: Decode = async (data) => {
  const text = new TextDecoder().decode(data);
  const parts = text.match(/[HC]\d+(\.\d+)?/g) ?? [];
  const head = parts[0];
  if (!head || head[0] !== "H") throw new Error("not a file");
  let seconds = Number(head.slice(1));
  for (const p of parts.slice(1)) {
    if (p[0] === "H") break;
    seconds += Number(p.slice(1));
  }
  const samples = new Float32Array(Math.round(seconds * SOURCE_RATE)).fill(0.25);
  return { channels: [samples, samples], sampleRate: SOURCE_RATE };
};

/** One chunk per second, like the voice page's recorder (the first holds the header). */
function continuous(seconds: number): Blob[] {
  return Array.from({ length: seconds }, (_, i) => new Blob([`${i ? "C" : "H"}1`]));
}

async function wavSeconds(blob: Blob): Promise<number> {
  const v = new DataView(await blob.arrayBuffer());
  expect(new TextDecoder().decode(new Uint8Array(await blob.arrayBuffer()).slice(0, 4))).toBe("RIFF");
  return v.getUint32(40, true) / 2 / v.getUint32(24, true);
}

describe("joinRecording", () => {
  it.each([35, 78, 120])("joins a %i s recording of one-second chunks into one WAV of the full length", async (seconds) => {
    const joined = await joinRecording(continuous(seconds), "audio/webm", 120, seconds, fakeDecode);
    expect(joined).not.toBeNull();
    expect(joined!.blob.type).toBe("audio/wav");
    expect(joined!.seconds).toBeCloseTo(seconds, 2);
    expect(joined!.trimmed).toBe(false);
    expect(await wavSeconds(joined!.blob)).toBeCloseTo(seconds, 2);
  });

  it("joins a single chunk handed over at the end", async () => {
    const joined = await joinRecording([new Blob(["H78"])], "audio/webm", 120, 78, fakeDecode);
    expect(joined!.seconds).toBeCloseTo(78, 2);
  });

  it("joins pieces that are each a file of their own (the 'several ~25 s parts' case) into one", async () => {
    // A 78 s recording cut by the browser into files of 25 + 25 + 25 + 3 s.
    const chunks = ["H25", "H25", "H25", "H3"].map((t) => new Blob([t]));
    const joined = await joinRecording(chunks, "audio/mp4", 120, 78, fakeDecode);
    expect(joined!.seconds).toBeCloseTo(78, 2);
    expect(await wavSeconds(joined!.blob)).toBeCloseTo(78, 2);
  });

  it("joins mixed pieces: a file with continuations, then another file", async () => {
    const chunks = ["H20", "C20", "H20", "C18"].map((t) => new Blob([t]));
    const joined = await joinRecording(chunks, "audio/webm", 120, 78, fakeDecode);
    // Each file's first chunk decodes on its own; the joined decode gives the first 40 s.
    expect(joined!.seconds).toBeGreaterThanOrEqual(40);
  });

  it("trims a recording longer than the limit to the limit, never splits it", async () => {
    const joined = await joinRecording(continuous(150), "audio/webm", 120, 150, fakeDecode);
    expect(joined!.seconds).toBeCloseTo(120, 2);
    expect(joined!.recordedSeconds).toBeCloseTo(150, 2);
    expect(joined!.trimmed).toBe(true);
    expect(await wavSeconds(joined!.blob)).toBeCloseTo(120, 2);
  });

  it("gives null when nothing can be decoded, and for no chunks", async () => {
    const fail: Decode = () => Promise.reject(new Error("no decoder"));
    expect(await joinRecording([new Blob(["x"])], "audio/webm", 120, 35, fail)).toBeNull();
    expect(await joinRecording([], "audio/webm", 120, 0, fakeDecode)).toBeNull();
  });
});

describe("WAV and resampling", () => {
  it("resamples 48 kHz to 16 kHz and keeps the length", () => {
    expect(resample(new Float32Array(48000), 48000).length).toBe(RATE);
  });

  it("writes a 16-bit mono WAV header", async () => {
    const v = new DataView(await encodeWav(new Float32Array(RATE * 2)).arrayBuffer());
    expect([v.getUint16(22, true), v.getUint32(24, true), v.getUint16(34, true)]).toEqual([1, RATE, 16]);
    expect(v.getUint32(40, true)).toBe(RATE * 2 * 2);
  });
});
