import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { tokens } from "../api/client";
import { App } from "../App";

// The meeting page's views (14.9): transcript first, a tab per summary kind with counts,
// citations jump back into the transcript, secondary details collapsed. Synthetic data only.

function json(body: unknown, code = 200): Response {
  return new Response(JSON.stringify(body), { status: code, headers: { "Content-Type": "application/json" } });
}

const USER = { id: "u1", username: "asha", display_name: "Asha", role: "member", is_active: true, auth_provider: "local" };
const CONVERSATION = {
  id: "c1", title: "Launch sync", owner_id: "u1", meeting_type: "in_room", created_at: "2026-10-29T10:00:00Z",
  recording_completed_at: "2026-10-29T11:00:00Z", has_transcript: true, has_speakers: true, has_summary: true,
  pipeline_state: "succeeded", my_access: "owner", transcribed_with: "indic_worker",
};
const seg = (id: string, start: number, text: string) => ({
  id, conversation_id: "c1", transcript_id: "t1", source_segment_id: null, source: "mic",
  speaker_label: "Speaker 1", language: null, start_ms: start, end_ms: start + 1000, text,
});
const SEGMENTS = [seg("s1", 4_000, "We launch in March."), seg("s2", 65_000, "I will send the deck.")];
const SUMMARY = {
  id: "sum1", conversation_id: "c1", transcript_id: "t1", model: "m", prompt_version: "p", created_at: "2026-10-29T12:00:00Z",
  items: [
    { id: "i1", kind: "point", text: "The launch was planned.", owner: null, due: null, citations: ["s1"] },
    { id: "i2", kind: "decision", text: "Launch in March.", owner: null, due: null, citations: ["s1"] },
    { id: "i3", kind: "decision", text: "Keep the price.", owner: null, due: null, citations: ["s2"] },
  ],
};
const STATUS = {
  conversation_id: "c1", state: "succeeded",
  stages: [{ stage: "transcribe", state: "succeeded", job_id: "j", attempts: 1, max_attempts: 3, error: null, next_attempt_at: null, started_at: null, finished_at: null }],
};

describe("Meeting page tabs", () => {
  beforeEach(() => {
    sessionStorage.clear();
    tokens.clear();
    Element.prototype.scrollIntoView = vi.fn();
  });
  afterEach(() => vi.unstubAllGlobals());

  it("opens on the transcript, counts each view and jumps back from a citation", async () => {
    vi.stubGlobal("fetch", vi.fn((url: string) => {
      const path = url.split("?")[0];
      if (path === "/api/auth/login") return Promise.resolve(json({ access_token: "a", refresh_token: "r", token_type: "bearer", expires_in: 900 }));
      if (path === "/api/auth/me") return Promise.resolve(json(USER));
      if (path === "/api/conversations/c1") return Promise.resolve(json(CONVERSATION));
      if (path === "/api/conversations/c1/tracks") return Promise.resolve(json([]));
      if (path === "/api/conversations/c1/segments") return Promise.resolve(json(SEGMENTS));
      if (path === "/api/conversations/c1/summary") return Promise.resolve(json(SUMMARY));
      if (path === "/api/conversations/c1/status") return Promise.resolve(json(STATUS));
      if (path === "/api/action-points") return Promise.resolve(json([]));
      return Promise.resolve(json({ detail: "not found" }, 404));
    }));
    window.history.pushState({}, "", "/conversations/c1");
    const user = userEvent.setup();

    render(<App />);
    await user.type(await screen.findByLabelText("Username or e-mail"), "asha");
    await user.type(screen.getByLabelText("Password"), "pw");
    await user.click(screen.getByRole("button", { name: /sign in/i }));

    const tabs = await screen.findByRole("tablist", { name: "Meeting views" });
    expect(await screen.findByText("We launch in March.")).toBeInTheDocument();
    expect(within(tabs).getByRole("tab", { name: /^Transcript/ })).toHaveAttribute("aria-selected", "true");
    // 14.19: nothing fades in on the first load (a fade hides the first content from view).
    expect(document.querySelector(".tab-enter")).toBeNull();
    expect(within(tabs).getByRole("tab", { name: /^Decisions/ })).toHaveTextContent("2");
    expect(within(tabs).getByRole("tab", { name: /^Metrics/ })).toBeInTheDocument(); // the owner sees Metrics

    // Secondary details are collapsed under "Details".
    const details = screen.getByText("Details").closest("details")!;
    expect(details).not.toHaveAttribute("open");
    // 10.61: the model that made the transcript is shown on the page, not in Details.
    expect(within(details).queryByText(/Transcript: /)).toBeNull();
    expect(screen.getByText("Transcript: Indic-Transcribe (on premises)")).toBeInTheDocument();

    await user.click(within(tabs).getByRole("tab", { name: /^Decisions/ }));
    expect(document.querySelector(".tab-enter")).not.toBeNull();
    expect(screen.getByText("Keep the price.")).toBeInTheDocument();
    expect(screen.queryByText("We launch in March.")).toBeNull();

    await user.click(within(screen.getByText("Keep the price.").closest("li")!).getByRole("button", { name: "Show the line at 1:05" }));
    expect(within(tabs).getByRole("tab", { name: /^Transcript/ })).toHaveAttribute("aria-selected", "true");
    expect(await screen.findByText("I will send the deck.")).toBeInTheDocument();

    // Arrow keys move between tabs.
    within(tabs).getByRole("tab", { name: /^Transcript/ }).focus();
    await user.keyboard("{ArrowRight}");
    expect(within(tabs).getByRole("tab", { name: /^Summary/ })).toHaveAttribute("aria-selected", "true");
    expect(within(tabs).getByRole("tab", { name: /^Summary/ })).toHaveFocus();
  });
});
