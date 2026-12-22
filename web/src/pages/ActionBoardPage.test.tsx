import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

import type { ActionDeadline, ActionPoint } from "../api/types";
import { ActionBoardPage, deadlineLabel } from "./ActionBoardPage";

vi.mock("../auth/AuthContext", () => ({
  useUser: () => ({ id: "u-priya", username: "priya", display_name: "Priya", role: "member" }),
}));

const deadline = (over: Partial<ActionDeadline>): ActionDeadline => ({
  id: "d1", due_date: "2026-10-23", stated_as: null, quote: null, source: "stated", reason: null,
  evidence_segment_ids: ["s1"], acceptance: "binding", active: true, set_by: null, set_by_name: null,
  accepted_by: null, accepted_by_name: null, accepted_at: null, created_at: "2026-10-20T10:00:00Z", ...over,
});  // prettier-ignore

const point = (over: Partial<ActionPoint>): ActionPoint => ({
  id: "p1", title: "Send the deck", description: null, workspace_id: null, origin_conversation_id: "c1",
  origin_conversation_title: "Planning", evidence_segment_ids: ["s1"], status: "open",
  assignees: [{ id: "a1", display_name: "Priya", user_id: "u-priya", person_id: null, speaker_label: null,
                confirmed: true, status: "pending", evidence_segment_ids: ["s1"] }],
  deadline: null, deadline_history: [], blocked_by: [], blocks: [], mentions: [], proposals: [],
  closed_at: null, created_at: "2026-10-20T10:00:00Z", ...over,
});  // prettier-ignore

const POINTS: ActionPoint[] = [
  point({ id: "p1", status: "overdue",
          deadline: deadline({ stated_as: "by Friday", source: "stated" }) }),
  point({ id: "p2", title: "Call the vendor", origin_conversation_title: "Review",
          deadline: deadline({ source: "smriti_set", acceptance: "pending", reason: "No deadline was said…",
                               evidence_segment_ids: [] }),
          proposals: [{ id: "x1", assignee_id: "a1", conversation_id: "c2", conversation_title: "Review",
                        proposed_status: "done", quote: "the call is done", segment_ids: ["s9"], state: "pending",
                        decided_by: null, decided_at: null, created_at: "2026-10-22T10:00:00Z" }] }),
  point({ id: "p3", title: "Book the room",
          assignees: [{ id: "a3", display_name: "unconfirmed (Speaker 2)", user_id: null, person_id: null,
                        speaker_label: "Speaker 2", confirmed: false, status: "pending", evidence_segment_ids: [] }],
          deadline: deadline({ source: "manual", acceptance: "accepted", set_by_name: "Anil" }) }),
];  // prettier-ignore

type Call = { url: string; method: string; body?: unknown };

function serve(points: ActionPoint[] = POINTS, view = "mine") {
  const calls: Call[] = [];
  vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    calls.push({ url, method: init?.method ?? "GET", body: init?.body });
    const method = init?.method ?? "GET";
    const body =
      url.endsWith("/me/preferences") ? { action_board_view: view }
      : method === "GET" ? points
      : url.includes("/decision") ? { ...points[1], status: "done", proposals: [] }
      : points.find((p) => url.includes(`/action-points/${p.id}/`)) ?? points[1];
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  }));
  return calls;
}

