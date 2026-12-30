import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { tokens } from "../api/client";
import type { ConversationStatus, StageStatus } from "../api/types";
import { App } from "../App";
import { displayStatus, shouldPoll, troubledStages } from "../lib/status";
import { PipelineProblems } from "./PipelineProblems";

const stage = (s: Partial<StageStatus> & Pick<StageStatus, "stage" | "state">): StageStatus => ({
  job_id: "j", attempts: 1, max_attempts: 3, error: null, next_attempt_at: null, started_at: null, finished_at: null, ...s,
});

const ERROR = "smriti_backend.llm.client.LLMError: LLM endpoint http://127.0.0.1:11434/v1 unreachable";

function status(state: ConversationStatus["state"], summarize: Partial<StageStatus> = {}): ConversationStatus {
  return {
    conversation_id: "c1",
    state,
    stages: [
      stage({ stage: "transcribe", state: "succeeded" }),
      stage({ stage: "diarize", state: "succeeded" }),
      stage({ stage: "summarize", state: "failed", attempts: 3, error: ERROR, ...summarize }),
    ],
  };
}

describe("pipeline status helpers", () => {
  it("polls only while a stage is waiting or running", () => {
    expect(shouldPoll(status("running"))).toBe(true);
    for (const state of ["failed", "succeeded", "idle", "awaiting_audio"] as const) expect(shouldPoll(status(state))).toBe(false);
    expect(shouldPoll(undefined)).toBe(false);
  });

  it("shows failed or stopped over how far the pipeline got", () => {
    expect(displayStatus("summarizing", "failed")).toBe("failed");
    expect(displayStatus("transcribing", "cancelled")).toBe("cancelled");
    expect(displayStatus("summarizing", "running")).toBe("summarizing");
  });

  it("finds failed stages and stages retrying after an error", () => {
    const s = status("running", { state: "pending", attempts: 1 });
    s.stages[0] = stage({ stage: "transcribe", state: "pending", attempts: 0 }); // first try: not trouble
    expect(troubledStages(s).map((x) => x.stage)).toEqual(["summarize"]);
  });
});

describe("PipelineProblems", () => {
  it("shows the failed stage, its error and attempts, and retries it", async () => {
    const onRetry = vi.fn(() => Promise.resolve());
    render(<PipelineProblems status={status("failed")} canRetry onRetry={onRetry} />);

    const alert = screen.getByRole("alert", { name: "Summary failed" });
    expect(alert).toHaveTextContent(ERROR);
    expect(alert).toHaveTextContent("3 of 3 attempts");
    await userEvent.click(screen.getByRole("button", { name: /retry/i }));
    expect(onRetry).toHaveBeenCalledWith("summarize", undefined);
  });

  it("offers no Retry button to viewers", () => {
    render(<PipelineProblems status={status("failed")} canRetry={false} onRetry={vi.fn()} />);

    expect(screen.queryByRole("button", { name: /retry/i })).not.toBeInTheDocument();
    expect(screen.getByText(/owner or an editor/)).toBeInTheDocument();
  });

  it("says why in plain words", () => {
    const s = status("failed", { reason: "worker_stopped", finished_at: "2026-12-29T16:13:06Z" });
    render(<PipelineProblems status={s} canRetry onRetry={vi.fn()} />);
    expect(screen.getByRole("alert", { name: "Summary failed" })).toHaveTextContent(
      /stopped in the middle, every time it was tried\. The recording is safe\. It failed at/,
    );
  });

  it("shows a retry in progress after an error, without a button", () => {
    const retrying = status("running", { state: "pending", attempts: 1, next_attempt_at: "2026-11-03T10:00:00Z" });
    render(<PipelineProblems status={retrying} canRetry onRetry={vi.fn()} />);

    expect(screen.getByRole("status", { name: "Summary retrying" })).toHaveTextContent(ERROR);
    expect(screen.queryByRole("button", { name: /retry/i })).not.toBeInTheDocument();
  });

  it("shows nothing when all is well", () => {
    const ok: ConversationStatus = { conversation_id: "c1", state: "succeeded", stages: [stage({ stage: "transcribe", state: "succeeded" })] };
    const { container } = render(<PipelineProblems status={ok} canRetry onRetry={vi.fn()} />);
    expect(container).toBeEmptyDOMElement();
  });
});

function json(body: unknown, code = 200): Response {
  return new Response(JSON.stringify(body), { status: code, headers: { "Content-Type": "application/json" } });
}

const USER = { id: "u1", username: "akanksha", display_name: "Akanksha", role: "member", is_active: true, auth_provider: "local" };
const CONVERSATION = {
  id: "c1", title: "Launch sync", owner_id: "u1", meeting_type: "in_room", created_at: "2026-10-29T10:00:00Z",
  recording_completed_at: "2026-10-29T11:00:00Z", has_transcript: true, has_speakers: true, has_summary: false,
  pipeline_state: "failed", my_access: "owner",
};

