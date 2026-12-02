import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

import type { AppNotification, PendingProposal, ToolApproval } from "../api/types";
import { InboxPage, notificationText } from "./InboxPage";

const APPROVAL: ToolApproval = {
  id: "ap1", created_at: "2026-11-23T10:00:00Z", run_id: "r1", tool_name: "rename_conversation", risk: "write",
  arguments: { title: "Launch sync" }, approved_arguments: null, status: "pending", decided_by: null,
  decided_at: null, result: null, error: null, redacted: false,
};  // prettier-ignore

const PROPOSAL: PendingProposal = {
  id: "x1", assignee_id: "a1", conversation_id: "c2", conversation_title: "Review", proposed_status: "done",
  quote: "the deck is out", segment_ids: ["s9"], state: "pending", decided_by: null, decided_at: null,
  created_at: "2026-11-23T10:00:00Z", action_point_id: "p1", action_point_title: "Send the deck",
  assignee_name: "Priya",
};  // prettier-ignore

const NOTES: AppNotification[] = [
  { id: "n1", created_at: "2026-11-23T09:00:00Z", kind: "confirm_speakers", conversation_id: "c1",
    payload: { speaker_labels: ["Speaker 2"] }, read_at: null },
  { id: "n2", created_at: "2026-11-22T09:00:00Z", kind: "dependency_update", conversation_id: null,
    payload: { message: "A blocking action point is done", blocker_title: "Book room", dependent_title: "Send invites" },
    read_at: "2026-11-22T10:00:00Z" },
];  // prettier-ignore

function serve() {
  const calls: { url: string; method: string; body?: unknown }[] = [];
  vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    calls.push({ url, method, body: init?.body });
    const body =
      url.endsWith("/approvals") ? [APPROVAL]
      : url.endsWith("/action-points/proposals") ? [PROPOSAL]
      : url.endsWith("/notifications") ? NOTES
      : url.includes("/read") ? { ...NOTES[0], read_at: "2026-11-23T11:00:00Z" }
      : {};
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  }));
  return calls;
}

describe("InboxPage", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("approves a tool call, confirms a proposal and marks a notification read", async () => {
    const calls = serve();
    render(<MemoryRouter><InboxPage /></MemoryRouter>);

    const tool = await screen.findByRole("listitem", { name: "Tool rename_conversation" });
    expect(within(tool).getByText(/Launch sync/)).toBeInTheDocument();
    await userEvent.click(within(tool).getByRole("button", { name: /Approve/ }));
    expect(calls.at(-1)).toMatchObject({ method: "POST" });
    expect(calls.at(-1)!.url).toMatch(/\/approvals\/ap1\/decision$/);
    expect(JSON.parse(String(calls.at(-1)!.body))).toEqual({ decision: "approve" });
    expect(screen.queryByRole("listitem", { name: "Tool rename_conversation" })).toBeNull();
    expect(screen.getByText("Nothing to approve.")).toBeInTheDocument();

    const proposal = screen.getByRole("listitem", { name: "Proposal for Send the deck" });
    expect(within(proposal).getByText("the deck is out")).toBeInTheDocument();
    expect(within(proposal).getByRole("link", { name: /in “Review”/ })).toHaveAttribute("href", "/conversations/c2?seg=s9&play=1");
    await userEvent.click(within(proposal).getByRole("button", { name: /Reject/ }));
    expect(calls.at(-1)!.url).toMatch(/\/action-points\/proposals\/x1\/decision$/);
    expect(JSON.parse(String(calls.at(-1)!.body))).toEqual({ decision: "reject" });
    expect(screen.getByText("No proposals waiting.")).toBeInTheDocument();

    expect(screen.getByText("1 unread")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Mark as read/ }));
    expect(calls.at(-1)!.url).toMatch(/\/notifications\/n1\/read$/);
    expect(await screen.findAllByText("Read")).toHaveLength(2);
    expect(screen.queryByText(/unread/)).toBeNull();
  });

  it("edits a tool call's arguments before approving, refusing invalid JSON", async () => {
    const calls = serve();
    render(<MemoryRouter><InboxPage /></MemoryRouter>);

    const tool = await screen.findByRole("listitem", { name: "Tool rename_conversation" });
    await userEvent.click(within(tool).getByRole("button", { name: /Edit, then approve/ }));
    const box = within(tool).getByRole("textbox", { name: "Arguments for rename_conversation" });
    await userEvent.clear(box);
    await userEvent.type(box, "not json");
    await userEvent.click(within(tool).getByRole("button", { name: /Approve with these arguments/ }));
    expect(within(tool).getByRole("alert")).toHaveTextContent("valid JSON");
    expect(calls.some((c) => c.url.includes("/decision"))).toBe(false);

    await userEvent.clear(box);
    await userEvent.type(box, '{{"title": "Launch review"}');
    await userEvent.click(within(tool).getByRole("button", { name: /Approve with these arguments/ }));
    expect(calls.at(-1)!.url).toMatch(/\/approvals\/ap1\/decision$/);
    expect(JSON.parse(String(calls.at(-1)!.body))).toEqual({ decision: "approve", arguments: { title: "Launch review" } });
    expect(await screen.findByText("Nothing to approve.")).toBeInTheDocument();
  });

  it("puts each notification kind into words from its payload", () => {
    expect(notificationText(NOTES[0])).toBe("Confirm who Speaker 2 is: action points wait for their names.");
    expect(notificationText(NOTES[1])).toContain("A blocking action point is done (“Book room” → “Send invites”)");
    expect(notificationText({ ...NOTES[0], kind: "break_glass_started", payload: { admin_username: "ada", reason: "audit" } }))
      .toContain("ada");
    expect(notificationText({ ...NOTES[0], kind: "something_new", payload: {} })).toBe("something new");
  });
  it("words voice enrollment notifications without any audio or voiceprint", () => {
    const at = { id: "v", created_at: "2026-12-02T09:00:00Z", conversation_id: null, read_at: null };
    const text = (kind: string, payload: Record<string, unknown>) => notificationText({ ...at, kind, payload } as AppNotification);
    expect(text("voice_enrollment", { display_name: "Asha Rao", event: "enrolled", quality: "accepted" })).toBe("Asha Rao enrolled their voice (accepted).");
    expect(text("voice_enrollment", { display_name: "Asha Rao", event: "re_recorded", quality: "accepted" })).toBe("Asha Rao re-recorded their voice (accepted).");
    expect(text("voice_enrollment_digest", { day: "2026-12-01", new_enrollments: 2, re_recordings: 1, needs_re_recording: 3, deletions: 1 }))
      .toBe("Voice enrollment on 2026-12-01: 2 new, 1 re-recorded, 3 need re-recording, 1 deleted.");
    expect(text("voice_enroll_reminder", { reminded_by: "Root Admin" })).toMatch(/^Root Admin invites you to enroll your voice \(optional\)/);
  });
});
