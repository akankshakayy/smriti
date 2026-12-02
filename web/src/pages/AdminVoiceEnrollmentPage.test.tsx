import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { VoiceEnrollmentOverview, VoiceEnrollmentPerson } from "../api/types";
import { AdminVoiceEnrollmentPage } from "./AdminVoiceEnrollmentPage";

const BASE: VoiceEnrollmentPerson = {
  user_id: "u0", username: "x", display_name: null, status: "not_enrolled", enrolled: false, enrolled_at: null,
  devices: 0, quality: null, last_updated: null, last_reminded_at: null, can_remind: true,
};  // prettier-ignore
const OVERVIEW: VoiceEnrollmentOverview = {
  enabled: true, users: 4, enrolled: 1, by_status: { enrolled: 1, not_enrolled: 1, needs_re_recording: 1, deleted_by_person: 1 },
  people: [
    { ...BASE, user_id: "u1", username: "asha", display_name: "Asha Rao", status: "enrolled", enrolled: true,
      enrolled_at: "2026-11-27T10:01:00Z", devices: 2, quality: "accepted", last_updated: "2026-11-28T10:01:00Z", can_remind: false },
    { ...BASE, user_id: "u2", username: "bilal", display_name: "Bilal Khan" },
    { ...BASE, user_id: "u3", username: "chen", status: "needs_re_recording", quality: "too_noisy", last_updated: "2026-11-28T09:00:00Z" },
    { ...BASE, user_id: "u4", username: "dev", status: "deleted_by_person", can_remind: false, last_updated: "2026-11-29T09:00:00Z" },
  ],
};  // prettier-ignore

function serve() {
  const calls: { url: string; method: string }[] = [];
  vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    calls.push({ url, method: init?.method ?? "GET" });
    const body = url.endsWith("/remind") ? { user_id: "u2", reminded_at: "2026-12-02T10:00:00Z" } : OVERVIEW;
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  }));
  return calls;
}  // prettier-ignore

describe("AdminVoiceEnrollmentPage", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("lists enrolled people with devices and quality, and the rest apart", async () => {
    serve();
    render(<AdminVoiceEnrollmentPage />);
    expect(await screen.findByText(/1 of 4 people enrolled/)).toBeInTheDocument();
    const enrolled = within(screen.getByLabelText("Enrolled"));
    const row = enrolled.getByText("Asha Rao").closest("tr")!;
    expect(row).toHaveTextContent("Enrolled");
    expect(row).toHaveTextContent("Accepted");
    expect(within(row).getByText("2")).toBeInTheDocument();
    const others = within(screen.getByLabelText("Not enrolled"));
    expect(others.getByText("chen").closest("tr")).toHaveTextContent(/Needs re-recording.*Too noisy/);
    expect(others.getByText("dev").closest("tr")).toHaveTextContent(/Deleted by the person.*Their choice/);
    expect(within(others.getByText("dev").closest("tr")!).queryByRole("button")).toBeNull();
    // Status only: nothing to play or download.
    expect(document.querySelector("audio")).toBeNull();
  });

  it("sends a reminder to someone who has not enrolled", async () => {
    const calls = serve();
    render(<AdminVoiceEnrollmentPage />);
    const row = (await screen.findByText("Bilal Khan")).closest("tr")!;
    await userEvent.click(within(row).getByRole("button", { name: /Remind/ }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/admin/voice-enrollment/u2/remind"))).toBe(true));
    expect(await screen.findByText("Reminder sent to Bilal Khan (in Smriti).")).toBeInTheDocument();
  });
});
