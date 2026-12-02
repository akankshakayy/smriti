import type { ReactNode } from "react";

import type { MeetingMetrics } from "../api/metrics";
import { FALLBACK_REASONS } from "./FallbackBanner";
import { Stat } from "./charts";
import {
  bytes,
  CAPTURE_LABEL,
  DASH,
  duration,
  num,
  pct,
  rtf,
  STEP_LABEL,
  inr,
  CLAUDE_ESTIMATE_LABEL,
  onprem,
} from "../lib/metricsFormat";

function Card({ title, children, wide }: { title: string; children: ReactNode; wide?: boolean }) {
  return (
    <section className={`clay card metrics-card${wide ? " metrics-wide" : ""}`} aria-label={title}>
      <h2 className="card-title">{title}</h2>
      {children}
    </section>
  );
}

function Rows({ rows }: { rows: [string, ReactNode][] }) {
  return (
    <dl className="metrics-rows">
      {rows.map(([k, v]) => (
        <div key={k}>
          <dt>{k}</dt>
          <dd>{v}</dd>
        </div>
      ))}
    </dl>
  );
}

function counts(map: Record<string, number>): string {
  const entries = Object.entries(map);
  return entries.length ? entries.map(([k, v]) => `${k} ${v}`).join(" · ") : DASH;
}

/** Every number about one meeting (plan 16.7): for its owner (the Metrics tab) and
 *  admins (the dashboard). Numbers, providers and models only: no meeting text. */
