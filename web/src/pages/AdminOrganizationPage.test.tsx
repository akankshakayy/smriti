import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { OrganizationSettings } from "../api/types";
import { AdminOrganizationPage, parseList } from "./AdminOrganizationPage";

const ACME: OrganizationSettings = {
  id: "o1", slug: "acme", name: "Acme", is_operator: false,
  brand_name: { value: "Smriti", source: "none" }, has_logo: false,
  sign_in_domain: { value: "acme.test", source: "organization" },
  admin_emails: { value: null, source: "none" },
  retention_days: { value: null, source: "none" }, retention_enforced: false,
  cloud_allowed_recordings: { value: [], source: "none" },
  operator_only: ["sign_in_domain", "cloud_allowed_recordings"],
};  // prettier-ignore

function serve(org: OrganizationSettings) {
  const calls: { method: string; body: unknown }[] = [];
  vi.stubGlobal("fetch", vi.fn((_input: RequestInfo | URL, init?: RequestInit) => {
    calls.push({ method: init?.method ?? "GET", body: init?.body ? JSON.parse(String(init.body)) : null });
    return Promise.resolve(new Response(JSON.stringify(org), { status: 200, headers: { "Content-Type": "application/json" } }));
  }));
  return calls;
}  // prettier-ignore

describe("AdminOrganizationPage", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("parses lists and empties to null", () => {
    expect(parseList("a@x.test, b@x.test\nc@x.test")).toEqual(["a@x.test", "b@x.test", "c@x.test"]);
    expect(parseList("  \n ")).toBeNull();
  });

  it("lets a tenant admin change their own settings, never the domain or cloud list", async () => {
    const calls = serve(ACME);
    render(<AdminOrganizationPage />);
    expect(await screen.findByDisplayValue("Acme")).toBeInTheDocument();
    expect(screen.getByText(/acme.test · set by the operator/)).toBeInTheDocument();
    expect(screen.getByText(/Recorded only: Smriti does not delete meetings by age yet/)).toBeInTheDocument();
    await userEvent.type(screen.getByPlaceholderText("Smriti"), "Acme Memory");
    await userEvent.type(screen.getByLabelText(/Admins at first sign-in/), "boss@acme.test");
    await userEvent.click(screen.getByRole("button", { name: /Save settings/ }));
    await waitFor(() => expect(calls.some((c) => c.method === "PATCH")).toBe(true));
    const body = calls.find((c) => c.method === "PATCH")!.body as Record<string, unknown>;
    expect(body).toMatchObject({ name: "Acme", brand_name: "Acme Memory", admin_emails: ["boss@acme.test"], retention_days: null, summary_language: null });
    expect(body).not.toHaveProperty("sign_in_domain");
    expect(body).not.toHaveProperty("cloud_allowed_recordings");
    expect(await screen.findByText("Saved.")).toBeInTheDocument();
  });

  it("shows the operator the install defaults and the operator-only fields", async () => {
    serve({ ...ACME, name: "Eko", is_operator: true, sign_in_domain: { value: "eko.co.in", source: "install" } });
    render(<AdminOrganizationPage />);
    expect(await screen.findByPlaceholderText("eko.co.in")).toBeInTheDocument();
    expect(screen.getByText("install default")).toBeInTheDocument();
    expect(screen.getByPlaceholderText("One meeting id per line")).toBeInTheDocument();
  });

  it("sets the language of summaries and action points (English by default)", async () => {
    const calls = serve({ ...ACME, summary_language: { value: "English", source: "install" } });
    render(<AdminOrganizationPage />);
    const select = await screen.findByLabelText("Summary language");
    expect(select).toHaveValue("");
    expect(screen.getByRole("option", { name: "English (default)" })).toBeInTheDocument();
    await userEvent.selectOptions(select, "Hindi");
    await userEvent.click(screen.getByRole("button", { name: /Save settings/ }));
    await waitFor(() => expect(calls.some((c) => c.method === "PATCH")).toBe(true));
    expect(calls.find((c) => c.method === "PATCH")!.body).toMatchObject({ summary_language: "Hindi" });
  });
});
