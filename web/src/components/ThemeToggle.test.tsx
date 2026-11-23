import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

import { tokens } from "../api/client";
import { AuthProvider, useAuth } from "../auth/AuthContext";
import { applyTheme, resolveTheme } from "../lib/theme";
import { Layout } from "./Layout";

const USER = { id: "u1", username: "asha", display_name: "Asha", role: "member", is_active: true, auth_provider: "local" };

function mockDark(dark: boolean) {
  const listeners: (() => void)[] = [];
  const query = {
    get matches() { return dark; },
    addEventListener: (_: string, fn: () => void) => listeners.push(fn),
    removeEventListener: () => undefined,
  };
  vi.stubGlobal("matchMedia", vi.fn(() => query));
  return (next: boolean) => { dark = next; listeners.forEach((fn) => fn()); };
}  // prettier-ignore

function serve(theme: string, failSave = false) {
  const calls: { url: string; method: string; body?: unknown }[] = [];
  vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    calls.push({ url, method: init?.method ?? "GET", body: init?.body });
    if (url.endsWith("/auth/refresh")) {
      return Promise.resolve(new Response(JSON.stringify({ access_token: "a", refresh_token: "r", token_type: "bearer" }), { status: 200 }));
    }
    if (url.endsWith("/auth/me/preferences")) {
      if (failSave) return Promise.resolve(new Response("{}", { status: 500 }));
      const body = JSON.parse(String(init?.body));
      return Promise.resolve(new Response(JSON.stringify({ ...USER, ui_theme: body.ui_theme }), { status: 200 }));
    }
    return Promise.resolve(new Response(JSON.stringify({ ...USER, ui_theme: theme }), { status: 200 }));
  }));
  return calls;
}  // prettier-ignore

function SignedIn() {
  return useAuth().state.status === "signed_in" ? <Layout /> : null;
}

async function renderSignedIn() {
  sessionStorage.setItem("smriti.refresh", "r");
  render(<MemoryRouter><AuthProvider><SignedIn /></AuthProvider></MemoryRouter>);
  return screen.findByRole("radiogroup", { name: "Theme" });
}

describe("theme", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    tokens.clear();
    localStorage.clear();
  });

  it("follows the operating system by default, live", () => {
    const setDark = mockDark(true);
    applyTheme("system");
    expect(document.documentElement.dataset.theme).toBe("dark");
    setDark(false);
    expect(document.documentElement.dataset.theme).toBe("light");
    expect(resolveTheme("dark")).toBe("dark");
  });

  it("applies the account's saved choice and saves a new one", async () => {
    mockDark(false);
    const calls = serve("dark");
    await renderSignedIn();
    await waitFor(() => expect(document.documentElement.dataset.theme).toBe("dark"));
    expect(screen.getByRole("radio", { name: /Dark/ })).toHaveAttribute("aria-checked", "true");

    await userEvent.click(screen.getByRole("radio", { name: /Light/ }));
    expect(document.documentElement.dataset.theme).toBe("light");
    const save = calls.find((c) => c.url.endsWith("/auth/me/preferences"))!;
    expect(save.method).toBe("PUT");
    expect(JSON.parse(String(save.body))).toEqual({ ui_theme: "light" });
    expect(localStorage.getItem("smriti.theme")).toBe("light");
    await waitFor(() => expect(screen.getByRole("radio", { name: /Light/ })).toHaveAttribute("aria-checked", "true"));
  });

  it("goes back to the previous theme if saving fails", async () => {
    mockDark(false);
    serve("system", true);
    await renderSignedIn();
    await userEvent.click(screen.getByRole("radio", { name: /Dark/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't save the theme.");
    expect(document.documentElement.dataset.theme).toBe("light");
    expect(screen.getByRole("radio", { name: /System/ })).toHaveAttribute("aria-checked", "true");
  });
});