describe("ConversationPage with a failed stage", () => {
  beforeEach(() => {
    sessionStorage.clear();
    tokens.clear();
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("stops polling, shows the failure, and polls again after Retry", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let current = status("failed");
    const calls: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string, init?: RequestInit) => {
        const method = init?.method ?? "GET";
        calls.push(`${method} ${url}`);
        if (url === "/api/auth/login") return Promise.resolve(json({ access_token: "a", refresh_token: "r", token_type: "bearer", expires_in: 900 }));
        if (url === "/api/auth/me") return Promise.resolve(json(USER));
        if (url === "/api/conversations") return Promise.resolve(json([CONVERSATION]));
        if (url === "/api/conversations/c1") return Promise.resolve(json(CONVERSATION));
        if (url === "/api/conversations/c1/tracks" || url === "/api/conversations/c1/segments") return Promise.resolve(json([]));
        if (url === "/api/conversations/c1/summary") return Promise.resolve(json(null));
        if (url === "/api/conversations/c1/status") return Promise.resolve(json(current));
        if (url === "/api/conversations/c1/stages/summarize/retry" && method === "POST") {
          current = status("running", { state: "pending", attempts: 0, error: null });
          return Promise.resolve(json(current));
        }
        return Promise.resolve(json({ detail: "not found" }, 404));
      }),
    );
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    window.history.pushState({}, "", "/conversations/c1");

    render(<App />);
    await user.type(await screen.findByLabelText("Username or e-mail"), "akanksha");
    await user.type(screen.getByLabelText("Password"), "pw");
    await user.click(screen.getByRole("button", { name: /sign in/i }));

    const alert = await screen.findByRole("alert", { name: "Summary failed" });
    expect(alert).toHaveTextContent(ERROR);
    await user.click(screen.getByRole("tab", { name: /^Summary/ }));
    expect(screen.getByText("No summary: writing it failed. The error is shown above.")).toBeInTheDocument();
    expect(screen.queryByText(/Writing the summary/)).not.toBeInTheDocument();
    expect(screen.getByText("Failed")).toBeInTheDocument();

    // Failed: nothing will change on its own, so the page stops asking.
    const statusCalls = () => calls.filter((c) => c === "GET /api/conversations/c1/status").length;
    const before = statusCalls();
    await vi.advanceTimersByTimeAsync(20_000);
    expect(statusCalls()).toBe(before);

    await user.click(screen.getByRole("button", { name: /retry/i }));
    expect(calls).toContain("POST /api/conversations/c1/stages/summarize/retry");
    await waitFor(() => expect(screen.queryByRole("alert", { name: "Summary failed" })).not.toBeInTheDocument());

    // Running again: polling resumes.
    const afterRetry = statusCalls();
    await vi.advanceTimersByTimeAsync(5_500);
    expect(statusCalls()).toBeGreaterThan(afterRetry);
  });
});

describe("a stopped stage", () => {
  it("says it was stopped, keeps what was done, and starts again with a chosen recognizer", async () => {
    const onRetry = vi.fn(() => Promise.resolve());
    const stopped: ConversationStatus = {
      conversation_id: "c1",
      state: "cancelled",
      providers: ["indic_worker", "faster_whisper", "sarvam"],
      stages: [stage({ stage: "transcribe", state: "cancelled", finished_at: "2026-12-02T10:00:00Z" })],
    };
    expect(troubledStages(stopped).map((s) => s.stage)).toEqual(["transcribe"]);
    render(<PipelineProblems status={stopped} canRetry onRetry={onRetry} />);
    const card = screen.getByRole("status", { name: "Transcription stopped" });
    expect(card).toHaveTextContent(/Everything done before it is kept/);
    expect(card).not.toHaveTextContent(/attempt/);
    await userEvent.selectOptions(screen.getByLabelText("Speech recognizer"), "indic_worker");
    expect(screen.getByRole("option", { name: "Indic-Transcribe (on premises)" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Start again/ }));
    expect(onRetry).toHaveBeenCalledWith("transcribe", ["indic_worker"]);
  });

  it("starts other stages again without a provider choice", async () => {
    const onRetry = vi.fn(() => Promise.resolve());
    render(
      <PipelineProblems
        status={{ conversation_id: "c1", state: "cancelled", providers: ["faster_whisper"],
                  stages: [stage({ stage: "summarize", state: "cancelled" })] }}  // prettier-ignore
        canRetry
        onRetry={onRetry}
      />,
    );
    expect(screen.queryByLabelText("Speech recognizer")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: /Start again/ }));
    expect(onRetry).toHaveBeenCalledWith("summarize", undefined);
  });
});

describe("a stage waiting for the AI usage limit", () => {
  it("says it waits until the reset, with no error and nothing to press", () => {
    const until = "2026-12-02T09:31:00Z";
    const time = new Date(until).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
    render(
      <PipelineProblems
        status={{ conversation_id: "c1", state: "running",
                  stages: [stage({ stage: "summarize", state: "pending", attempts: 0, waiting_for: "ai_usage_limit", waiting_until: until })] }}  // prettier-ignore
        canRetry
        onRetry={vi.fn()}
      />,
    );
    const card = screen.getByRole("status", { name: "Summary waiting" });
    expect(card).toHaveTextContent(`Summary: waiting for AI usage limit to reset (until ${time})`);
    expect(screen.queryByRole("button")).toBeNull();
  });
});

