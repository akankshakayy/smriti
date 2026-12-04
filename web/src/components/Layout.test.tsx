import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { tokens } from "../api/client";
import { App } from "../App";

// Phones (14.10): a bottom bar for the main pages and a menu drawer for the rest.

function json(body: unknown, code = 200): Response {
  return new Response(JSON.stringify(body), { status: code, headers: { "Content-Type": "application/json" } });
}

const USER = { id: "u1", username: "asha", display_name: "Asha", role: "member", is_active: true, auth_provider: "local" };

describe("Layout on phones", () => {
  beforeEach(() => {
    sessionStorage.clear();
    tokens.clear();
    vi.stubGlobal("fetch", vi.fn((url: string) => {
      const path = url.split("?")[0];
      if (path === "/api/auth/login") return Promise.resolve(json({ access_token: "a", refresh_token: "r", token_type: "bearer", expires_in: 900 }));
      if (path === "/api/auth/me") return Promise.resolve(json(USER));
      if (path === "/api/me/counts") return Promise.resolve(json({ overdue: 1, to_confirm: 0, awaiting_acceptance: 2, inbox: 4 }));
      if (path === "/api/conversations") return Promise.resolve(json([]));
      return Promise.resolve(json({ detail: "not found" }, 404));
    }));
  });
  afterEach(() => vi.unstubAllGlobals());

  it("offers the main pages in a bottom bar and the rest in a menu that closes", async () => {
    window.history.pushState({}, "", "/conversations");
    const user = userEvent.setup();
    render(<App />);
    await user.type(await screen.findByLabelText("Username or e-mail"), "asha");
    await user.type(screen.getByLabelText("Password"), "pw");
    await user.click(screen.getByRole("button", { name: /sign in/i }));

    const quick = await screen.findByRole("navigation", { name: "Quick" });
    for (const name of ["Home", "Meetings", "Ask", "Actions"]) expect(quick).toHaveTextContent(name);
    expect(await screen.findByLabelText("Actions: 3 need you")).toBeInTheDocument();
    expect(screen.getByLabelText("More: 4 in your inbox")).toBeInTheDocument();

    const sidebar = document.getElementById("main-sidebar")!;
    expect(sidebar).not.toHaveClass("open");
    await user.click(screen.getByRole("button", { name: "More pages" }));
    expect(sidebar).toHaveClass("open");
    expect(screen.getByRole("button", { name: "Open menu" })).toHaveAttribute("aria-expanded", "true");
    await user.keyboard("{Escape}");
    expect(sidebar).not.toHaveClass("open");

    await user.click(screen.getByRole("button", { name: "Open menu" }));
    await user.click(screen.getByRole("link", { name: /Search/ }));
    expect(sidebar).not.toHaveClass("open"); // navigating closes the menu
  });
});

describe("Sidebar counts", () => {
  beforeEach(() => {
    sessionStorage.clear();
    tokens.clear();
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("shows inbox and action point counts and refreshes them after a change and every minute", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let counts = { overdue: 1, to_confirm: 2, awaiting_acceptance: 3, inbox: 4 };
    const calls: string[] = [];
    vi.stubGlobal("fetch", vi.fn((url: string, init?: RequestInit) => {
      const path = url.split("?")[0];
      calls.push(`${init?.method ?? "GET"} ${path}`);
      if (path === "/api/auth/login") return Promise.resolve(json({ access_token: "a", refresh_token: "r", token_type: "bearer", expires_in: 900 }));
      if (path === "/api/auth/me") return Promise.resolve(json(USER));
      if (path === "/api/me/counts") return Promise.resolve(json(counts));
      if (path === "/api/conversations") return Promise.resolve(json([]));
      if (path === "/api/notifications/n1/read") return Promise.resolve(json({}));
      return Promise.resolve(json({ detail: "not found" }, 404));
    }));
    window.history.pushState({}, "", "/conversations");
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    render(<App />);
    await user.type(await screen.findByLabelText("Username or e-mail"), "asha");
    await user.type(screen.getByLabelText("Password"), "pw");
    await user.click(screen.getByRole("button", { name: /sign in/i }));

    const nav = await screen.findByRole("navigation", { name: "Main" });
    expect(await within(nav).findByLabelText("4 in your inbox")).toBeInTheDocument();
    expect(within(nav).getByLabelText("1 overdue")).toBeInTheDocument();
    expect(within(nav).getByLabelText("3 deadlines to accept")).toBeInTheDocument();
    expect(within(nav).getByLabelText("2 to confirm")).toBeInTheDocument();

    // A change anywhere (here: reading a notification) refreshes the counts.
    counts = { ...counts, inbox: 3 };
    const { markNotificationRead } = await import("../api/endpoints");
    await markNotificationRead("n1");
    await vi.advanceTimersByTimeAsync(500);
    expect(await within(nav).findByLabelText("3 in your inbox")).toBeInTheDocument();

    // And every minute.
    counts = { ...counts, overdue: 0 };
    await vi.advanceTimersByTimeAsync(60_000);
    await waitFor(() => expect(within(nav).queryByLabelText("1 overdue")).toBeNull());
  });
});
