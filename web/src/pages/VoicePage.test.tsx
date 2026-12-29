import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { VoiceConsent, VoiceStatus, VoiceVersion } from "../api/types";
import { VoicePage } from "./VoicePage";

const PROMPT = "Tell us your name, your team, what you do and what you're working on these days.";
const CONSENT: VoiceConsent = {
  version: "2026-11-draft", text: "[decide: compliance - draft consent text]\nI agree.", prompt: PROMPT,
  enabled: true, min_speech_seconds: 30, target_speech_seconds: 40, max_seconds: 120, max_recordings: 2,
};  // prettier-ignore
const NONE: VoiceStatus = {
  enabled: true, enrolled: false, consent_version: null, consent_at: null, enrolled_at: null, updated_at: null,
  learned_meetings: 0, enrolled_seconds: null, recordings: 0, last_enrollment: null,
};  // prettier-ignore
const ENROLLED: VoiceStatus = {
  ...NONE, enrolled: true, consent_version: "2026-11-draft", consent_at: "2026-11-27T10:00:00Z",
  enrolled_at: "2026-11-27T10:01:00Z", learned_meetings: 2, enrolled_seconds: 38.2, recordings: 1,
  last_enrollment: { status: "done", kind: "replace", error: null, created_at: "2026-11-27T10:00:00Z", finished_at: "2026-11-27T10:01:00Z" },
};  // prettier-ignore

function serve(status: VoiceStatus, consent: VoiceConsent = CONSENT) {
  const calls: { url: string; method: string; body?: BodyInit | null }[] = [];
  vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    calls.push({ url, method: init?.method ?? "GET", body: init?.body });
    const body = url.endsWith("/consent") ? consent : init?.method === "DELETE" ? NONE : status;
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  }));
  return calls;
}  // prettier-ignore

/** A microphone, a recorder and an analyser: `level` while talking, with a short pause
 *  between words every other reading (as real speech has). */
function fakeMedia(level: number) {
  let tick = 0;
  class FakeRecorder {
    mimeType = "audio/webm";
    ondataavailable: ((e: { data: Blob }) => void) | null = null;
    onstop: (() => void) | null = null;
    start() {}
    stop() {
      this.ondataavailable?.({ data: new Blob(["voice"], { type: "audio/webm" }) });
      this.onstop?.();
    }
  }
  class FakeContext {
    createAnalyser() {
      return { fftSize: 4, getFloatTimeDomainData: (a: Float32Array) => a.fill(tick++ % 2 ? level : 0.001) };
    }
    createMediaStreamSource() {
      return { connect: () => undefined };
    }
    close() {
      return Promise.resolve();
    }
  }
  vi.stubGlobal("MediaRecorder", FakeRecorder);
  vi.stubGlobal("AudioContext", FakeContext);
  Object.defineProperty(navigator, "mediaDevices", {
    configurable: true,
    value: { getUserMedia: () => Promise.resolve({ getTracks: () => [{ stop: () => undefined }] }) },
  });
  URL.createObjectURL = () => "blob:clip";
}  // prettier-ignore

