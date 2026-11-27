import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { VoiceConsent, VoiceStatus } from "../api/types";
import { VoicePage } from "./VoicePage";

const CONSENT: VoiceConsent = {
  version: "2026-11-draft", text: "[decide: compliance - draft consent text]\nI agree.",
  reading: { hi: "नमस्ते, यह एक छोटा सा अनुच्छेद है", en: "Hello, this is a short reading" },
  enabled: true, min_seconds: 15,
};  // prettier-ignore
const NONE: VoiceStatus = {
  enabled: true, enrolled: false, consent_version: null, consent_at: null, enrolled_at: null, updated_at: null,
  learned_meetings: 0, enrolled_seconds: null, last_enrollment: null,
};  // prettier-ignore
const ENROLLED: VoiceStatus = {
  ...NONE, enrolled: true, consent_version: "2026-11-draft", consent_at: "2026-11-27T10:00:00Z",
  enrolled_at: "2026-11-27T10:01:00Z", learned_meetings: 2,
  last_enrollment: { status: "done", error: null, created_at: "2026-11-27T10:00:00Z", finished_at: "2026-11-27T10:01:00Z" },
};  // prettier-ignore

function serve(status: VoiceStatus, consent: VoiceConsent = CONSENT) {
  const calls: { url: string; method: string }[] = [];
  vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    calls.push({ url, method: init?.method ?? "GET" });
    const body = url.endsWith("/consent") ? consent : init?.method === "DELETE" ? NONE : status;
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  }));
  return calls;
}  // prettier-ignore

describe("VoicePage", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("shows the draft consent and the reading, and records only after agreeing", async () => {
    serve(NONE);
    render(<VoicePage />);
    expect(await screen.findByText(/decide: compliance/)).toBeInTheDocument();
    expect(screen.getByText(/यह एक छोटा सा अनुच्छेद/)).toBeInTheDocument();
    expect(screen.getByText("Not enrolled.")).toBeInTheDocument();
    const start = screen.getByRole("button", { name: /Start recording/ });
    expect(start).toBeDisabled();
    await userEvent.click(screen.getByRole("checkbox"));
    expect(start).toBeEnabled();
  });

  it("shows the status only, and deletes at once", async () => {
    const calls = serve(ENROLLED);
    vi.spyOn(window, "confirm").mockReturnValue(true);
    render(<VoicePage />);
    expect(await screen.findByText(/Refined from 2 confirmed meetings/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Delete my voiceprint/ }));
    await waitFor(() => expect(calls.at(-1)).toMatchObject({ method: "DELETE" }));
    expect(await screen.findByText("Not enrolled.")).toBeInTheDocument();
  });

  it("says when enrollment is switched off", async () => {
    serve({ ...NONE, enabled: false }, { ...CONSENT, enabled: false });
    render(<VoicePage />);
    expect(await screen.findByText(/not switched on/)).toBeInTheDocument();
  });
});
