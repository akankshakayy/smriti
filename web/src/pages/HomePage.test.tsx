import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";

import type { ActionDeadline, ActionPoint, MyHome, MyPreferences } from "../api/types";

vi.mock("../auth/AuthContext", () => ({
  useUser: () => ({ id: "u-priya", username: "priya", display_name: "Priya", role: "member", ui_theme: "system" }),
  useAuth: () => ({ updateUser: () => undefined }),
}));

const deadline = (over: Partial<ActionDeadline>): ActionDeadline => ({
  id: "d1", due_date: "2026-12-02", stated_as: "today", quote: null, source: "stated", reason: null,
  evidence_segment_ids: ["s1"], acceptance: "binding", active: true, set_by: null, set_by_name: null,
  accepted_by: null, accepted_by_name: null, accepted_at: null, created_at: "2026-11-20T10:00:00Z", ...over,
});  // prettier-ignore

const point = (over: Partial<ActionPoint>): ActionPoint => ({
  id: "p1", title: "Send the deck", description: null, workspace_id: null, origin_conversation_id: "c1",
  origin_conversation_title: "Planning", evidence_segment_ids: ["s1"], status: "open",
  assignees: [{ id: "a1", display_name: "Priya", user_id: "u-priya", person_id: null, speaker_label: null,
                confirmed: true, status: "pending", evidence_segment_ids: ["s1"] }],
  deadline: deadline({}), deadline_history: [deadline({})], blocked_by: [], blocks: [], mentions: [], proposals: [],
  closed_at: null, created_at: "2026-11-20T10:00:00Z", ...over,
});  // prettier-ignore

const ref = (id: string, title: string, conversation = "c1") => ({
  id, title, status: "open" as const, origin_conversation_id: conversation, origin_conversation_title: "Planning",
});  // prettier-ignore

const late = point({ id: "p2", title: "File the report", status: "overdue",
                     deadline: deadline({ due_date: "2026-11-29", stated_as: "by Saturday" }) });  // prettier-ignore
const toAccept = point({
  id: "p3", title: "Book the room",
  deadline: deadline({ due_date: "2026-12-09", source: "smriti_set", acceptance: "pending", stated_as: null,
                       reason: "No deadline was said", evidence_segment_ids: [] }),
  deadline_history: [
    deadline({ id: "d3", due_date: "2026-12-09", source: "smriti_set", acceptance: "pending", stated_as: null, reason: "x" }),
    deadline({ id: "d2", due_date: "2026-12-05", source: "manual", acceptance: "changed", active: false, set_by_name: "Anil" }),
  ],
});  // prettier-ignore

const HOME: MyHome = {
  my_day: { today: "2026-12-02", week_ends: "2026-12-06", due_today: [point({})], due_this_week: [], overdue: [late],
            awaiting_acceptance: [toAccept] },
  blockers: {
    blocking_me: [{ point: ref("p1", "Send the deck"), waiting_on: { visible: false, point: null, assignees: [] },
                    since: "2026-11-25T10:00:00Z", kind: "dependency" }],
    waiting_on_me: [{ point: ref("p9", "Ship the build", "c2"), waiting_on: { visible: true, point: ref("p1", "Send the deck"), assignees: ["Priya"] },
                      since: "2026-11-26T10:00:00Z", kind: "dependency" }],
  },
  to_confirm: {
    speakers: [{ conversation_id: "c1", conversation_title: "Planning", speaker_labels: ["Speaker 3"], action_point_count: 2 }],
    proposals: [{ id: "x1", assignee_id: "a1", conversation_id: "c2", conversation_title: "Review", proposed_status: "done",
                  quote: "the deck went out", segment_ids: ["s9"], state: "pending", decided_by: null, decided_at: null,
                  created_at: "2026-11-27T10:00:00Z", action_point_id: "p1", action_point_title: "Send the deck", assignee_name: "Priya" }],
    approvals: [],
    notices: [{ kind: "break_glass_started", conversation_id: "c1", conversation_title: "Planning", created_at: "2026-11-27T09:00:00Z",
                notification_id: "n1", details: { admin_username: "root", reason: "audit" } },
              { kind: "deletion_pending", conversation_id: "c1", conversation_title: "Planning", created_at: "2026-11-27T08:00:00Z",
                notification_id: null, details: {} }],
  },
  meetings: [{ id: "c1", title: "Planning", meeting_type: "in_room", created_at: "2026-11-20T10:00:00Z", role: "owner",
               pipeline_state: "succeeded", summary_status: "ready", my_action_points: [ref("p1", "Send the deck")] },
             { id: "c2", title: "Review", meeting_type: "online", created_at: "2026-11-19T10:00:00Z", role: "attended",
               pipeline_state: "running", summary_status: "processing", my_action_points: [] }],
  commitments: [late, point({}), toAccept, point({ id: "p4", title: "Old task", status: "done" })],
  counts: { overdue: 1, to_confirm: 4 },
};  // prettier-ignore

