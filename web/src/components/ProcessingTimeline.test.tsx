import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { ConversationStatus, StageStatus } from "../api/types";
import { ProcessingTimeline, detail, duration, shownState } from "./ProcessingTimeline";

const stage = (over: Partial<StageStatus>): StageStatus => ({
  stage: "transcribe", state: "succeeded", job_id: "j", attempts: 1, max_attempts: 3, error: null,
  next_attempt_at: null, started_at: null, finished_at: null, ...over,
});  // prettier-ignore

describe("ProcessingTimeline (14.19)", () => {
  it("says durations plainly", () => {
    expect(duration(45_000)).toBe("45 s");
    expect(duration(130_000)).toBe("2 min 10 s");
    expect(duration(120_000)).toBe("2 min");
    expect(duration(3_900_000)).toBe("1 h 5 min");
  });

  it("reads each stage's state and time from the status only", () => {
    const now = Date.parse("2026-12-09T10:05:00Z");
    const done = stage({ started_at: "2026-12-09T10:00:00Z", finished_at: "2026-12-09T10:02:10Z" });
    expect(detail(done, shownState(done), now)).toBe("Took 2 min 10 s");
    const running = stage({ state: "running", started_at: "2026-12-09T10:04:15Z" });
    expect(detail(running, shownState(running), now)).toBe("Running for 45 s");
    expect(shownState(stage({ state: "pending" }))).toBe("waiting");
    expect(shownState(undefined)).toBe("upcoming");
    expect(detail(undefined, "upcoming", now)).toBe("Not started yet");
  });

  it("shows progress and every step, a failure with an icon and words", () => {
    const status: ConversationStatus = {
      conversation_id: "c", state: "running",
      stages: [
        stage({ stage: "transcribe", started_at: "2026-12-09T10:00:00Z", finished_at: "2026-12-09T10:01:00Z" }),
        stage({ stage: "diarize", state: "failed" }),
      ],
    };  // prettier-ignore
    render(<ProcessingTimeline status={status} />);
    expect(screen.getByRole("progressbar", { name: "Processing progress" })).toHaveAttribute("aria-valuenow", "1");
    expect(screen.getByText("1 of 5 steps done")).toBeInTheDocument();
    expect(screen.getByText("Took 1 min")).toBeInTheDocument();
    expect(screen.getByText("Failed: see Details to try again")).toHaveClass("danger-text");
    expect(screen.getAllByText("Not started yet")).toHaveLength(3);
  });
});