describe("VoicePage", () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("asks for free speech, not reading, and records only after agreeing", async () => {
    serve(NONE);
    render(<VoicePage />);
    expect(await screen.findByText(/decide: compliance/)).toBeInTheDocument();
    expect(screen.getByText(PROMPT)).toBeInTheDocument();
    expect(screen.getByText(/Talk; do not read/)).toBeInTheDocument();
    expect(screen.getByText("Not enrolled.")).toBeInTheDocument();
    expect(screen.queryByLabelText("Second recording")).toBeNull();
    const start = screen.getByRole("button", { name: /Start recording/ });
    expect(start).toBeDisabled();
    await userEvent.click(screen.getByRole("checkbox"));
    expect(start).toBeEnabled();
  });

  it("counts the speech it hears and saves only after 30 s of it", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    fakeMedia(0.3);
    const calls = serve(NONE);
    render(<VoicePage />);
    await user.click(await screen.findByRole("checkbox"));
    await user.click(screen.getByRole("button", { name: /Start recording/ }));
    await screen.findByText(/Recording · 0:00/);
    await act(async () => void vi.advanceTimersByTime(12_000));
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent(/Recording · 0:1\d \(up to 2:00\) · hearing you/));
    await user.click(screen.getByRole("button", { name: /Stop/ }));
    expect(await screen.findByRole("button", { name: /Use this recording/ })).toBeDisabled();
    expect(screen.getByText(/keep talking/)).toBeInTheDocument();

    await user.click(await screen.findByRole("button", { name: /Record again/ }));
    await screen.findByText(/Recording · 0:00/);
    await act(async () => void vi.advanceTimersByTime(41_000));
    expect(screen.getByText(/Speech heard: 4\d s of at least 30 s \(aim for 40 s\) · enough/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Stop/ }));
    await user.click(await screen.findByRole("button", { name: /Use this recording/ }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST")).toBe(true));
    const form = calls.find((c) => c.method === "POST")!.body as FormData;
    expect(form.get("kind")).toBe("replace");
    expect(form.get("agree")).toBe("true");
  });

  it.each([
    [35, ["H35"], "0:35", false],
    [78, ["H25", "H25", "H25", "H3"], "1:18", false], // pieces that are each a file: still one recording
    [120, Array.from({ length: 120 }, (_, i) => (i ? "C1" : "H1")), "2:00", false],
    [150, Array.from({ length: 150 }, (_, i) => (i ? "C1" : "H1")), "2:00", true],
  ] as const)("uploads a %i s recording as ONE WAV of its full length (10.41)", async (seconds, pieces, shown, trimmed) => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    fakeMedia(0.3);
    // The recorder hands over these chunks; the browser's decoder reads one file at a time.
    class ChunkRecorder {
      mimeType = "audio/webm";
      timeslice?: number;
      ondataavailable: ((e: { data: Blob }) => void) | null = null;
      onstop: (() => void) | null = null;
      start(ms?: number) {
        this.timeslice = ms;
      }
      stop() {
        pieces.forEach((t) => this.ondataavailable?.({ data: new Blob([t], { type: "audio/webm" }) }));
        this.onstop?.();
      }
    }
    const Base = window.AudioContext as unknown as new () => object;
    class DecodingContext extends Base {
      async decodeAudioData(data: ArrayBuffer) {
        const parts = new TextDecoder().decode(data).match(/[HC]\d+/g) ?? [];
        if (parts[0]?.[0] !== "H") throw new Error("not a file");
        let total = Number(parts[0].slice(1));
        for (const p of parts.slice(1)) {
          if (p[0] === "H") break;
          total += Number(p.slice(1));
        }
        const samples = new Float32Array(total * 16000);
        return { numberOfChannels: 1, sampleRate: 16000, getChannelData: () => samples };
      }
    }
    vi.stubGlobal("MediaRecorder", ChunkRecorder);
    vi.stubGlobal("AudioContext", DecodingContext);
    const calls = serve(NONE);
    render(<VoicePage />);
    await user.click(await screen.findByRole("checkbox"));
    await user.click(screen.getByRole("button", { name: /Start recording/ }));
    await screen.findByText(/Recording · 0:00/);
    await act(async () => void vi.advanceTimersByTime(Math.min(seconds, 119) * 1000));
    if (seconds < 120) await user.click(screen.getByRole("button", { name: /Stop/ }));
    else await act(async () => void vi.advanceTimersByTime(2_000)); // stops by itself at 2:00
    const use = await screen.findByRole("button", { name: /Use this recording/ });
    expect(screen.getByText((_, el) => el?.tagName === "SPAN" && el.textContent?.startsWith(`Your recording: ${shown}`) === true)).toBeInTheDocument();
    expect(screen.queryByText(/trimmed to the first 2:00/) !== null).toBe(trimmed);
    await user.click(use);
    await waitFor(() => expect(calls.some((c) => c.method === "POST")).toBe(true));
    const posts = calls.filter((c) => c.method === "POST");
    expect(posts).toHaveLength(1); // one recording, never parts
    const file = (posts[0].body as FormData).get("file") as File;
    expect(file.type).toBe("audio/wav");
    const v = new DataView(await file.arrayBuffer());
    expect(v.getUint32(40, true) / 2 / 16000).toBeCloseTo(trimmed ? 120 : seconds, 1);
  });

  it("silence does not count as speech", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    fakeMedia(0.001);
    serve(NONE);
    render(<VoicePage />);
    await user.click(await screen.findByRole("checkbox"));
    await user.click(screen.getByRole("button", { name: /Start recording/ }));
    await screen.findByText(/Recording · 0:00/);
    await act(async () => void vi.advanceTimersByTime(45_000));
    await user.click(screen.getByRole("button", { name: /Stop/ }));
    expect(await screen.findByText(/Speech heard: 0 s/)).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: /Use this recording/ })).toBeDisabled();
  });

  it("offers an optional second recording on another device, sent as an addition", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    fakeMedia(0.3);
    const calls = serve(ENROLLED);
    render(<VoicePage />);
    expect(await screen.findByText(/From 1 recording, 38 s of speech/)).toBeInTheDocument();
    const card = screen.getByLabelText("Second recording");
    await user.click(screen.getByRole("checkbox"));
    await user.click(screen.getByRole("button", { name: /Record on this device/ }));
    await screen.findByText(/Recording · 0:00/);
    await act(async () => void vi.advanceTimersByTime(35_000));
    await user.click(screen.getByRole("button", { name: /Stop/ }));
    const add = await screen.findByRole("button", { name: /Add this recording/ });
    expect(card).toHaveTextContent(/Speech heard: 3\d s/);
    await user.click(add);
    await waitFor(() => expect(calls.some((c) => c.method === "POST")).toBe(true));
    expect((calls.find((c) => c.method === "POST")!.body as FormData).get("kind")).toBe("add");
  });

  it("hides the second recording once the voiceprint has two, and deletes at once", async () => {
    const calls = serve({ ...ENROLLED, recordings: 2 });
    render(<VoicePage />);
    expect(await screen.findByText(/2 recordings \(different devices\)/)).toBeInTheDocument();
    expect(screen.queryByLabelText("Second recording")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: /Delete my voiceprint/ }));
    await userEvent.click(within(screen.getByRole("dialog", { name: "Delete your voiceprint?" })).getByRole("button", { name: "Delete voiceprint" }));
    await waitFor(() => expect(calls.at(-1)).toMatchObject({ method: "DELETE" }));
    expect(await screen.findByText("Not enrolled.")).toBeInTheDocument();
  });

  it("plays the recording back before anything is sent", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    fakeMedia(0.3);
    const calls = serve(NONE);
    render(<VoicePage />);
    await user.click(await screen.findByRole("checkbox"));
    await user.click(screen.getByRole("button", { name: /Start recording/ }));
    await screen.findByText(/Recording · 0:00/);
    await act(async () => void vi.advanceTimersByTime(41_000));
    await user.click(screen.getByRole("button", { name: /Stop/ }));
    expect(await screen.findByText(/Listen to it before saving it/)).toBeInTheDocument();
    expect(screen.getByLabelText("Your recording")).toHaveAttribute("src", "blob:clip");
    expect(calls.some((c) => c.method === "POST")).toBe(false);
  });

  it("says the last recording was accepted", async () => {
    const done = { ...ENROLLED.last_enrollment!, quality: "accepted" as const, quality_metrics: { speech_seconds: 38.2 } };
    serve({ ...ENROLLED, last_enrollment: done });
    render(<VoicePage />);
    const status = await screen.findByText(/Last recording:/);
    expect(status).toHaveTextContent("Last recording: Accepted (38 s of speech). It was deleted once your voiceprint was made.");
  });

  it("gives a clear reason to record again", async () => {
    const failed = {
      status: "failed" as const, kind: "replace" as const, quality: "too_noisy" as const,
      error: "Too noisy: there was a lot of background sound. Record again somewhere quieter.",
      created_at: "2026-11-27T10:00:00Z", finished_at: "2026-11-27T10:01:00Z",
    };  // prettier-ignore
    serve({ ...NONE, last_enrollment: failed });
    render(<VoicePage />);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/^Too noisy: there was a lot of background sound/);
    expect(alert).toHaveTextContent(/please record again/);
  });

  it("says to wait for a meeting, never to record again, after the voice model changed (10.73)", async () => {
    serve({ ...ENROLLED, waiting_for_meeting: true });
    render(<VoicePage />);
    expect(await screen.findByText(/You don't need to record again/)).toBeInTheDocument();
    expect(screen.queryByText(/refined from/)).not.toBeInTheDocument();
  });

  it("says when enrollment is switched off", async () => {
    serve({ ...NONE, enabled: false }, { ...CONSENT, enabled: false });
    render(<VoicePage />);
    expect(await screen.findByText(/not switched on/)).toBeInTheDocument();
  });

  it("lists the voiceprint's versions and goes back to one after asking (10.38)", async () => {
    const versions: VoiceVersion[] = [
      { version: 2, change: "learned", created_at: "2026-12-05T10:00:00Z", current: true, restored_version: null, samples: 2, recordings: 1 },
      { version: 1, change: "enrolled", created_at: "2026-11-27T10:01:00Z", current: false, restored_version: null, samples: 1, recordings: 1 },
    ];  // prettier-ignore
    const calls: { url: string; method: string; body?: BodyInit | null }[] = [];
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      calls.push({ url, method: init?.method ?? "GET", body: init?.body });
      const body = url.endsWith("/consent") ? CONSENT : url.endsWith("/versions") ? versions
        : url.endsWith("/rollback") ? { ...ENROLLED, version: 3 } : { ...ENROLLED, version: 2 };
      return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
    }));  // prettier-ignore
    render(<VoicePage />);
    const history = await screen.findByRole("region", { name: "History" });
    expect(within(history).getByText(/Refined from a meeting where your name was confirmed/)).toBeInTheDocument();
    expect(within(history).getByText("Current")).toBeInTheDocument();
    await userEvent.click(within(history).getByRole("button", { name: /Go back to this version/ }));
    // Nothing happens until the person confirms.
    expect(calls.some((c) => c.url.endsWith("/rollback"))).toBe(false);
    await userEvent.click(await screen.findByRole("button", { name: "Go back" }));
    await waitFor(() => expect(calls.some((c) => c.url.endsWith("/rollback") && c.method === "POST")).toBe(true));
    const sent = calls.find((c) => c.url.endsWith("/rollback"));
    expect(JSON.parse(String(sent?.body))).toEqual({ version: 1 });
  });
});
