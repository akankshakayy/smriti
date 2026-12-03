import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { tokens } from "../api/client";
import type { MyPreferences } from "../api/types";
import { App } from "../App";

// Settings (14.13). Synthetic data only.

function json(body: unknown, code = 200): Response {
  return new Response(JSON.stringify(body), { status: code, headers: { "Content-Type": "application/json" } });
}

const PREFS: MyPreferences = {
  summary_language: null, notification_channel: "in_app", digest_time: null, home_page: "my_smriti",
  action_board_view: "mine", delivery_available: ["in_app"], digest_available: false, default_summary_language: "English",
  time_zone: null, default_time_zone: "Asia/Kolkata", muted_notifications: [],
  notification_kinds: [
    { kind: "assignment_changed", label: "An action point is assigned to me", audience: "everyone" },
    { kind: "asr_fallback", label: "Transcription fell back", audience: "admins" },
  ],
};  // prettier-ignore

type Call = { method: string; path: string; body?: string };

function serve(role: "member" | "admin" = "member") {
  const calls: Call[] = [];
  vi.stubGlobal("fetch", vi.fn((url: string, init?: RequestInit) => {
    const path = url.split("?")[0];
    const method = init?.method ?? "GET";
    calls.push({ method, path, body: init?.body as string | undefined });
    if (path === "/api/auth/login") return Promise.resolve(json({ access_token: "a", refresh_token: "r", token_type: "bearer", expires_in: 900 }));
    if (path === "/api/auth/me") return Promise.resolve(json({ id: "u1", username: "asha", display_name: "Asha", role, is_active: true, auth_provider: "local" }));
    if (path === "/api/me/preferences") return Promise.resolve(json(method === "PUT" ? { ...PREFS, ...JSON.parse(String(init!.body)) } : PREFS));
    if (path === "/api/me/sessions") return Promise.resolve(json([
      { id: "s1", device: "Mozilla/5.0 (Windows NT 10.0) Chrome/120.0 Safari/537.36", started_at: "2026-12-03T09:00:00Z", last_active_at: "2026-12-03T10:00:00Z", ends_at: "2026-12-03T17:00:00Z", current: true },
      { id: "s2", device: "Mozilla/5.0 (Linux; Android 14) Chrome/120.0 Mobile Safari/537.36", started_at: "2026-12-02T09:00:00Z", last_active_at: "2026-12-02T10:00:00Z", ends_at: "2026-12-02T17:00:00Z", current: false },
    ]));
    if (path === "/api/me/shares") return Promise.resolve(json([
      { conversation_id: "c1", title: "Launch sync", created_at: "2026-12-01T10:00:00Z", shared_with: [{ user_id: "u2", name: "Bob", level: "viewer", since: "2026-12-01T11:00:00Z" }] },
    ]));
    if (path.startsWith("/api/me/sessions/") || path === "/api/me/profile") return Promise.resolve(method === "PUT" ? json({ display_name: "Asha V", has_photo: false }) : new Response(null, { status: 204 }));
    return Promise.resolve(json({ detail: "not found" }, 404));
  }));  // prettier-ignore
  return calls;
}

async function signIn(path: string) {
  window.history.pushState({}, "", path);
  const user = userEvent.setup();
  render(<App />);
  await user.type(await screen.findByLabelText("Username or e-mail"), "asha");
  await user.type(screen.getByLabelText("Password"), "pw");
  await user.click(screen.getByRole("button", { name: /sign in/i }));
  return user;
}

describe("SettingsPage", () => {
  beforeEach(() => {
    sessionStorage.clear();
    tokens.clear();
  });
  afterEach(() => vi.unstubAllGlobals());

  it("saves profile choices: summary language, time zone and name", async () => {
    const calls = serve();
    const user = await signIn("/settings");
    const language = await screen.findByRole("combobox", { name: /Language of summaries/ });
    await user.selectOptions(language, "Hindi");
    await waitFor(() => expect(calls.some((c) => c.method === "PUT" && c.path === "/api/me/preferences")).toBe(true));
    expect(JSON.parse(calls.find((c) => c.method === "PUT")!.body!)).toEqual({ summary_language: "Hindi" });

    await user.selectOptions(screen.getByRole("combobox", { name: /Time zone/ }), "Europe/London");
    await waitFor(() => expect(JSON.parse(calls.filter((c) => c.method === "PUT").at(-1)!.body!)).toEqual({ time_zone: "Europe/London" }));

    const name = screen.getByRole("textbox", { name: "Name" });
    await user.clear(name);
    await user.type(name, "Asha V");
    await user.click(screen.getByRole("button", { name: "Save name" }));
    await waitFor(() => expect(calls.some((c) => c.path === "/api/me/profile")).toBe(true));
    expect(await screen.findByText("Name saved.")).toBeInTheDocument();
  });

  it("turns a notification off and shows only kinds for members", async () => {
    const calls = serve();
    const user = await signIn("/settings/notifications");
    const box = await screen.findByRole("checkbox", { name: "An action point is assigned to me" });
    expect(box).toBeChecked();
    expect(screen.queryByText("Transcription fell back")).toBeNull(); // admins only
    await user.click(box);
    await waitFor(() => expect(calls.some((c) => c.method === "PUT")).toBe(true));
    expect(JSON.parse(calls.find((c) => c.method === "PUT")!.body!)).toEqual({ muted_notifications: ["assignment_changed"] });
  });

  it("lists devices and signs one out after confirming", async () => {
    const calls = serve();
    const user = await signIn("/settings/sessions");
    const rows = await screen.findAllByRole("listitem");
    expect(within(rows[0]).getByText(/Chrome on Windows/)).toBeInTheDocument();
    expect(within(rows[0]).getByText("This device")).toBeInTheDocument();
    await user.click(within(rows[1]).getByRole("button", { name: "Sign out" }));
    const dialog = screen.getByRole("dialog", { name: /Sign out Chrome on Android/ });
    expect(calls.some((c) => c.path === "/api/me/sessions/s2/sign-out")).toBe(false); // nothing before confirming
    await user.click(within(dialog).getByRole("button", { name: "Sign out" }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST" && c.path === "/api/me/sessions/s2/sign-out")).toBe(true));
  });

  it("shows who my meetings are shared with; Admin only for admins", async () => {
    serve();
    await signIn("/settings/privacy");
    expect(await screen.findByText("Launch sync")).toBeInTheDocument();
    expect(screen.getByText("Bob · viewer")).toBeInTheDocument();
    const nav = screen.getByRole("navigation", { name: "Settings sections" });
    expect(within(nav).queryByRole("link", { name: /Admin/ })).toBeNull();
  });
});