export function MeetingMetricsView({ m }: { m: MeetingMetrics }) {
  const t = m.transcription;
  const q = m.quality;
  const golden = t.golden?.by_provider ?? [];
  return (
    <div className="metrics-grid">
      <div className="kpi-row metrics-wide">
        <Stat label="Audio" value={duration(m.audio.duration_ms)} />
        <Stat label="Time to transcript" value={duration(m.timeline.to_transcript_ms)} note="from upload" />
        <Stat label="Real-time factor" value={rtf(t.real_time_factor)} note={t.rtf_measured ? "measured" : "from job time"} />
        <Stat label="Words" value={num(t.words)} />
        <Stat label="Cost (charged)" value={inr(m.cost.total_inr)} note="Sarvam + on premises" />
      </div>

      {m.speed && (
        <Card title="Speed">
          <Rows
            rows={[
              ["Audio length", duration(m.speed.audio_ms)],
              ["Time to transcribe", duration(m.speed.transcribe_ms)],
              ["Speech recognition", duration(m.speed.recognition_ms)],
              ["Real-time factor", rtf(m.speed.real_time_factor)],
              ["Peak memory", m.speed.peak_memory_mb != null ? `${(m.speed.peak_memory_mb / 1024).toFixed(1)} GB` : DASH],
              ["CPU threads", m.speed.threads != null ? String(m.speed.threads) : DASH],
              ["Speakers and voice matching", duration(m.speed.speakers_ms)],
              ["Privacy screening", duration(m.speed.screening_ms)],
              ["Summary", duration(m.speed.summary_ms)],
              ["Action points", duration(m.speed.action_points_ms)],
            ]}
          />
        </Card>
      )}

      <Card title="Audio">
        <Rows
          rows={[
            ["Duration", duration(m.audio.duration_ms)],
            ["File size", bytes(m.audio.size_bytes)],
            ["Source", m.audio.captures.map((c) => CAPTURE_LABEL[c] ?? c).join(", ") || DASH],
            ...m.audio.tracks.map(
              (tr) =>
                [
                  `Track: ${tr.source === "mic" ? "microphone" : "system audio"}`,
                  `${duration(tr.duration_ms)} · ${bytes(tr.size_bytes)} · ${CAPTURE_LABEL[tr.capture ?? "unknown"] ?? tr.capture}`,
                ] as [string, ReactNode],
            ),
          ]}
        />
      </Card>

      <Card title="Transcription">
        <Rows
          rows={[
            ["Provider", t.provider ? `${t.provider}${t.model ? ` · ${t.model}` : ""}` : DASH],
            [
              "Fallback",
              t.fallback_reason ? (
                <span className="danger-text">{FALLBACK_REASONS[t.fallback_reason] ?? t.fallback_reason}</span>
              ) : (
                "none"
              ),
            ],
            [
              "Providers tried",
              t.attempts.length
                ? t.attempts.map((a) => `${a.provider} (${a.outcome}${a.reason ? `: ${a.reason}` : ""})`).join(" → ")
                : DASH,
            ],
            ["Queue wait", duration(t.queue_wait_ms)],
            ["Time to transcribe", duration(t.recognition_ms ?? t.processing_ms)],
            ["Real-time factor", rtf(t.real_time_factor)],
            ["Words · lines", `${num(t.words)} · ${num(t.segments)}`],
            ["Languages", counts(t.languages)],
            ["Speakers found", t.speakers == null ? "not diarized yet" : num(t.speakers)],
            ["Word confidence", t.word_confidence ? "available" : "not available"],
            ["Versions", `${t.versions} raw · showing ${t.current_version ?? DASH}`],
          ]}
        />
        <h3 className="metrics-sub">Golden set</h3>
        {golden.length ? (
          <div className="table-scroll">
          <table className="data-table">
            <thead>
              <tr>
                <th scope="col">Provider</th>
                <th scope="col">WER</th>
                <th scope="col">CER</th>
                <th scope="col">Missed speech</th>
              </tr>
            </thead>
            <tbody>
              {golden.map((g) => (
                <tr key={`${g.provider}-${g.run_at}`}>
                  <td>{g.provider ?? DASH}</td>
                  <td>{pct(g.wer)}</td>
                  <td>{pct(g.cer)}</td>
                  <td>{pct(g.missed_speech_ratio)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          </div>
        ) : (
          <p className="muted">Not in the verified golden set.</p>
        )}
      </Card>

      <Card title="Screening">
        <Rows
          rows={[
            ["Personal numbers found", `${num(m.screening.pii_spans)}${m.screening.pii_spans ? ` (${counts(m.screening.pii_by_kind)})` : ""}`],
            ["Lines that look like AI instructions", num(m.screening.instruction_flags)],
          ]}
        />
      </Card>

      <Card title="Timeline">
        <Rows
          rows={[
            ["Upload finished", when(m.timeline.upload_finished_at)],
            ["Transcript ready", `${when(m.timeline.transcript_ready_at)} (${duration(m.timeline.to_transcript_ms)})`],
            ["Summary ready", `${when(m.timeline.summary_ready_at)} (${duration(m.timeline.to_summary_ms)})`],
            ["Action points ready", `${when(m.timeline.action_points_ready_at)} (${duration(m.timeline.to_action_points_ms)})`],
          ]}
        />
      </Card>

      <Card title="AI steps" wide>
        {m.ai_steps.length ? (
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <th scope="col">Step</th>
                  <th scope="col">Calls</th>
                  <th scope="col">Tokens in / out</th>
                  <th scope="col">Avg latency</th>
                  <th scope="col">Retries</th>
                  <th scope="col">Failures</th>
                  <th scope="col" title={CLAUDE_ESTIMATE_LABEL}>API-equivalent (est.)</th>
                  <th scope="col">Provider · model</th>
                </tr>
              </thead>
              <tbody>
                {m.ai_steps.map((s) => (
                  <tr key={s.step}>
                    <td>{STEP_LABEL[s.step] ?? s.step}</td>
                    <td>{num(s.calls)}</td>
                    <td>
                      {num(s.prompt_tokens)} / {num(s.completion_tokens)}
                    </td>
                    <td>{duration(s.avg_latency_ms)}</td>
                    <td>{s.retries == null ? DASH : num(s.retries)}</td>
                    <td className={s.errors || s.failed_jobs ? "danger-text" : undefined}>
                      {num(s.errors)} call{s.errors === 1 ? "" : "s"}
                      {s.failed_jobs ? ` · ${s.failed_jobs} job${s.failed_jobs === 1 ? "" : "s"}` : ""}
                    </td>
                    <td>{inr(s.cost_inr_estimate)}</td>
                    <td>
                      {s.providers.join(", ")} · {s.models.join(", ")}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="muted">No AI calls for this meeting yet.</p>
        )}
      </Card>

      <Card title="Cost">
        <Rows
          rows={[
            ["Sarvam", `${inr(m.cost.sarvam_inr)} (${num(m.cost.sarvam_seconds)} s billed)`],
            ["On premises", onprem(m.cost.onprem_inr, m.cost.onprem_compute_seconds)],
            ["Total charged", <strong key="t">{inr(m.cost.total_inr)}</strong>],
            [
              "Claude (cloud, dev only)",
              m.cost.claude_usd == null ? DASH : `${inr(m.cost.claude_inr_estimate)}: ${CLAUDE_ESTIMATE_LABEL}`,
            ],
          ]}
        />
        {m.cost.rates_missing.filter((r) => r !== "ONPREM_INR_PER_COMPUTE_HOUR").length > 0 && (
          <p className="muted">
            Rate not set: {m.cost.rates_missing.filter((r) => r !== "ONPREM_INR_PER_COMPUTE_HOUR").join(", ")}.
          </p>
        )}
      </Card>

      <Card title="Quality">
        <Rows
          rows={[
            [
              "Evaluator verdicts",
              `${q.verdicts.supported ?? 0} supported · ${q.verdicts.partial ?? 0} partial · ${q.verdicts.unsupported ?? 0} unsupported${q.verdicts.unchecked ? ` · ${q.verdicts.unchecked} unchecked` : ""}`,
            ],
            ["Pass rate", pct(q.pass_rate)],
            ["Dropped by the verifier", num(q.verifier_drops)],
            ["Action points", `${num(q.action_points)} · assignees ${num(q.assignees_confirmed)} of ${num(q.assignees)} confirmed`],
            ["Status proposals", `${q.proposals.confirmed ?? 0} confirmed · ${q.proposals.rejected ?? 0} rejected · ${q.proposals.pending ?? 0} pending`],
            [
              "Human corrections",
              Object.keys(q.edits).length
                ? Object.entries(q.edits)
                    .map(([k, e]) => `${k.replace("_", " ")}: ${e.count} (${e.total_distance} characters changed)`)
                    .join(" · ")
                : "none",
            ],
          ]}
        />
      </Card>

      <Card title="Pipeline stages" wide>
        <div className="table-scroll">
          <table className="data-table">
            <thead>
              <tr>
                <th scope="col">Stage</th>
                <th scope="col">Status</th>
                <th scope="col">Attempts</th>
                <th scope="col">Queue wait</th>
                <th scope="col">Run time</th>
              </tr>
            </thead>
            <tbody>
              {m.stages.map((s) => (
                <tr key={s.stage}>
                  <td>{s.stage}</td>
                  <td className={s.status === "failed" ? "danger-text" : undefined}>{s.status}</td>
                  <td>{s.attempts}</td>
                  <td>{duration(s.queue_wait_ms)}</td>
                  <td>{duration(s.run_ms)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  );
}

function when(iso: string | null): string {
  return iso ? new Date(iso).toLocaleString() : DASH;
}
