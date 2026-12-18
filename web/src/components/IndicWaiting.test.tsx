import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { vi } from "vitest";

import * as api from "../api/endpoints";
import type { ConversationStatus, StageStatus } from "../api/types";
import { PipelineProblems } from "./PipelineProblems";

vi.mock("../api/endpoints", () => ({
  transcriptionModels: vi.fn(),
  useTranscriptionModel: vi.fn(),
}));

const waiting: StageStatus = {
  stage: "transcribe",
  state: "pending",
  job_id: "j1",
  job_stage: "transcribe_indic",
  attempts: 0,
  max_attempts: 2,
  error: null,
  next_attempt_at: null,
  started_at: null,
  finished_at: null,
  waiting_for: "indic_worker",
  waiting_since: "2026-12-17T15:04:30Z",
};

const status: ConversationStatus = { conversation_id: "c1", state: "running", stages: [waiting], providers: [] };

const MODELS: api.TranscriptionModel[] = [
  { provider: "indic_worker", label: "Indic-Transcribe", available: false, default: true, reason: "The Indic worker is down", down_since: "2026-12-17T15:04:30Z", cloud: false },
  { provider: "faster_whisper", label: "faster-whisper", available: true, default: false, reason: null, down_since: null, cloud: false },
  { provider: "sarvam", label: "Sarvam", available: false, default: false, reason: "This meeting is not approved for cloud transcription", down_since: null, cloud: true },
];

describe("a meeting waiting for the Indic worker (10.61)", () => {
  beforeEach(() => {
    vi.mocked(api.transcriptionModels).mockResolvedValue(MODELS);
    vi.mocked(api.useTranscriptionModel).mockResolvedValue({ conversation_id: "c1", job_id: "j2", provider: "faster_whisper", cancelled_jobs: 1 });
  });

  it("says it is waiting and waits by default; nothing is chosen on its own", () => {
    render(<PipelineProblems status={status} canRetry onRetry={vi.fn()} />);
    const card = screen.getByRole("status", { name: "Transcription waiting for Indic-Transcribe" });
    expect(within(card).getByText(/The Indic worker is down since/)).toBeInTheDocument();
    expect(within(card).getByRole("radio", { name: "Wait for Indic-Transcribe (recommended)" })).toBeChecked();
    expect(api.transcriptionModels).not.toHaveBeenCalled();
    expect(api.useTranscriptionModel).not.toHaveBeenCalled();
  });

  it("offers only the models that can run now, with the reason for the others, and asks first", async () => {
    const user = userEvent.setup();
    const changed = vi.fn();
    render(<PipelineProblems status={status} canRetry onRetry={vi.fn()} onChanged={changed} />);
    await user.click(screen.getByRole("radio", { name: "Use another model now" }));
    const select = await screen.findByRole("combobox", { name: "Model" });
    expect(within(select).getByRole("option", { name: /Indic-Transcribe – unavailable: The Indic worker is down/ })).toBeDisabled();
    expect(within(select).getByRole("option", { name: /Sarvam \(cloud, dev only\) – unavailable: This meeting is not approved/ })).toBeDisabled();
    expect(within(select).getByRole("option", { name: "faster-whisper" })).toBeEnabled();
    expect(select).toHaveValue("faster_whisper");

    await user.click(screen.getByRole("button", { name: "Transcribe now" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText(/stops waiting for Indic-Transcribe/)).toBeInTheDocument();
    expect(api.useTranscriptionModel).not.toHaveBeenCalled();
    await user.click(within(dialog).getByRole("button", { name: "Use faster-whisper" }));
    await waitFor(() => expect(api.useTranscriptionModel).toHaveBeenCalledWith("c1", "faster_whisper"));
    expect(changed).toHaveBeenCalled();
  });

  it("tells viewers who can choose instead of offering it", () => {
    render(<PipelineProblems status={status} canRetry={false} onRetry={vi.fn()} />);
    expect(screen.queryByRole("radio")).toBeNull();
    expect(screen.getByText(/The owner or an editor of this meeting can choose another model now/)).toBeInTheDocument();
  });
});
