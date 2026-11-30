import { render, screen } from "@testing-library/react";

import { LoginPage } from "./LoginPage";

vi.mock("../auth/AuthContext", () => ({ useAuth: () => ({ signIn: vi.fn() }) }));

function providers(body: unknown) {
  vi.stubGlobal("fetch", vi.fn(() =>
    Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } })),
  ));
}  // prettier-ignore

describe("LoginPage", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    window.history.replaceState(null, "", "/");
  });

  it("offers Google next to the password while both are on", async () => {
    providers({ google: true, google_domain: "eko.co.in", password: true });
    render(<LoginPage />);
    const google = await screen.findByRole("link", { name: /Sign in with Google/ });
    expect(google).toHaveAttribute("href", "/api/auth/google/start");
    expect(screen.getByText(/Use your Eko Google account \(…@eko.co.in\)/)).toBeInTheDocument();
    expect(screen.getByLabelText("Password")).toBeVisible();
  });

  it("hides the password behind the emergency admin sign-in when it is off", async () => {
    providers({ google: true, google_domain: "eko.co.in", password: false });
    render(<LoginPage />);
    expect(await screen.findByText("Emergency admin sign-in")).toBeInTheDocument();
    expect(screen.getByLabelText("Password")).not.toBeVisible();
  });

  it("keeps the password form alone when Google is not set up", async () => {
    providers({ google: false, google_domain: "eko.co.in", password: true });
    render(<LoginPage />);
    expect(await screen.findByLabelText("Password")).toBeVisible();
    expect(screen.queryByRole("link", { name: /Google/ })).toBeNull();
  });

  it("explains why Google sign-in was refused, once", async () => {
    window.history.replaceState(null, "", "/?signin_error=missing_domain");
    providers({ google: true, google_domain: "eko.co.in", password: false });
    render(<LoginPage />);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Personal Google accounts can't sign in. Use your Eko Google account (…@eko.co.in).",
    );
    expect(window.location.search).toBe("");
  });
});
