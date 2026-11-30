import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { AdminUser, BulkInviteRow } from "../api/types";
import { AdminUsersPage, parsePeople, setupUrl } from "./AdminUsersPage";

vi.mock("../auth/AuthContext", () => ({
  useUser: () => ({ id: "me", username: "root", display_name: "Root", role: "admin", is_active: true, auth_provider: "local" }),
}));

const PEOPLE: AdminUser[] = [
  { id: "me", username: "root", display_name: "Root", role: "admin", is_active: true, auth_provider: "local", email: null, invite_pending: false },
  { id: "p1", username: "priya.s", display_name: "Priya Sharma", role: "member", is_active: true, auth_provider: "local", email: "priya.s@example.com", invite_pending: true },
];  // prettier-ignore
const LINK = { user: PEOPLE[1], setup_token: "tok-1", expires_at: "2026-12-03T10:00:00Z" };
const BULK: BulkInviteRow[] = [
  { display_name: "Asha Rao", email: "asha@example.com", created: true, error: null, result: { ...LINK, setup_token: "tok-2" } },
  { display_name: "Typo", email: "nope", created: false, error: "'nope' is not an e-mail address", result: null },
];  // prettier-ignore

function serve() {
  const calls: { url: string; body: unknown }[] = [];
  vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    calls.push({ url, body: JSON.parse(String(init?.body ?? "null")) });
    const body = url.endsWith("/invite/bulk") ? BULK : url.endsWith("/invite") || url.endsWith("/setup-link") ? LINK : PEOPLE;
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  }));
  return calls;
}  // prettier-ignore

describe("AdminUsersPage", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("parses names and e-mails, skipping a header row and blank lines", () => {
    expect(parsePeople("Name, Email\nPriya Sharma, priya@example.com\n\nRavi\travi@example.com\nno email here")).toEqual([
      { display_name: "Priya Sharma", email: "priya@example.com" },
      { display_name: "Ravi", email: "ravi@example.com" },
    ]);
    expect(setupUrl("a b")).toMatch(/\/set-password#token=a%20b$/);
  });

  it("shows invited people and creates one with a one-time link, never a password field", async () => {
    const calls = serve();
    render(<AdminUsersPage />);
    expect(await screen.findByText("Invited: password not set")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Add person/ }));
    expect(document.querySelector('input[type="password"]')).toBeNull();
    await userEvent.type(screen.getByLabelText("Name"), "Priya Sharma");
    await userEvent.type(screen.getByLabelText("E-mail"), "priya.s@example.com");
    await userEvent.click(screen.getByRole("button", { name: /Create and get link/ }));
    const link = await screen.findByLabelText("One-time link");
    expect((link as HTMLInputElement).value).toMatch(/set-password#token=tok-1$/);
    expect(calls.find((c) => c.url.endsWith("/invite"))?.body).toMatchObject({ display_name: "Priya Sharma", email: "priya.s@example.com" });
    expect(screen.getByText(/Send it to them yourself/)).toBeInTheDocument();
  });

  it("creates several at once and reports each row", async () => {
    const calls = serve();
    render(<AdminUsersPage />);
    await screen.findByText("Priya Sharma");
    await userEvent.click(screen.getByRole("button", { name: /Add several/ }));
    await userEvent.type(screen.getByRole("textbox"), "Asha Rao, asha@example.com{enter}Typo, nope@x");
    expect(screen.getByText(/2 people found/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Create 2 and get links/ }));
    expect(await screen.findByText("1 of 2 accounts created")).toBeInTheDocument();
    expect(screen.getByText(/is not an e-mail address/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Copy all links/ })).toBeInTheDocument();
    await waitFor(() => expect(calls.find((c) => c.url.endsWith("/invite/bulk"))?.body).toMatchObject({ role: "member" }));
  });

  it("says when making someone an admin waits for a second admin", async () => {
    vi.stubGlobal("fetch", vi.fn((_input: RequestInfo | URL, init?: RequestInit) => {
      const body = init?.method === "PATCH" ? { ...PEOPLE[1], admin_grant_request_id: "r1" } : PEOPLE;
      const status = init?.method === "PATCH" ? 202 : 200;
      return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
    }));  // prettier-ignore
    render(<AdminUsersPage />);
    await userEvent.selectOptions(await screen.findByLabelText("Role of priya.s"), "admin");
    expect(await screen.findByRole("status")).toHaveTextContent(/needs another admin's approval/);
    expect(screen.getByLabelText("Role of root")).toBeDisabled();
  });
});
