import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { Conversation } from "../api/types";
import { CHUNK_MS, CLOUD_NOTICE_VERSION, MeetingRecorder, NOTICE_VERSION, inRoomAudio } from "./MeetingRecorder";

const base: Conversation = {
  id: "c1", title: "Room meeting", owner_id: "u1", meeting_type: "in_room", created_at: "2026-11-23T10:00:00Z",
  recording_completed_at: null, recording_consent_at: null, has_transcript: false, has_speakers: false,
  has_summary: false, pipeline_state: "awaiting_audio",
};

class FakeRecorder {
  static last: FakeRecorder;
  static isTypeSupported: (t: string) => boolean = (t) => t === "audio/webm;codecs=opus";
  mimeType = "audio/webm;codecs=opus";
  ondataavailable: ((e: { data: Blob }) => void) | null = null;
  onstop: (() => void) | null = null;
  timeslice?: number;
  constructor(public stream: MediaStream) {
    FakeRecorder.last = this;
  }
  start(timeslice: number) {
    this.timeslice = timeslice;
  }
  stop() {
    this.ondataavailable?.({ data: new Blob(["last"], { type: "audio/webm" }) });
    this.onstop?.();
  }
}

class FakeAudioContext {
  createAnalyser() {
    return { fftSize: 2048, getFloatTimeDomainData: (a: Float32Array) => a.fill(0.2) };
  }
  createMediaStreamSource() {
    return { connect: () => {} };
  }
  close() {
    return Promise.resolve();
  }
}

type Call = { url: string; method: string; headers: Record<string, string>; body?: unknown };

function mockBrowser(chunks: unknown = { chunks: [], total_bytes: 0, next_index: 0, finalized: false }, ui: unknown = {}) {
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      calls.push({ url, method: init?.method ?? "GET", headers: (init?.headers ?? {}) as Record<string, string>,
                   body: init?.body });  // prettier-ignore
      const body = url.endsWith("/chunks") ? chunks : url.endsWith("/settings/ui") ? ui : {};
      return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
    }),
  );
  const track = { stop: vi.fn(), getSettings: () => ({ deviceId: "mic-1" }) };
  const stream = { getTracks: () => [track], getAudioTracks: () => [track] } as unknown as MediaStream;
  vi.stubGlobal("navigator", {
    ...navigator,
    mediaDevices: {
      getUserMedia: vi.fn(() => Promise.resolve(stream)),
      enumerateDevices: vi.fn(() =>
        Promise.resolve([
          { kind: "audioinput", deviceId: "mic-1", label: "Room mic" },
          { kind: "audioinput", deviceId: "mic-2", label: "Laptop mic" },
        ]),
      ),
    },
  });
  vi.stubGlobal("MediaRecorder", FakeRecorder);
  vi.stubGlobal("AudioContext", FakeAudioContext);
  return calls;
}

