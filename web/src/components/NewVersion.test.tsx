import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { tokens } from "../api/client";
import { App } from "../App";

// 14.17: an app left open across a deploy compares its build (the meta tag the web
// build writes) with the server's (/about web_build), at start, every few minutes and
// on focus, and offers "A new version is available – Reload" when they differ.

function json(body: unknown, code = 200): Response {
  return new Response(JSON.stringify(body), { status: code, headers: { "Content-Type": "application/json" } });
}

function serve(server: { build: string | null }) {
  const abouts: number[] = [];
  vi.stubGlobal("fetch", vi.fn((url: string) => {
    const path = url.split("?")[0];
    if (path === "/api/auth/login") return Promise.resolve(json({ access_token: "a", refresh_token: "r", token_type: "bearer", expires_in: 900 }));
    if (path === "/api/auth/me") return Promise.resolve(json({ id: "u1", username: "asha", display_name: "Asha", role: "member", is_active: true, auth_provider: "local", has_photo: false }));
    if (path === "/api/about") { abouts.push(1); return Promise.resolve(json({ version: "0.1", release: "r1", environment: "test", web_build: server.build })); }
    return Promise.resolve(json({ detail: "not found" }, 404));
  }));  // prettier-ignore
  return abouts;
}

async function signIn() {
  window.history.pushState({}, "", "/settings/profile");
  const user = userEvent.setup();
  render(<App />);
  await user.type(await screen.findByLabelText("Username or e-mail"), "asha");
  await user.type(screen.getByLabelText("Password"), "pw");
  await user.click(screen.getByRole("button", { name: /sign in/i }));
  await vi.waitFor(() => expect(document.querySelector(".shell")).not.toBeNull());
}

describe("New version notice", () => {
  let meta: HTMLMetaElement;
  beforeEach(() => {
    sessionStorage.clear();
    tokens.clear();
    meta = document.createElement("meta");
    meta.name = "smriti-build";
    meta.content = "build-A";
    document.head.appendChild(meta);
  });
  afterEach(() => {
    meta.remove();
    vi.unstubAllGlobals();
  });

  it("stays quiet while the server serves this build, and offers a reload once it changes", async () => {
    const server = { build: "build-A" as string | null };
    const abouts = serve(server);
    await signIn();
    await vi.waitFor(() => expect(abouts.length).toBeGreaterThan(0));
    expect(screen.queryByText("A new version is available")).toBeNull();

    server.build = "build-B"; // a deploy while the app is open
    await act(async () => {
      window.dispatchEvent(new Event("focus"));
    });
    expect(await screen.findByText("A new version is available")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Reload" })).toBeInTheDocument();
  });

  it("makes no claim when the server does not know its build (development)", async () => {
    const abouts = serve({ build: null });
    await signIn();
    await vi.waitFor(() => expect(abouts.length).toBeGreaterThan(0));
    await act(async () => {
      window.dispatchEvent(new Event("focus"));
    });
    expect(screen.queryByText("A new version is available")).toBeNull();
  });
});