describe("ActionBoardPage", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("labels every deadline by its source", () => {
    expect(deadlineLabel(null).text).toBe("No deadline");
    expect(deadlineLabel(deadline({ stated_as: "by Friday" })).text).toMatch(/^Stated: “by Friday” · /);
    const smriti = deadlineLabel(deadline({ source: "smriti_set", acceptance: "pending" }));
    expect(smriti.text).toMatch(/^Set by Smriti – please accept · /);
    expect(smriti.needsAcceptance).toBe(true);
    expect(deadlineLabel(deadline({ source: "manual", acceptance: "accepted", set_by_name: "Anil" })).text)
      .toMatch(/^Changed by Anil · /);
    expect(deadlineLabel(deadline({ source: "smriti_set", acceptance: "accepted", accepted_by_name: "Priya" })).text)
      .toMatch(/^Set by Smriti · accepted by Priya · /);
  });

  it("opens on the view chosen in My Smriti's preferences", async () => {
    const calls = serve(POINTS, "all");
    render(<MemoryRouter><ActionBoardPage /></MemoryRouter>);
    await waitFor(() => expect(screen.getByRole("button", { name: "All I can see" })).toHaveAttribute("aria-pressed", "true"));
    await waitFor(() => expect(calls.at(-1)!.url).not.toContain("mine=true"));
  });

  it("shows mine by default, overdue in red, and links to the cited moment", async () => {
    const calls = serve();
    render(<MemoryRouter><ActionBoardPage /></MemoryRouter>);
    const overdue = await screen.findByRole("article", { name: "Send the deck" });
    expect(calls.find((c) => c.url.includes("/action-points"))!.url).toContain("mine=true");
    expect(within(overdue).getByText("Overdue")).toHaveClass("pill-danger");
    expect(overdue).toHaveClass("is-overdue");
    expect(within(overdue).getByRole("link", { name: /hear where it was said/ })).toHaveAttribute(
      "href", "/conversations/c1?seg=s1",
    );
    const unconfirmed = screen.getByRole("article", { name: "Book the room" });
    // 10.67: never "Speaker 2": the owner is to be confirmed.
    expect(within(unconfirmed).getByText("Owner: to be confirmed")).toBeInTheDocument();
    expect(within(unconfirmed).queryByText(/Speaker \d/)).toBeNull();
    expect(within(unconfirmed).getByText(/^Changed by Anil/)).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Overdue" }));
    await waitFor(() => expect(calls.at(-1)!.url).toContain("action_status=overdue"));
    await userEvent.click(screen.getByRole("button", { name: "All I can see" }));
    await waitFor(() => expect(calls.at(-1)!.url).not.toContain("mine=true"));
  });

  it("lets an assignee update their status, accept a deadline and confirm a proposal", async () => {
    const calls = serve();
    render(<MemoryRouter><ActionBoardPage /></MemoryRouter>);
    const vendor = await screen.findByRole("article", { name: "Call the vendor" });

    await userEvent.selectOptions(within(vendor).getByLabelText("My status for Call the vendor"), "in_progress");
    expect(calls.at(-1)).toMatchObject({ method: "PATCH" });
    expect(calls.at(-1)!.url).toMatch(/\/action-points\/p2\/assignees\/a1$/);

    expect(within(vendor).getByText(/Set by Smriti – please accept/)).toBeInTheDocument();
    await userEvent.click(within(vendor).getByRole("button", { name: /Accept/ }));
    expect(calls.at(-1)!.url).toMatch(/\/action-points\/p2\/deadline\/accept$/);

    expect(within(vendor).getByText("the call is done")).toBeInTheDocument();
    expect(within(vendor).getByRole("link", { name: "“Review”" })).toHaveAttribute("href", "/conversations/c2?seg=s9");
    await userEvent.click(within(vendor).getByRole("button", { name: /Confirm/ }));
    const decision = calls.at(-1)!;
    expect(decision.url).toMatch(/\/action-points\/proposals\/x1\/decision$/);
    expect(JSON.parse(String(decision.body))).toEqual({ decision: "confirm" });
    await waitFor(() =>
      expect(
        screen.getByRole("article", { name: "Call the vendor" }).querySelector("[data-status]"),
      ).toHaveAttribute("data-status", "done"),
    );
  });

  it("changes a deadline with a date", async () => {
    const calls = serve();
    render(<MemoryRouter><ActionBoardPage /></MemoryRouter>);
    const deck = await screen.findByRole("article", { name: "Send the deck" });
    await userEvent.click(within(deck).getByRole("button", { name: "Change" }));
    await userEvent.type(within(deck).getByLabelText("New deadline for Send the deck"), "2026-11-05");
    await userEvent.click(within(deck).getByRole("button", { name: "Save" }));
    const change = calls.at(-1)!;
    expect(change.method).toBe("PUT");
    expect(JSON.parse(String(change.body))).toEqual({ due_date: "2026-11-05", reason: null });
  });

  it("lets editors correct a title in place", async () => {
    const calls = serve([{ ...POINTS[0], can_edit: true }, POINTS[1]]);
    render(<MemoryRouter><ActionBoardPage /></MemoryRouter>);
    const deck = await screen.findByRole("article", { name: "Send the deck" });
    expect(screen.getByRole("article", { name: "Call the vendor" }).querySelector(".inline-edit-btn")).toBeNull();
    await userEvent.click(within(deck).getByRole("button", { name: "Edit title of Send the deck" }));
    const box = within(deck).getByLabelText("title of Send the deck");
    await userEvent.clear(box);
    await userEvent.type(box, "Send the final deck");
    await userEvent.click(within(deck).getByRole("button", { name: /Save/ }));
    const patch = calls.at(-1)!;
    expect(patch.method).toBe("PATCH");
    expect(patch.url).toMatch(/\/action-points\/p1$/);
    expect(JSON.parse(String(patch.body))).toEqual({ title: "Send the final deck" });
  });
});