describe("MeetingRecorder", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("points online meetings to the desktop app", () => {
    mockBrowser();
    render(<MeetingRecorder conversation={{ ...base, meeting_type: "online" }} onDone={() => {}} />);
    expect(screen.getByText(/recorded with the Smriti desktop app/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Record meeting/ })).not.toBeInTheDocument();
  });

  it("needs the participants-informed confirmation before the first recording", async () => {
    const calls = mockBrowser();
    render(<MeetingRecorder conversation={base} onDone={() => {}} />);

    await userEvent.click(screen.getByRole("button", { name: /Record meeting/ }));
    const start = screen.getByRole("button", { name: "Start recording" });
    expect(screen.getByRole("dialog", { name: "Recording notice" })).toBeInTheDocument();
    expect(start).toBeDisabled();
    expect(calls.some((c) => c.url.includes("/consent"))).toBe(false);

    await userEvent.click(screen.getByLabelText(/told everyone in the room/));
    await userEvent.click(start);

    const consent = calls.find((c) => c.url.endsWith("/conversations/c1/recording/consent"))!;
    expect(JSON.parse(String(consent.body))).toEqual({ participants_informed: true, notice_version: NOTICE_VERSION });
    expect(await screen.findByText(/Recording ·/)).toBeInTheDocument();
    expect(FakeRecorder.last.timeslice).toBe(CHUNK_MS);
  });

  it("says in the notice when summaries use a cloud AI service, and records that notice version (10.35)", async () => {
    const calls = mockBrowser(undefined, { low_confidence_threshold: 0.5, cloud_summaries: true });
    render(<MeetingRecorder conversation={base} onDone={() => {}} />);
    await waitFor(() => expect(calls.some((c) => c.url.endsWith("/settings/ui"))).toBe(true));
    await userEvent.click(screen.getByRole("button", { name: /Record meeting/ }));
    const notice = screen.getByRole("dialog", { name: "Recording notice" });
    expect(await within(notice).findByText(/written by a cloud AI service/)).toBeInTheDocument();
    expect(notice).toHaveTextContent("The audio and the transcript stay on Eko's servers.");
    await userEvent.click(screen.getByLabelText(/told everyone in the room/));
    await userEvent.click(screen.getByRole("button", { name: "Start recording" }));
    const consent = calls.find((c) => c.url.endsWith("/conversations/c1/recording/consent"))!;
    expect(JSON.parse(String(consent.body)).notice_version).toBe(CLOUD_NOTICE_VERSION);
  });

  it("uploads each chunk with its checksum while recording, then finalizes and starts the pipeline", async () => {
    const calls = mockBrowser();
    const onDone = vi.fn();
    render(<MeetingRecorder conversation={{ ...base, recording_consent_at: "2026-11-23T10:01:00Z" }} onDone={onDone} />);

    await userEvent.click(screen.getByRole("button", { name: /Record meeting/ }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument(); // consent already recorded
    await screen.findByText(/Recording ·/);
    act(() => FakeRecorder.last.ondataavailable?.({ data: new Blob(["first"], { type: "audio/webm" }) }));
    await waitFor(() => expect(calls.some((c) => c.url.endsWith("/tracks/mic/chunks/0"))).toBe(true));
    const first = calls.find((c) => c.url.endsWith("/tracks/mic/chunks/0"))!;
    expect(first.method).toBe("PUT");
    expect(first.headers["X-Chunk-SHA256"]).toMatch(/^[0-9a-f]{64}$/);

    await userEvent.click(screen.getByRole("button", { name: /Stop and save/ }));
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    const urls = calls.map((c) => c.url.replace("/api", ""));
    const finalize = calls.find((c) => c.url.endsWith("/chunks/finalize"))!;
    expect(JSON.parse(String(finalize.body))).toEqual({ chunk_count: 2, content_type: "audio/webm" });
    expect(urls.indexOf("/conversations/c1/tracks/mic/chunks/1")).toBeLessThan(
      urls.indexOf("/conversations/c1/tracks/mic/chunks/finalize"),
    );
    expect(urls.at(-1)).toBe("/conversations/c1/recording/complete");
  });

  it("starts one recorder only, however often the button is pressed", async () => {
    mockBrowser();
    const made = vi.fn();
    vi.stubGlobal("MediaRecorder", class extends FakeRecorder {
      constructor(stream: MediaStream) {
        super(stream);
        made();
      }
    });
    render(<MeetingRecorder conversation={{ ...base, recording_consent_at: "2026-11-23T10:01:00Z" }} onDone={() => {}} />);
    const button = screen.getByRole("button", { name: /Record meeting/ });
    act(() => {
      button.click();
      button.click();
      button.click();
    });
    await screen.findByText(/Recording ·/);
    expect(made).toHaveBeenCalledTimes(1);
  });

  it("offers to keep an interrupted recording, and blocks a new one until then", async () => {
    const calls = mockBrowser({ chunks: [{ index: 0 }, { index: 1 }, { index: 2 }], total_bytes: 3000, next_index: 3, finalized: false });
    const onDone = vi.fn();
    render(<MeetingRecorder conversation={base} onDone={onDone} />);

    const keep = await screen.findByRole("button", { name: "Keep what was saved" });
    expect(screen.getByText(/3 parts/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Record meeting/ })).toBeDisabled();
    await userEvent.click(keep);
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    const finalize = calls.find((c) => c.url.endsWith("/chunks/finalize"))!;
    expect(JSON.parse(String(finalize.body)).chunk_count).toBe(3);
    expect(calls.at(-1)!.url).toMatch(/recording\/complete$/);
  });
  it("records in the room without noise suppression or echo cancellation, with auto gain", () => {
    expect(inRoomAudio()).toEqual({ noiseSuppression: false, echoCancellation: false, autoGainControl: true });
    expect(inRoomAudio("mic-2")).toEqual({
      deviceId: { exact: "mic-2" }, noiseSuppression: false, echoCancellation: false, autoGainControl: true,
    });  // prettier-ignore
  });

  describe("when the device sleeps or the microphone goes away (12.10)", () => {
    const consented = { ...base, recording_consent_at: "2026-11-23T10:01:00Z" };
    let clock: { now: number; audio: number; muted: boolean };
    let ticks: (() => void)[];

    /** Time in our hands: `pass(ms, heardMs)` moves the wall and the audio clock. */
    function controlled(ui: unknown = {}) {
      const calls = mockBrowser(undefined, ui);
      clock = { now: Date.parse("2026-11-23T10:02:00Z"), audio: 0, muted: false };
      ticks = [];
      vi.spyOn(Date, "now").mockImplementation(() => clock.now);
      const realInterval = window.setInterval.bind(window);
      vi.spyOn(window, "setInterval").mockImplementation(((fn: () => void, ms: number) => {
        if (ms === 100) ticks.push(fn);
        return realInterval(() => {}, 1e8);
      }) as typeof window.setInterval);
      vi.stubGlobal(
        "AudioContext",
        class extends FakeAudioContext {
          state = "running";
          get currentTime() {
            return clock.audio / 1000;
          }
          resume = () => Promise.resolve();
        },
      );
      const wake = { release: vi.fn(() => Promise.resolve()), addEventListener: vi.fn() };
      const request = vi.fn(() => Promise.resolve(wake));
      const track = {
        stop: vi.fn(),
        getSettings: () => ({ deviceId: "mic-1" }),
        get muted() {
          return clock.muted;
        },
      };
      const stream = { getTracks: () => [track], getAudioTracks: () => [track] } as unknown as MediaStream;
      vi.stubGlobal("navigator", {
        ...navigator,
        userAgent: navigator.userAgent,
        wakeLock: { request },
        mediaDevices: { getUserMedia: vi.fn(() => Promise.resolve(stream)), enumerateDevices: () => Promise.resolve([]) },
      });
      return { calls, request, wake };
    }
    const pass = (ms: number, heard = ms) =>
      act(() => {
        clock.now += ms;
        clock.audio += heard;
        ticks[ticks.length - 1]();
      });
    const gapsSent = (calls: Call[]) =>
      calls.filter((c) => c.url.endsWith("/recording/gaps")).map((c) => JSON.parse(String(c.body)));

    afterEach(() => vi.restoreAllMocks());

    it("keeps the screen on while recording and lets it go afterwards", async () => {
      const { request, wake } = controlled();
      render(<MeetingRecorder conversation={consented} onDone={() => {}} />);
      expect(request).not.toHaveBeenCalled();
      await userEvent.click(screen.getByRole("button", { name: /Record meeting/ }));
      expect(await screen.findByText(/screen stays on/)).toBeInTheDocument();
      expect(request).toHaveBeenCalledWith("screen");
      await userEvent.click(screen.getByRole("button", { name: /Stop and save/ }));
      await waitFor(() => expect(wake.release).toHaveBeenCalled());
    });

    it("says how many minutes were missed after a sleep, and keeps it on the meeting", async () => {
      const { calls } = controlled();
      render(<MeetingRecorder conversation={consented} onDone={() => {}} />);
      await userEvent.click(screen.getByRole("button", { name: /Record meeting/ }));
      await screen.findByText(/Recording ·/);
      pass(1000);
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
      pass(24 * 60_000, 50);
      expect(await screen.findByRole("alert")).toHaveTextContent("Not recorded: about 24 minutes");
      expect(screen.getByRole("alert")).toHaveTextContent("went to sleep");
      await waitFor(() => expect(gapsSent(calls)).toHaveLength(1));
      expect(gapsSent(calls)[0]).toMatchObject({ started_at: "2026-11-23T10:02:01.000Z", reason: "slept" });
      expect(gapsSent(calls)[0].ended_at).toMatch(/^2026-11-23T10:2[56]/);
      await userEvent.click(screen.getByRole("button", { name: "Continue recording" }));
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
      expect(screen.getByText(/Recording ·/)).toBeInTheDocument();
    });

    it("warns while a call holds the microphone", async () => {
      const { calls } = controlled();
      render(<MeetingRecorder conversation={consented} onDone={() => {}} />);
      await userEvent.click(screen.getByRole("button", { name: /Record meeting/ }));
      await screen.findByText(/Recording ·/);
      pass(1000);
      clock.muted = true;
      for (let i = 0; i < 6; i++) pass(1000);
      expect(await screen.findByRole("alert")).toHaveTextContent("Nothing is being recorded");
      clock.muted = false;
      pass(1000);
      await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("Not recorded"));
      await waitFor(() => expect(gapsSent(calls)).toHaveLength(2));
      expect(gapsSent(calls)[0].started_at).toBe(gapsSent(calls)[1].started_at);
      expect(gapsSent(calls)[1].ended_at).not.toBeNull();
    });

    it("continues as a new part when the browser ended the recording", async () => {
      const { calls } = controlled();
      render(<MeetingRecorder conversation={consented} onDone={() => {}} />);
      await userEvent.click(screen.getByRole("button", { name: /Record meeting/ }));
      await screen.findByText(/Recording ·/);
      pass(1000);
      const first = FakeRecorder.last;
      act(() => first.stop()); // as the browser does when the microphone ends
      expect(await screen.findByRole("alert")).toHaveTextContent("Recording stopped since");
      expect(screen.queryByRole("button", { name: /Stop and save/ })).not.toBeInTheDocument();
      clock.now += 120_000;
      await userEvent.click(screen.getByRole("button", { name: "Continue recording" }));
      await waitFor(() => expect(FakeRecorder.last).not.toBe(first));
      const steps = calls
        .map((c) => c.url.replace(/.*conversations\/c1/, ""))
        .filter((u) => /finalize|complete|continue|consent/.test(u));
      expect(steps).toEqual([
        "/tracks/mic/chunks/finalize",
        "/recording/complete",
        "/recording/continue",
        "/recording/consent",
      ]);
      await waitFor(() => expect(gapsSent(calls).pop().ended_at).toBe("2026-11-23T10:04:01.000Z"));
      expect(screen.getByText(/Recording ·/)).toBeInTheDocument();
    });

    it("warns at once when the microphone is silent after Continue recording (12.11)", async () => {
      let level = 0.2;
      controlled();
      const Controlled = AudioContext;
      vi.stubGlobal("AudioContext", class extends (Controlled as unknown as typeof FakeAudioContext) {
        createAnalyser() {
          return { fftSize: 2048, getFloatTimeDomainData: (a: Float32Array) => a.fill(level) };
        }
      });
      render(<MeetingRecorder conversation={consented} onDone={() => {}} />);
      await userEvent.click(screen.getByRole("button", { name: /Record meeting/ }));
      await screen.findByText(/Recording ·/);
      pass(1000);
      expect(screen.getByText(/microphone works/)).toBeInTheDocument();
      act(() => FakeRecorder.last.stop());
      expect(document.title).toMatch(/NOT RECORDING/);
      level = 0;
      await userEvent.click(await screen.findByRole("button", { name: "Continue recording" }));
      expect(await screen.findByText(/checking the microphone/)).toBeInTheDocument();
      pass(2000);
      expect(screen.queryByText(/The microphone is silent/)).not.toBeInTheDocument();
      pass(2000);
      expect(screen.getByText(/The microphone is silent/).closest("[role=alert]")).toBeInTheDocument();
      expect(document.title).toMatch(/NOT RECORDING/);
      const silentPart = FakeRecorder.last;
      level = 0.2;
      pass(100);
      expect(screen.queryByText(/The microphone is silent/)).not.toBeInTheDocument();
      expect(document.title).not.toMatch(/NOT RECORDING/);
      expect(FakeRecorder.last).toBe(silentPart); // nothing was restarted
    });

    it("reconnects a silent microphone as a new part (12.11)", async () => {
      const { calls } = controlled();
      const Controlled = AudioContext;
      vi.stubGlobal("AudioContext", class extends (Controlled as unknown as typeof FakeAudioContext) {
        createAnalyser() {
          return { fftSize: 2048, getFloatTimeDomainData: (a: Float32Array) => a.fill(0) };
        }
      });
      render(<MeetingRecorder conversation={consented} onDone={() => {}} />);
      await userEvent.click(screen.getByRole("button", { name: /Record meeting/ }));
      await screen.findByText(/Recording ·/);
      pass(4000);
      const first = FakeRecorder.last;
      await userEvent.click(screen.getByRole("button", { name: "Reconnect the microphone" }));
      await waitFor(() => expect(FakeRecorder.last).not.toBe(first));
      expect(calls.some((c) => c.url.endsWith("/recording/continue"))).toBe(true);
      await waitFor(() => expect(gapsSent(calls).pop()).toMatchObject({ reason: "no_sound" }));
    });

    it("warns on a phone, before recording and in the notice, and records mp4 on Safari", async () => {
      controlled();
      vi.stubGlobal("navigator", { ...navigator, userAgent: "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X)",
        wakeLock: undefined, mediaDevices: navigator.mediaDevices }); // prettier-ignore
      const supported = FakeRecorder.isTypeSupported;
      FakeRecorder.isTypeSupported = (t: string) => t === "audio/mp4";
      try {
        render(<MeetingRecorder conversation={base} onDone={() => {}} />);
        expect(screen.getByRole("note")).toHaveTextContent(/another app, locking the phone or taking a call/);
        await userEvent.click(screen.getByRole("button", { name: /Record meeting/ }));
        expect(screen.getByRole("dialog")).toHaveTextContent("On a phone:");
        await userEvent.click(screen.getByLabelText(/told everyone in the room/));
        await userEvent.click(screen.getByRole("button", { name: "Start recording" }));
        // No wake lock here (an older iPhone): the person is asked to keep it awake.
        expect(await screen.findByText(/do not lock the phone/)).toBeInTheDocument();
      } finally {
        FakeRecorder.isTypeSupported = supported;
      }
    });
  });
});