const EMPTY: MyHome = {
  my_day: { today: "2026-12-02", week_ends: "2026-12-06", due_today: [], due_this_week: [], overdue: [], awaiting_acceptance: [] },
  blockers: { blocking_me: [], waiting_on_me: [] },
  to_confirm: { speakers: [], proposals: [], approvals: [], notices: [] },
  meetings: [], commitments: [], counts: { overdue: 0, to_confirm: 0 },
};  // prettier-ignore

const PREFS: MyPreferences = {
  summary_language: null, notification_channel: "in_app", digest_time: null, home_page: "my_smriti",
  action_board_view: "mine", delivery_available: ["in_app"], digest_available: false, default_summary_language: "English",
};  // prettier-ignore

type Call = { url: string; method: string; body?: string };

function serve(home: MyHome = HOME, prefs: MyPreferences = PREFS) {
  const calls: Call[] = [];
  vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    calls.push({ url, method, body: init?.body as string | undefined });
    const body =
      url.endsWith("/me/home") ? home
      : url.endsWith("/me/preferences") ? (method === "PUT" ? { ...prefs, ...JSON.parse(String(init!.body)) } : prefs)
      : url.endsWith("/questions") ? { id: "q1", status: "pending" }
      : url.includes("/action-points/") ? point({})
      : {};
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  }));
  return calls;
}  // prettier-ignore

function Where() {
  const location = useLocation();
  return <div data-testid="where">{location.pathname + location.search}</div>;
}

