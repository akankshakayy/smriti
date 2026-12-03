import { render, screen } from "@testing-library/react";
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
      if (path === "/api/me/counts") return Promise.resolve(json({ overdue: 1, to_confirm: 0 }));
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
    expect(await screen.findByLabelText("1 need you")).toBeInTheDocument();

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
