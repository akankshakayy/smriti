import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

import type { ActionPoint } from "../api/types";
import { MeetingActionPoints } from "./MeetingActionPoints";

vi.mock("../auth/AuthContext", () => ({
  useUser: () => ({ id: "u-priya", username: "priya", display_name: "Priya", role: "member" }),
}));

const POINT: ActionPoint = {
  id: "p1", title: "Call the vendor", description: null, workspace_id: null, origin_conversation_id: "c1",
  origin_conversation_title: "Planning", evidence_segment_ids: ["s1"], status: "open",
  assignees: [{ id: "a1", display_name: "Priya", user_id: "u-priya", person_id: null, speaker_label: null,
                confirmed: true, status: "pending", evidence_segment_ids: ["s1"] }],
  deadline: { id: "d1", due_date: "2026-11-30", stated_as: null, quote: null, source: "smriti_set",
              reason: "No deadline was said", evidence_segment_ids: [], acceptance: "pending", active: true,
              set_by: null, set_by_name: null, accepted_by: null, accepted_by_name: null, accepted_at: null,
              created_at: "2026-11-23T10:00:00Z" },
  deadline_history: [], blocked_by: [], blocks: [], mentions: [], proposals: [], closed_at: null,
  created_at: "2026-11-23T10:00:00Z",
};  // prettier-ignore

function serve(points: ActionPoint[]) {
  const calls: { url: string; method: string; body?: unknown }[] = [];
  vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    calls.push({ url: String(input), method, body: init?.body });
    const body = method === "GET" ? points : { ...points[0], deadline: { ...points[0].deadline, acceptance: "accepted" } };
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  }));
  return calls;
}

describe("MeetingActionPoints", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("lists this meeting's action points with the board's accept and change controls", async () => {
    const calls = serve([POINT]);
    render(<MemoryRouter><MeetingActionPoints conversationId="c1" /></MemoryRouter>);
    const card = await screen.findByRole("article", { name: "Call the vendor" });
    expect(calls[0].url).toContain("conversation_id=c1");
    expect(within(card).queryByText(/hear where it was said/)).toBeNull(); // already on that meeting
    expect(within(card).getByText(/Set by Smriti – please accept/)).toBeInTheDocument();

    await userEvent.click(within(card).getByRole("button", { name: /Accept/ }));
    expect(calls.at(-1)!.url).toMatch(/\/action-points\/p1\/deadline\/accept$/);
    expect(await within(card).findByText(/Set by Smriti · accepted by/)).toBeInTheDocument();

    await userEvent.click(within(card).getByRole("button", { name: "Change" }));
    await userEvent.type(within(card).getByLabelText("New deadline for Call the vendor"), "2026-12-05");
    await userEvent.click(within(card).getByRole("button", { name: "Save" }));
    expect(calls.at(-1)).toMatchObject({ method: "PUT" });
    expect(JSON.parse(String(calls.at(-1)!.body))).toEqual({ due_date: "2026-12-05", reason: null });
  });

  it("shows nothing when the meeting has no action points", async () => {
    const calls = serve([]);
    const { container } = render(<MemoryRouter><MeetingActionPoints conversationId="c1" /></MemoryRouter>);
    await vi.waitFor(() => expect(calls).toHaveLength(1));
    await new Promise((r) => setTimeout(r, 20));
    expect(container.querySelector("section")).toBeNull();
  });
});
