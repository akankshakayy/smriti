import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { SetPasswordPage, tokenFromHash } from "./SetPasswordPage";

const INFO = { username: "priya.s", display_name: "Priya Sharma", expires_at: "2026-12-03T10:00:00Z" };

function serve(check: number) {
  const bodies: unknown[] = [];
  vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    bodies.push(JSON.parse(String(init?.body ?? "null")));
    const status = String(input).endsWith("/check") ? check : 200;
    const body = status === 200 ? INFO : { detail: "this link has expired; ask an admin for a new one" };
    return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
  }));
  return bodies;
}  // prettier-ignore

describe("SetPasswordPage", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    window.location.hash = "";
  });

  it("reads the token from the fragment only", () => {
    expect(tokenFromHash("#token=abc-_123")).toBe("abc-_123");
    expect(tokenFromHash("")).toBe("");
  });

  it("lets the person choose their own password, then removes the token from the address bar", async () => {
    window.location.hash = "#token=tok123";
    const bodies = serve(200);
    render(<SetPasswordPage />);
    expect(await screen.findByText("Hello, Priya Sharma")).toBeInTheDocument();
    expect(window.location.hash).toBe("");
    const [first, second] = screen.getAllByLabelText(/password/i);
    await userEvent.type(first, "my own long password");
    await userEvent.type(second, "not the same password");
    await userEvent.click(screen.getByRole("button", { name: /Save my password/ }));
    expect(await screen.findByText(/not the same/)).toBeInTheDocument();
    await userEvent.clear(second);
    await userEvent.type(second, "my own long password");
    await userEvent.click(screen.getByRole("button", { name: /Save my password/ }));
    expect(await screen.findByText("Password saved")).toBeInTheDocument();
    await waitFor(() => expect(bodies.at(-1)).toEqual({ token: "tok123", password: "my own long password" }));
  });

  it("explains a link that cannot be used", async () => {
    window.location.hash = "#token=old";
    serve(404);
    render(<SetPasswordPage />);
    expect(await screen.findByText("This link cannot be used")).toBeInTheDocument();
    expect(screen.getByText(/has expired/)).toBeInTheDocument();
  });
});
