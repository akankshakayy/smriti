import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { vi } from "vitest";

import { InboxPage, notificationText } from "./InboxPage";

vi.mock("../auth/AuthContext", () => ({ useOptionalUser: () => ({ role: "admin" }) }));

const REQUESTS = [
  { id: "r1", created_at: "2026-12-20T10:00:00Z", kind: "assistant_invite", status: "pending", summary: "Create an account for Neha (member)", requested_by_name: "Asha", can_decide: true, result: null },
  { id: "r2", created_at: "2026-12-20T10:00:00Z", kind: "assistant_role", status: "pending", summary: "Make Ravi an admin", requested_by_name: "Me", can_decide: false, result: null },
];

describe("admin requests in the Inbox (13.1, 11.8)", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("lets a second admin approve, and never one's own", async () => {
    const calls: { url: string; body?: unknown }[] = [];
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      calls.push({ url, body: init?.body });
      const body = url.includes("/admin/approval-requests?") ? REQUESTS : url.includes("/decision") ? REQUESTS[0] : [];
      return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
    }));
    render(<MemoryRouter><InboxPage /></MemoryRouter>);
    const mine = await screen.findByRole("listitem", { name: "Make Ravi an admin" });
    expect(within(mine).getByText("Waiting for another admin")).toBeInTheDocument();
    expect(within(mine).queryByRole("button")).toBeNull();
    const theirs = screen.getByRole("listitem", { name: "Create an account for Neha (member)" });
    await userEvent.click(within(theirs).getByRole("button", { name: /Approve/ }));
    expect(calls.at(-1)!.url).toMatch(/\/admin\/approval-requests\/r1\/decision$/);
    expect(JSON.parse(String(calls.at(-1)!.body))).toEqual({ decision: "approve" });
  });

  it("names the request in its notification", () => {
    expect(
      notificationText({ id: "n", created_at: "", kind: "admin_request", conversation_id: null, read_at: null, payload: { summary: "Make Ravi an admin" } }),
    ).toMatch(/asks for your approval: Make Ravi an admin/);
  });
});
