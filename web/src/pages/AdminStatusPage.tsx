import { Activity, CheckCircle2, RefreshCw, XCircle } from "lucide-react";
import { useState, type ReactNode } from "react";

import * as api from "../api/endpoints";
import { CLOUD_LABELS } from "../components/CloudBadge";
import { FALLBACK_REASONS } from "../components/FallbackBanner";
import { ErrorAlert, Loading } from "../components/ui";
import { useAsync } from "../lib/useAsync";
import { usePageTitle } from "../lib/title";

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
    <span className={`pill ${ok ? "pill-mint" : "pill-danger"}`}>
      {ok ? <CheckCircle2 size={13} /> : <XCircle size={13} />} {children}
    </span>
  );
}

/** Admins: is the deployment healthy right now (plan 17.3)? Counts and times only. */
export function AdminStatusPage() {
  usePageTitle("Admin", "Status");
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

          {s.asr && <SpeechCard asr={s.asr} />}
          {s.sign_in && <SignInCard signIn={s.sign_in} />}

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

/** Sign-in (plan 3.10): Google and password sign-in on or off, and every use of the
 *  emergency admin's password in the last 30 days. */
function SignInCard({ signIn }: { signIn: NonNullable<api.SystemStatus["sign_in"]> }) {
  const uses = signIn.emergency_logins;
  return (
    <section className="clay card" aria-label="Sign-in">
      <h2 className="card-title">Sign-in</h2>
      <p>
        <State ok={signIn.google}>
          Google sign-in {signIn.google ? `on (…@${signIn.google_domain} only)` : "not set up"}
        </State>
      </p>
      <p>
        Password sign-in: <strong>{signIn.password ? "on for everyone" : "off (emergency admin only)"}</strong>
      </p>
      <p className="muted">
        Sign-ins last {signIn.session_max_hours} h · emergency admin{" "}
        {signIn.emergency_admin_configured ? "set" : "not set"} · new admins{" "}
        {signIn.admin_grant_requires_approval ? "need a second admin's approval" : "take effect at once"}
      </p>
      {uses.length === 0 ? (
        <p className="muted">The emergency admin's password was not used in the last 30 days.</p>
      ) : (
        <>
          <p className="danger-text">Emergency admin sign-ins in the last 30 days: {uses.length}</p>
          <ul>
            {uses.map((u) => (
              <li key={u.at}>
                {when(u.at)} · @{u.username}
                {u.ip ? ` · ${u.ip}` : ""}
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

/** Speech recognition: the provider chain, the Sarvam credit meter, and meetings
 *  transcribed by a fallback, which admins can re-transcribe with Sarvam (4.11). */
function SpeechCard({ asr }: { asr: NonNullable<api.SystemStatus["asr"]> }) {
  const fallbacks = useAsync(api.listFallbackMeetings, []);
  const [results, setResults] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const pct = asr.sarvam_budget_percent;

  async function run(ids: string[] | null) {
    setBusy(true);
    setError(undefined);
    try {
      const out = await api.retranscribeMany(ids);
      setResults((prev) => ({
        ...prev,
        ...Object.fromEntries(out.map((r) => [r.conversation_id, r.queued ? "queued" : (r.reason ?? "skipped")])),
      }));
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="clay card" aria-label="Speech recognition">
      <h2 className="card-title">Speech recognition</h2>
      <p>Order: {asr.chain.join(" → ")}</p>
      {asr.recent && (
        <p>
          Last {asr.recent.days} days: {asr.recent.meetings} meeting{asr.recent.meetings === 1 ? "" : "s"}
          {Object.entries(asr.recent.providers).map(([p, n]) => ` · ${p} ${n}`).join("")}
          {Object.keys(asr.recent.fallback_reasons).length > 0 &&
            ` (fallback: ${Object.entries(asr.recent.fallback_reasons).map(([r, n]) => `${r} ${n}`).join(", ")})`}
        </p>
      )}
      <p>
        Sarvam today: {asr.sarvam_today_hours.toFixed(2)} h · this month: {asr.sarvam_month_hours.toFixed(2)} h
        {asr.sarvam_budget_hours ? ` of ${asr.sarvam_budget_hours} h` : ""}
      </p>
      {pct != null && (
        <p>
          <State ok={pct < 80}>{pct}% of the monthly budget</State>
        </p>
      )}
      <p className={asr.fallback_meetings ? "danger-text" : "muted"}>
        {asr.fallback_meetings} meeting(s) transcribed by a fallback
      </p>
      <ErrorAlert error={error ?? fallbacks.error} />
      {(fallbacks.data ?? []).length > 0 && (
        <>
          <ul className="fallback-list">
            {(fallbacks.data ?? []).map((m) => (
              <li key={m.conversation_id}>
                <code>{m.conversation_id.slice(0, 8)}</code> · {FALLBACK_REASONS[m.fallback_reason] ?? m.fallback_reason}
                {results[m.conversation_id] ? (
                  <span className="muted"> · {results[m.conversation_id]}</span>
                ) : (
                  <button type="button" className="btn btn-sm" disabled={busy} onClick={() => run([m.conversation_id])}>
                    Re-transcribe with Sarvam
                  </button>
                )}
              </li>
            ))}
          </ul>
          <button type="button" className="btn btn-sm btn-primary" disabled={busy} onClick={() => run(null)}>
            <RefreshCw size={14} /> Re-transcribe all with Sarvam
          </button>
        </>
      )}
    </section>
  );
}
