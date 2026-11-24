import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { Conversation } from "../api/types";
import { FallbackBanner } from "./FallbackBanner";

const BASE = {
  id: "c1", title: "Synthetic", owner_id: "u1", meeting_type: "in_room", created_at: "2026-11-24T10:00:00Z",
  recording_completed_at: "2026-11-24T10:05:00Z",
} as unknown as Conversation;  // prettier-ignore

describe("FallbackBanner", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("says the meeting was transcribed with the fallback, and why", () => {
    render(
      <FallbackBanner
        conversation={{ ...BASE, transcribed_with: "faster_whisper", transcription_fallback: "credits_exhausted" }}
        canRetranscribe={false}
        onQueued={() => {}}
      />,
    );
    expect(screen.getByText("Transcribed with fallback (Whisper)")).toBeInTheDocument();
    expect(screen.getByText(/Sarvam had no credits left/)).toBeInTheDocument();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("shows nothing when the first provider transcribed it", () => {
    const { container } = render(
      <FallbackBanner conversation={{ ...BASE, transcribed_with: "sarvam" }} canRetranscribe onQueued={() => {}} />,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it("re-transcribes with Sarvam on request", async () => {
    const calls: { url: string; body: unknown }[] = [];
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      calls.push({ url: String(input), body: init?.body ? JSON.parse(String(init.body)) : null });
      return Promise.resolve(new Response(JSON.stringify({ conversation_id: "c1", queued: true, job_id: "j1", reason: null }), { status: 200 }));
    }));  // prettier-ignore
    const onQueued = vi.fn();
    render(
      <FallbackBanner
        conversation={{ ...BASE, transcribed_with: "faster_whisper", transcription_fallback: "outage" }}
        canRetranscribe
        onQueued={onQueued}
      />,
    );
    await userEvent.click(screen.getByRole("button", { name: /Re-transcribe with Sarvam/ }));
    expect(await screen.findByText(/Re-transcription with Sarvam is queued/)).toBeInTheDocument();
    expect(calls).toEqual([{ url: "/api/conversations/c1/retranscribe", body: { provider: "sarvam" } }]);
    expect(onQueued).toHaveBeenCalled();
  });
});