async function renderHome() {
  const { HomePage } = await import("./HomePage");
  render(
    <MemoryRouter initialEntries={["/"]}>
      <Routes>
        <Route path="/" element={<HomePage />} />
        <Route path="*" element={<Where />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("HomePage", () => {
  beforeEach(() => vi.resetModules());
  afterEach(() => vi.unstubAllGlobals());

  it("opens the chosen start page on first landing only", async () => {
    serve(HOME, { ...PREFS, home_page: "conversations" });
    await renderHome();
    expect(await screen.findByTestId("where")).toHaveTextContent("/conversations");
  });

  it("shows my day with overdue first and accepts a Smriti deadline inline", async () => {
    const calls = serve();
    const refreshed = vi.fn();
    window.addEventListener("smriti:counts", refreshed);
    await renderHome();
    const day = await screen.findByRole("region", { name: "My day" });
    const overdue = within(day).getByLabelText("Overdue");
    expect(within(overdue).getByRole("article", { name: "File the report" })).toHaveClass("is-overdue");
    expect(within(day).getByLabelText(/Due today/)).toHaveTextContent("Send the deck");
    expect(within(day).getByLabelText(/Due this week/)).toHaveTextContent("Nothing else due this week.");
    const waiting = within(day).getByLabelText(/waiting for you/);
    const card = within(waiting).getByRole("article", { name: "Book the room" });
    expect(within(card).getByText(/Set by Smriti – please accept/)).toBeInTheDocument();
    await userEvent.click(within(card).getByRole("button", { name: /Accept/ }));
    await waitFor(() => expect(calls.some((c) => c.url.endsWith("/action-points/p3/deadline/accept"))).toBe(true));
    await waitFor(() => expect(refreshed).toHaveBeenCalled());
    expect(calls.filter((c) => c.url.endsWith("/me/home")).length).toBe(2);
    window.removeEventListener("smriti:counts", refreshed);
  });

  it("shows blockers without naming what I cannot open, and what waits on me", async () => {
    serve();
    await renderHome();
    const blockers = await screen.findByRole("region", { name: "My blockers" });
    expect(within(blockers).getByText(/Waits on an action point you cannot open/)).toBeInTheDocument();
    expect(within(blockers).getByRole("link", { name: "Ship the build" })).toHaveAttribute("href", "/conversations/c2");
    expect(within(blockers).getByText(/Waits on your/)).toBeInTheDocument();
  });

  it("lists what to confirm, decides a proposal and marks a notice read", async () => {
    const calls = serve();
    await renderHome();
    const confirm = await screen.findByRole("region", { name: "To confirm" });
    expect(within(confirm).getByText(/Name Speaker 3 in/)).toBeInTheDocument();
    expect(within(confirm).getByText(/2 action points wait for a confirmed name/)).toBeInTheDocument();
    expect(within(confirm).getByText(/emergency access/)).toBeInTheDocument();
    expect(within(confirm).getByText(/waits for an administrator's approval/)).toBeInTheDocument();
    await userEvent.click(within(confirm).getByRole("button", { name: "Confirm" }));
    await waitFor(() => expect(calls.some((c) => c.url.endsWith("/action-points/proposals/x1/decision"))).toBe(true));
    await userEvent.click(within(confirm).getByRole("button", { name: "Mark read" }));
    await waitFor(() => expect(calls.some((c) => c.url.endsWith("/notifications/n1/read"))).toBe(true));
  });

  it("shows my meetings with summary status and commitments with deadline history", async () => {
    serve();
    await renderHome();
    const meetings = await screen.findByRole("region", { name: "My meetings" });
    expect(within(meetings).getByText("Summary ready")).toBeInTheDocument();
    expect(within(meetings).getByText("Processing")).toBeInTheDocument();
    expect(within(meetings).getByText(/You spoke in it/)).toBeInTheDocument();
    const commitments = screen.getByRole("region", { name: "My commitments" });
    expect(within(commitments).getByText("3 open, 1 done or dropped.")).toBeInTheDocument();
    expect(within(commitments).getByText("Deadline history (2)")).toBeInTheDocument();
    expect(within(commitments).getByText(/Changed by Anil .* \(replaced\)/)).toBeInTheDocument();
  });

  it("asks about my work only and opens the answer", async () => {
    const calls = serve();
    await renderHome();
    const ask = await screen.findByRole("region", { name: "Ask about my work" });
    await userEvent.type(within(ask).getByLabelText("Question about my work"), "What did I promise?");
    await userEvent.click(within(ask).getByRole("button", { name: /Ask/ }));
    await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent("/ask?q=q1&scope=mine"));
    const post = calls.find((c) => c.url.endsWith("/questions"))!;
    expect(JSON.parse(post.body!)).toEqual({ question: "What did I promise?", scope: "mine" });
  });

  it("shows empty states for a new user", async () => {
    serve(EMPTY);
    await renderHome();
    expect(await screen.findByText("Nothing overdue.")).toBeInTheDocument();
    expect(screen.getByText("Nothing due today.")).toBeInTheDocument();
    expect(screen.getByText("No deadlines to accept.")).toBeInTheDocument();
    expect(screen.getByText("Nothing is blocking you.")).toBeInTheDocument();
    expect(screen.getByText("Nobody is waiting on you.")).toBeInTheDocument();
    expect(screen.getByText("Nothing waits for you.")).toBeInTheDocument();
    expect(screen.getByText(/No meetings yet/)).toBeInTheDocument();
    expect(screen.getByText("Nothing is assigned to you yet.")).toBeInTheDocument();
    // No scores or rankings anywhere: only facts.
    expect(document.body.textContent).not.toMatch(/score|rank|%/i);
  });

  it("saves preferences and says what is not delivered yet", async () => {
    const calls = serve();
    await renderHome();
    const prefs = await screen.findByRole("region", { name: "My preferences" });
    const language = await within(prefs).findByLabelText("Summary language");
    await userEvent.selectOptions(language, "Hindi");
    await waitFor(() => expect(calls.some((c) => c.method === "PUT")).toBe(true));
    expect(JSON.parse(calls.find((c) => c.method === "PUT")!.body!)).toEqual({ summary_language: "Hindi" });
    expect(within(prefs).getByText(/the digest is coming soon/)).toBeInTheDocument();
    await userEvent.selectOptions(within(prefs).getByLabelText("Notification channel"), "email");
    expect(JSON.parse(calls.filter((c) => c.method === "PUT").at(-1)!.body!)).toEqual({ notification_channel: "email" });
  });
});
