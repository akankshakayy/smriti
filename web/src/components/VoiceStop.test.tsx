import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { vi } from "vitest";

import * as api from "../api/endpoints";
import * as voice from "../lib/voice";
import { VoiceStop } from "./VoiceStop";

vi.mock("../api/endpoints", () => ({
  getVoiceCommandStatus: vi.fn(),
  sendVoiceCommand: vi.fn(),
  proposeVoiceAction: vi.fn(),
  decideApproval: vi.fn(),
}));
vi.mock("../lib/voice", async (orig) => ({
  ...(await orig<typeof import("../lib/voice")>()),
  listenOnce: vi.fn(),
  speak: vi.fn(),
}));

const cmd = (intent: string) => ({ text: "", heard: { intent, slots: {} }, model: "m", wait_ms: 1, recognize_ms: 1, total_ms: 2 }) as never;
const stream = {} as MediaStream;

describe("Smriti, stop recording (18.11)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.getVoiceCommandStatus).mockResolvedValue({ enabled: true, available: true, max_seconds: 10, reason: null });
  });

  it("never speaks, sends only short phrases, and stops after an on-screen confirmation", async () => {
    let calls = 0;
    vi.mocked(voice.listenOnce).mockImplementation(async (opts) => {
      calls++;
      if (calls === 1) return { wav: new Blob(["x"]), speechMs: 900 };
      return new Promise((resolve) => opts?.signal?.addEventListener("abort", () => resolve({ wav: null, speechMs: 0 })));
    });
    vi.mocked(api.sendVoiceCommand).mockResolvedValueOnce(cmd("stop_recording"));
    vi.mocked(api.proposeVoiceAction).mockResolvedValue({ approval_id: "ap9", status: "awaiting_confirmation" } as never);
    const onStop = vi.fn();
    render(<VoiceStop stream={stream} onStop={onStop} />);
    expect(await screen.findByRole("alertdialog", { name: "Stop the recording?" })).toBeInTheDocument();
    const first = vi.mocked(voice.listenOnce).mock.calls[0][0];
    expect(first?.dropLongerMs).toBe(3000);
    expect(api.sendVoiceCommand).toHaveBeenCalledWith(expect.any(Blob), "nothing", true, expect.anything());
    expect(onStop).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Stop recording" }));
    await waitFor(() => expect(onStop).toHaveBeenCalled());
    expect(api.proposeVoiceAction).toHaveBeenCalledWith("stop_recording", {});
    expect(api.decideApproval).toHaveBeenCalledWith("ap9", "approve");
    expect(voice.speak).not.toHaveBeenCalled();
  });

  it("can be turned off for the recording, and is absent when voice is off", async () => {
    vi.mocked(voice.listenOnce).mockImplementation(
      (opts) => new Promise((resolve) => opts?.signal?.addEventListener("abort", () => resolve({ wav: null, speechMs: 0 }))),
    );
    const { unmount } = render(<VoiceStop stream={stream} onStop={vi.fn()} />);
    await userEvent.click(await screen.findByRole("button", { name: /Turn off/ }));
    expect(screen.queryByText(/stop recording/)).toBeNull();
    unmount();
    vi.mocked(api.getVoiceCommandStatus).mockResolvedValue({ enabled: false, available: true, max_seconds: 10, reason: null });
    render(<VoiceStop stream={stream} onStop={vi.fn()} />);
    await waitFor(() => expect(api.getVoiceCommandStatus).toHaveBeenCalledTimes(2));
    expect(screen.queryByText(/stop recording/)).toBeNull();
  });
});
