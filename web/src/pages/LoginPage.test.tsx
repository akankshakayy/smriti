import { fireEvent, render, screen } from "@testing-library/react";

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

  it("puts Google before the password form", async () => {
    providers({ google: true, google_domain: "eko.co.in", password: true });
    render(<LoginPage />);
    const google = await screen.findByRole("link", { name: /Sign in with Google/ });
    const password = screen.getByLabelText("Password");
    expect(google.compareDocumentPosition(password) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("links the logo home", async () => {
    providers({ google: false, password: true });
    render(<LoginPage />);
    expect(screen.getByRole("link", { name: "Smriti home" })).toHaveAttribute("href", "/");
  });

  it("compares before and after with a slider that works from the keyboard", async () => {
    providers({ google: false, password: true });
    const { container } = render(<LoginPage />);
    const slider = screen.getByRole("slider", { name: /Compare the raw transcript/ });
    const figure = container.querySelector(".ba") as HTMLElement;
    expect(figure.style.getPropertyValue("--split")).toBe("50%");
    fireEvent.change(slider, { target: { value: "20" } });
    expect(figure.style.getPropertyValue("--split")).toBe("20%");
    expect(slider).toHaveAttribute("aria-valuetext", "80% summary shown");
    expect(screen.getByText(/made up for this page/)).toBeInTheDocument();
  });

  it("opens one feature at a time", async () => {
    providers({ google: false, password: true });
    render(<LoginPage />);
    const first = screen.getByRole("button", { name: /Hindi, English and Hinglish/ });
    const deadlines = screen.getByRole("button", { name: /honest deadlines/ });
    expect(first).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("img", { name: /Sample screen: Hindi/ })).toBeInTheDocument();
    fireEvent.click(deadlines);
    expect(deadlines).toHaveAttribute("aria-expanded", "true");
    expect(first).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("img", { name: /Sample screen: Hindi/ })).toBeNull();
    expect(screen.getByRole("img", { name: /Sample screen: Action points/ })).toBeInTheDocument();
  });
});
