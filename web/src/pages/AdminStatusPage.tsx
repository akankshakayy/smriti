import { Activity, CheckCircle2, RefreshCw, XCircle } from "lucide-react";
import type { ReactNode } from "react";

import * as api from "../api/endpoints";
import { CLOUD_LABELS } from "../components/CloudBadge";
import { ErrorAlert, Loading } from "../components/ui";
import { useAsync } from "../lib/useAsync";

function gb(bytes: number | null | undefined): string {
  return bytes == null ? "–" : `${(bytes / 1024 ** 3).toFixed(1)} GB`;
}

function mb(bytes: number | null | undefined): string {
  return bytes == null ? "–" : `${(bytes / 1024 ** 2).toFixed(1)} MB`;
}

function when(iso: string | null | undefined): string {
  return iso ? new Date(iso).toLocaleString() : "never";
}

function State({ ok, children }: { ok: boolean | null | undefined; children: ReactNode }) {
  return (
    <span className={`pill ${ok ? "pill-mint" : "pill-coral"}`}>
      {ok ? <CheckCircle2 size={13} /> : <XCircle size={13} />} {children}
    </span>
  );
}

/** Admins: is the deployment healthy right now (plan 17.3)? Counts and times only. */
export function AdminStatusPage() {
  const { data: s, error, loading, reload } = useAsync(api.getSystemStatus, []);
  return (
    <>
      <header className="page-head">
        <div>
          <h1 className="page-title">
            <Activity size={24} /> Status
          </h1>
          <p className="page-sub">Health, processing, backups and disk of this deployment.</p>
        </div>
        <div className="spacer" />
        <button className="btn" onClick={() => reload()} disabled={loading}>
          <RefreshCw size={16} /> Refresh
        </button>
      </header>
      <ErrorAlert error={error} />
      {loading && !s ? (
        <Loading label="Checking" />
      ) : s ? (
        <div className="status-grid">
          <section className="clay card" aria-label="Health">
            <h2 className="card-title">Health</h2>
            <p>
              <State ok={s.healthy}>{s.healthy ? "Healthy" : "Needs attention"}</State>
            </p>
            {Object.entries(s.checks).map(([name, value]) => (
              <p key={name}>
                <State ok={value === "ok"}>
                  {name}: {value}
                </State>
              </p>
            ))}
            <p className="muted">Checked {when(s.checked_at)}</p>
          </section>

          <section className="clay card" aria-label="Processing">
            <h2 className="card-title">Processing</h2>
            <p>Waiting: {s.jobs.pending} · Running: {s.jobs.running}</p>
            <p>
              Last 24 h: {s.jobs.succeeded_24h} done ·{" "}
              <span className={s.jobs.failed_24h ? "danger-text" : undefined}>{s.jobs.failed_24h} failed</span>
            </p>
            <p className="muted">Last finished: {when(s.jobs.last_finished_at)}</p>
            {s.jobs.oldest_pending_seconds != null && (
              <p className="muted">Oldest waiting: {Math.round(s.jobs.oldest_pending_seconds / 60)} min</p>
            )}
          </section>

          <section className="clay card" aria-label="Backups">
            <h2 className="card-title">Backups</h2>
            {s.backup ? (
              <>
                <p>
                  <State ok={s.backup.ok}>{s.backup.ok ? "Last backup ok" : "Last backup failed"}</State>{" "}
                  <State ok={s.backup.restore_test_ok}>
                    restore test {s.backup.restore_test_ok ? "passed" : "not passed"}
                  </State>
                </p>
                <p className="muted">
                  {when(s.backup.started_at)} · database {mb(s.backup.dump_bytes)} · files {mb(s.backup.storage_bytes)}
                </p>
                {s.backup.error && <p className="danger-text">{s.backup.error}</p>}
              </>
            ) : (
              <p className="muted">No backup has run yet.</p>
            )}
          </section>

          <section className="clay card" aria-label="Deployment">
            <h2 className="card-title">Deployment</h2>
            <p>
              Environment: <strong>{s.environment}</strong>
              {s.release ? ` · release ${s.release}` : ""}
            </p>
            <p>
              LLM: {s.providers.llm} · Speech: {s.providers.asr} · Search embeddings: {s.providers.embeddings}
            </p>
            {s.cloud_providers.length > 0 && (
              <p className="muted">
                {s.cloud_providers.map((p) => CLOUD_LABELS[p] ?? p).join(" · ")} ·{" "}
                {s.cloud_allowed_recordings} recording(s) allowed
              </p>
            )}
            <p className="muted">
              Disk free: {gb(s.disk?.free_bytes)} of {gb(s.disk?.total_bytes)}
            </p>
          </section>
        </div>
      ) : null}
    </>
  );
}
