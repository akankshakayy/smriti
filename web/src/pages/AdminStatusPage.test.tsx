import { render, screen } from "@testing-library/react";

import { AdminStatusPage } from "./AdminStatusPage";

const STATUS = {
  checked_at: "2026-11-24T06:00:00Z",
  healthy: true,
  environment: "development",
  release: "r0003",
  providers: { llm: "claude_cli", asr: "sarvam", embeddings: "none" },
  cloud_providers: ["claude_cli", "sarvam"],
  cloud_allowed_recordings: 2,
  checks: { database: "ok", storage: "ok" },
  jobs: { pending: 1, running: 0, succeeded_24h: 9, failed_24h: 1, last_finished_at: "2026-11-24T05:50:00Z", oldest_pending_seconds: 120 },
  backup: {
    started_at: "2026-11-24T20:30:00Z", finished_at: "2026-11-24T20:31:00Z", ok: true, dump: "smriti.dump",
    dump_bytes: 2_097_152, storage_copy: "storage.tar.gz", storage_bytes: 10_485_760, error: null,
    restore_test_ok: true, restore_test_seconds: 4.2,
  },
  disk: { total_bytes: 1.8e12, free_bytes: 2.8e11 },
  asr: {
    chain: ["sarvam", "faster_whisper"], sarvam_today_hours: 0.5, sarvam_month_hours: 8.4,
    sarvam_budget_hours: 10, sarvam_budget_percent: 84, fallback_meetings: 1,
    recent: { days: 14, meetings: 5, providers: { indic_worker: 4, faster_whisper: 1 }, fallback_reasons: { worker_down: 1 } },
  },
};  // prettier-ignore

describe("AdminStatusPage", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("shows health, processing, the backup with its restore test, and the deployment", async () => {
    const FALLBACKS = [{ conversation_id: "abcdef12-0000-0000-0000-000000000000", provider: "faster_whisper", fallback_reason: "credits_exhausted", transcribed_at: "2026-11-24T09:00:00Z", allowed_for_cloud: true }];  // prettier-ignore
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL) =>
      Promise.resolve(new Response(JSON.stringify(String(input).endsWith("/admin/fallback-meetings") ? FALLBACKS : STATUS), { status: 200 })),
    ));  // prettier-ignore
    render(<AdminStatusPage />);
    expect(await screen.findByText("Healthy")).toBeInTheDocument();
    expect(screen.getByText("database: ok")).toBeInTheDocument();
    expect(screen.getByText(/9 done/)).toBeInTheDocument();
    expect(screen.getByText("1 failed")).toBeInTheDocument();
    expect(screen.getByText("Last backup ok")).toBeInTheDocument();
    expect(screen.getByText(/restore test passed/)).toBeInTheDocument();
    expect(screen.getByText(/LLM: claude_cli · Speech: sarvam · Search embeddings: none/)).toBeInTheDocument();
    expect(screen.getByText(/2 recording\(s\) allowed/)).toBeInTheDocument();
    expect(screen.getByText("Order: sarvam → faster_whisper")).toBeInTheDocument();
    expect(
      screen.getByText("Last 14 days: 5 meetings · indic_worker 4 · faster_whisper 1 (fallback: worker_down 1)"),
    ).toBeInTheDocument();
    expect(screen.getByText(/this month: 8.40 h of 10 h/)).toBeInTheDocument();
    expect(screen.getByText("84% of the monthly budget")).toBeInTheDocument();
    expect(await screen.findByText(/Sarvam had no credits left/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Re-transcribe all with Sarvam/ })).toBeInTheDocument();
  });

  it("shows sign-in: Google, the password switch and every emergency admin sign-in", async () => {
    const signIn = {
      google: true, google_domain: "eko.co.in", password: false, emergency_admin_configured: true,
      admin_grant_requires_approval: false, session_max_hours: 8,
      emergency_logins: [{ at: "2026-11-30T09:00:00Z", username: "it.admin", ip: "10.0.0.5" }],
    };  // prettier-ignore
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL) =>
      Promise.resolve(new Response(JSON.stringify(String(input).endsWith("/admin/fallback-meetings") ? [] : { ...STATUS, sign_in: signIn }), { status: 200 })),
    ));  // prettier-ignore
    render(<AdminStatusPage />);
    expect(await screen.findByText(/Google sign-in on \(…@eko.co.in only\)/)).toBeInTheDocument();
    expect(screen.getByText("off (emergency admin only)")).toBeInTheDocument();
    expect(screen.getByText("Emergency admin sign-ins in the last 30 days: 1")).toBeInTheDocument();
    expect(screen.getByText(/@it.admin · 10.0.0.5/)).toBeInTheDocument();
  });
});
