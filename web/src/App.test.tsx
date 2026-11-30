import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { tokens } from "./api/client";
import { App } from "./App";
import { Transcript } from "./components/Transcript";
import type { Segment } from "./api/types";

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

const USER = { id: "u1", username: "akanksha", display_name: "Akanksha Kashyap", role: "member", is_active: true, auth_provider: "local" };
const CONVERSATIONS = [
  { id: "c1", title: "Launch sync", owner_id: "u1", meeting_type: "online", created_at: "2026-10-29T10:00:00Z", recording_completed_at: "2026-10-29T11:00:00Z", has_transcript: true, has_speakers: true, has_summary: true },
  { id: "c2", title: "Design review", owner_id: "u2", meeting_type: "in_room", created_at: "2026-10-28T10:00:00Z", recording_completed_at: null, has_transcript: false, has_speakers: false, has_summary: false },
];

const EMPTY_HOME = {
  my_day: { today: "2026-12-02", week_ends: "2026-12-06", due_today: [], due_this_week: [], overdue: [], awaiting_acceptance: [] },
  blockers: { blocking_me: [], waiting_on_me: [] },
  to_confirm: { speakers: [], proposals: [], approvals: [], notices: [] },
  meetings: [], commitments: [], counts: { overdue: 0, to_confirm: 0 },
};
const PREFS = {
  summary_language: null, notification_channel: "in_app", digest_time: null, home_page: "my_smriti",
  action_board_view: "mine", delivery_available: ["in_app"], digest_available: false, default_summary_language: "English",
};

describe("App", () => {
  beforeEach(() => {
    sessionStorage.clear();
    tokens.clear();
  });
  afterEach(() => vi.unstubAllGlobals());

  it("signs in to My Smriti, then shows the meetings dashboard", async () => {
    const fetchMock = vi.fn((url: string, _init?: RequestInit) => {
      if (url === "/api/auth/login")
        return Promise.resolve(json({ access_token: "a", refresh_token: "r", token_type: "bearer", expires_in: 900 }));
      if (url === "/api/auth/me") return Promise.resolve(json(USER));
      if (url === "/api/conversations") return Promise.resolve(json(CONVERSATIONS));
      if (url === "/api/me/home") return Promise.resolve(json(EMPTY_HOME));
      if (url === "/api/me/counts") return Promise.resolve(json({ overdue: 2, to_confirm: 1 }));
      if (url === "/api/me/preferences") return Promise.resolve(json(PREFS));
      return Promise.resolve(json({ detail: "not found" }, 404));
    });
    vi.stubGlobal("fetch", fetchMock);
    const user = userEvent.setup();

    render(<App />);
    await user.type(await screen.findByLabelText("Username or e-mail"), "akanksha");
    await user.type(screen.getByLabelText("Password"), "correct horse");
    await user.click(screen.getByRole("button", { name: /sign in/i }));

    // The default page after login (plan 14.8), with the sidebar's counts.
    expect(await screen.findByRole("heading", { name: "My Smriti" })).toBeInTheDocument();
    expect(await screen.findByLabelText("2 overdue")).toBeInTheDocument();
    expect(screen.getByLabelText("1 to confirm")).toBeInTheDocument();
    await user.click(screen.getByRole("link", { name: /Conversations/ }));

    expect(await screen.findByText("Launch sync")).toBeInTheDocument();
    expect(screen.getByText(/, Akanksha$/)).toBeInTheDocument();
    expect(screen.getByText("Design review")).toBeInTheDocument();
    expect(screen.getByText("Shared")).toBeInTheDocument(); // c2 belongs to someone else
    const loginCall = fetchMock.mock.calls.find(([url]) => url === "/api/auth/login")!;
    expect(JSON.parse(loginCall[1]!.body as string)).toEqual({ username: "akanksha", password: "correct horse" });
  });

  it("shows the backend's message when sign-in fails", async () => {
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(json({ detail: "invalid username or password" }, 401))));
    const user = userEvent.setup();

    render(<App />);
    await user.type(await screen.findByLabelText("Username or e-mail"), "x");
    await user.type(screen.getByLabelText("Password"), "y");
    await user.click(screen.getByRole("button", { name: /sign in/i }));

    expect(await screen.findByRole("alert")).toHaveTextContent("invalid username or password");
  });
});

describe("Transcript", () => {
  const segment = (id: string, source: "mic" | "system", start: number, text: string): Segment => ({
    id, conversation_id: "c1", transcript_id: "t1", source_segment_id: null, source, speaker_label: null, language: null, start_ms: start, end_ms: start + 1000, text,
  });

  it("labels tracks, never invents speakers, and plays on click", async () => {
    const onPlay = vi.fn();
    const segments = [segment("s1", "mic", 0, "नमस्ते सबको"), segment("s2", "system", 65_000, "Hello everyone")];
    render(<Transcript segments={segments} activeId={undefined} focusId={null} onPlay={onPlay} />);

    expect(screen.getByText("Speakers not identified yet")).toBeInTheDocument();
    expect(screen.getByText("नमस्ते सबको")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Play from 1:05" }));
    expect(onPlay).toHaveBeenCalledWith(segments[1]);
  });

  it("shows anonymous speaker labels from diarization", () => {
    const segments = [
      { ...segment("s1", "mic", 0, "Budget final hai?"), speaker_label: "Speaker 1" },
      { ...segment("s2", "mic", 2000, "Haan, final."), speaker_label: "Speaker 2" },
      { ...segment("s3", "mic", 4000, "Theek hai."), speaker_label: "Speaker 1" },
    ];
    render(<Transcript segments={segments} activeId={undefined} focusId={null} onPlay={vi.fn()} />);

    expect(screen.getByText("2 speakers · unnamed")).toBeInTheDocument();
    expect(screen.getAllByText("Speaker 1")).toHaveLength(2);
    expect(screen.queryByText("Speakers not identified yet")).not.toBeInTheDocument();
  });
});
