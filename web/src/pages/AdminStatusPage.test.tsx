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
};  // prettier-ignore

describe("AdminStatusPage", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("shows health, processing, the backup with its restore test, and the deployment", async () => {
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(new Response(JSON.stringify(STATUS), { status: 200 }))));
    render(<AdminStatusPage />);
    expect(await screen.findByText("Healthy")).toBeInTheDocument();
    expect(screen.getByText("database: ok")).toBeInTheDocument();
    expect(screen.getByText(/9 done/)).toBeInTheDocument();
    expect(screen.getByText("1 failed")).toBeInTheDocument();
    expect(screen.getByText("Last backup ok")).toBeInTheDocument();
    expect(screen.getByText(/restore test passed/)).toBeInTheDocument();
    expect(screen.getByText(/LLM: claude_cli · Speech: sarvam · Search embeddings: none/)).toBeInTheDocument();
    expect(screen.getByText(/2 recording\(s\) allowed/)).toBeInTheDocument();
  });
});
