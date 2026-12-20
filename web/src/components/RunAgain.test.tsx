import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { vi } from "vitest";

import * as api from "../api/endpoints";
import { expectedTime, RunAgainButton, TranscriptVersions } from "./RunAgain";

vi.mock("../api/endpoints", () => ({
  runOptions: vi.fn(),
  requestRun: vi.fn(),
  transcriptVersions: vi.fn(),
  compareVersions: vi.fn(),
  carryOver: vi.fn(),
  chooseVersion: vi.fn(),
}));

const OPTIONS: api.RunOptions = {
  kind: "transcribe",
  models: [
    { provider: "indic_worker", label: "Indic-Transcribe", available: true, default: true, reason: null, cloud: false, expected_seconds: 1500 },
    { provider: "faster_whisper", label: "faster-whisper", available: true, default: false, reason: null, cloud: false, expected_seconds: null },
    { provider: "sarvam", label: "Sarvam", available: false, default: false, reason: "This meeting is not approved for cloud transcription", cloud: true, expected_seconds: null },
  ],
  downstream: ["Speakers are separated again for the new version.", "Action points stay as they are."],
  audio_seconds: 3600,
  blocked: null,
};

function version(over: Partial<api.TranscriptVersion>): api.TranscriptVersion {
  return {
    raw_id: "r1",
    transcript_id: "t1",
    kind: "diarized",
    provider: "faster_whisper",
    model_label: "faster-whisper",
    model: null,
    created_at: "2026-12-18T10:00:00Z",
    fallback_reason: null,
    lines: 10,
    speakers: 2,
    corrections: 0,
    has_summary: true,
    current: false,
    state: "ready",
    run_id: null,
    requested_by: null,
    requested_at: null,
    ...over,
  };
}

describe("Run again (10.62)", () => {
  beforeEach(() => {
    vi.mocked(api.runOptions).mockResolvedValue(OPTIONS);
    vi.mocked(api.requestRun).mockResolvedValue({ run_id: "run1", job_id: "j1", model: "indic_worker" });
  });

  it("says how long it should take", () => {
    expect(expectedTime(null)).toBe("time not known yet");
    expect(expectedTime(1500)).toBe("about 25 minutes");
  });

  it("offers the models with the default chosen, shows what it redoes, and queues on confirm", async () => {
    const user = userEvent.setup();
    const queued = vi.fn();
    render(<RunAgainButton conversationId="c1" onQueued={queued} />);
    await user.click(screen.getByRole("button", { name: /Run again/ }));
    const dialog = await screen.findByRole("dialog", { name: "Transcribe again" });
    expect(await within(dialog).findByRole("radio", { name: /Indic-Transcribe \(default\)/ })).toBeChecked();
    expect(within(dialog).getByRole("radio", { name: /Sarvam/ })).toBeDisabled();
    expect(within(dialog).getByText(/Unavailable: This meeting is not approved/)).toBeInTheDocument();
    expect(within(dialog).getByText(/Expected: about 25 minutes/)).toBeInTheDocument();
    expect(within(dialog).getByText("Action points stay as they are.")).toBeInTheDocument();
    await user.click(within(dialog).getByRole("radio", { name: /faster-whisper/ }));
    await user.click(within(dialog).getByRole("button", { name: "Transcribe again with faster-whisper" }));
    await waitFor(() => expect(api.requestRun).toHaveBeenCalledWith("c1", "faster_whisper"));
    expect(queued).toHaveBeenCalled();
  });

  it("lists versions and runs on the way; a new version is chosen with the corrections to carry", async () => {
    const user = userEvent.setup();
    vi.mocked(api.transcriptVersions).mockResolvedValue({
      versions: [
        version({ raw_id: "r2", transcript_id: "t2", provider: "indic_worker", model_label: "Indic-Transcribe", requested_by: "Asha" }),
        version({ current: true, corrections: 2 }),
      ],
      pending: [
        { run_id: "run9", provider: "sarvam", model_label: "Sarvam", requested_by: "Asha", requested_at: "2026-12-18T11:00:00Z", state: "waiting", error: null },
      ],
    });
    vi.mocked(api.carryOver).mockResolvedValue([
      { segment_id: "s1", start_ms: 0, end_ms: 4000, source: "mic", corrected: "Hello team.", target_segment_id: "n1", target_text: "hello team", reason: null },
      { segment_id: "s2", start_ms: 5000, end_ms: 9000, source: "mic", corrected: "The budget is ready.", target_segment_id: null, target_text: null, reason: "The new version splits this moment differently" },
    ]);
    vi.mocked(api.chooseVersion).mockResolvedValue({ transcript_id: "t2", carried: 1, action_points_kept: true });
    const chosen = vi.fn();
    render(<TranscriptVersions conversationId="c1" onChosen={chosen} />);
    const panel = await screen.findByRole("region", { name: "Transcript versions" });
    expect(within(panel).getByText("Waiting for the Indic worker")).toBeInTheDocument();
    expect(within(panel).getByText("Current")).toBeInTheDocument();
    await user.click(within(panel).getByRole("button", { name: "Use this version" }));
    const dialog = await screen.findByRole("dialog", { name: "Use Indic-Transcribe?" });
    const first = await within(dialog).findByRole("checkbox", { name: /at 0:00/ });
    expect(first).toBeChecked();
    expect(within(dialog).getByText(/Not carried: The new version splits/)).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: /Use this version and carry 1/ }));
    await waitFor(() => expect(api.chooseVersion).toHaveBeenCalledWith("c1", "t2", ["s1"]));
    expect(chosen).toHaveBeenCalled();
  });

  it("shows nothing for a meeting with one version", async () => {
    vi.mocked(api.transcriptVersions).mockResolvedValue({ versions: [version({ current: true })], pending: [] });
    const { container } = render(<TranscriptVersions conversationId="c1" onChosen={vi.fn()} />);
    await waitFor(() => expect(api.transcriptVersions).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });
});
