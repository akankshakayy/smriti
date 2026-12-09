import { Gauge, RefreshCw, Upload, X } from "lucide-react";
import { useRef, useState, type ChangeEvent, type ReactNode } from "react";

import * as metrics from "../api/metrics";
import type { EvalRun, PerformanceDashboard, SpeakerSuggestionQuality } from "../api/metrics";
import { Chart, Stat } from "../components/charts";
import { FALLBACK_REASONS } from "../components/FallbackBanner";
import { MeetingMetricsView } from "../components/MeetingMetrics";
import { ErrorAlert, Loading } from "../components/ui";
import { CAPTURE_LABEL, DASH, duration, hours, num, pct, rtf, STEP_LABEL, inr, CLAUDE_ESTIMATE_LABEL, onprem } from "../lib/metricsFormat";
import { useAsync } from "../lib/useAsync";
import { usePageTitle } from "../lib/title";

function isoDay(d: Date): string {
  const local = new Date(d.getTime() - d.getTimezoneOffset() * 60000);
  return local.toISOString().slice(0, 10);
}

function daysAgo(n: number): string {
  return isoDay(new Date(Date.now() - n * 86400000));
}

// The headline metric per eval suite, and whether lower is better.
const SUITE_METRICS: Record<string, { key: string; label: string; lowerIsBetter?: boolean }[]> = {
  asr: [
    { key: "wer", label: "WER", lowerIsBetter: true },
    { key: "cer", label: "CER", lowerIsBetter: true },
    { key: "missed_speech_ratio", label: "Missed speech", lowerIsBetter: true },
  ],
  qa: [
    { key: "recall@5", label: "Recall@5" },
    { key: "mrr", label: "MRR" },
  ],
  summaries: [],
  actions: [
    { key: "precision", label: "Precision" },
    { key: "recall", label: "Recall" },
    { key: "assignee_accuracy", label: "Assignee accuracy" },
  ],
  answers: [
    { key: "answer_rate", label: "Answer rate" },
    { key: "citation_precision", label: "Citation precision" },
    { key: "unknown_accuracy", label: "Says unknown when it should" },
  ],
};
const DASHBOARD_SUITES = ["asr", "qa", "summaries", "actions", "answers"];

/** Admins: how well Smriti performs across meetings (plans 16.2, 16.3, 16.7).
 *  Numbers only: no meeting titles or text. */
export function AdminPerformancePage() {
  usePageTitle("Admin", "Performance");
  const [from, setFrom] = useState(() => daysAgo(29));
  const [to, setTo] = useState(() => isoDay(new Date()));
  const dash = useAsync(() => metrics.getPerformance(from, to), [from, to]);
  const evals = useAsync(metrics.listEvalRuns, []);
  const d = dash.data;

  function preset(days: number) {
    setFrom(daysAgo(days - 1));
    setTo(isoDay(new Date()));
  }

  return (
    <div className="perf">
      <header className="page-head">
        <div>
          <h1 className="page-title">
            <Gauge size={24} /> Performance
          </h1>
          <p className="page-sub">
            Speed, cost, AI calls, quality and pipeline health across meetings. Numbers only: no meeting content.
          </p>
        </div>
      </header>

      <div className="perf-filter" role="group" aria-label="Date range">
        <label>
          From
          <input className="input" type="date" value={from} max={to} onChange={(e) => e.target.value && setFrom(e.target.value)} />
        </label>
        <label>
          To
          <input className="input" type="date" value={to} min={from} onChange={(e) => e.target.value && setTo(e.target.value)} />
        </label>
        {[7, 30, 90].map((n) => (
          <button key={n} type="button" className="btn btn-sm" onClick={() => preset(n)}>
            Last {n} days
          </button>
        ))}
        <button type="button" className="btn btn-sm" onClick={() => void Promise.all([dash.reload(), evals.reload()])} disabled={dash.loading}>
          <RefreshCw size={14} /> Refresh
        </button>
      </div>

      <ErrorAlert error={dash.error} />
      {dash.loading && !d ? <Loading label="Adding up" /> : d ? <Dashboard d={d} /> : null}

      <EvalSection runs={evals.data?.runs ?? []} suites={evals.data?.suites ?? {}} error={evals.error} onImported={() => void evals.reload()} />
    </div>
  );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="perf-section" aria-label={title}>
      <h2>{title}</h2>
      {children}
    </section>
  );
}

function Table({ head, rows }: { head: string[]; rows: ReactNode[][] }) {
  return (
    <div className="clay card table-scroll">
      <table className="data-table">
        <thead>
          <tr>
            {head.map((h) => (
              <th key={h} scope="col">
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.length ? (
            rows.map((r, i) => (
              <tr key={i}>
                {r.map((c, j) => (
                  <td key={j}>{c}</td>
                ))}
              </tr>
            ))
          ) : (
            <tr>
              <td colSpan={head.length} className="muted">
                Nothing in this range.
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  );
}

function Dashboard({ d }: { d: PerformanceDashboard }) {
  const [meeting, setMeeting] = useState<string | null>(null);
  const t = d.totals;
  const days = d.series.map((p) => p.day);
  const llmFailures = d.llm.total.errors;
  const failedJobs = d.pipeline.stages.reduce((n, s) => n + s.failed, 0);
  const q = d.quality;

  return (
    <>
      <Section title="Overview">
        <div className="kpi-row">
          <Stat label="Meetings" value={num(t.meetings)} note={`${d.from} to ${d.to}`} />
          <Stat label="Audio" value={hours(t.audio_hours)} />
          <Stat label="Avg real-time factor" value={rtf(t.avg_real_time_factor)} note="transcribe time ÷ audio" />
          <Stat label="Avg upload → summary" value={duration(t.avg_to_summary_ms)} />
          <Stat label="AI calls" value={num(d.llm.total.calls)} note={`${num(llmFailures)} failed`} />
          <Stat label="Cost (charged)" value={inr(d.cost.total_inr)} note={`${inr(d.cost.per_audio_hour_inr)} per audio hour`} />
        </div>
        <div className="perf-charts">
          <div className="clay card">
            <Chart title="Meetings per day" labels={days} series={[{ name: "Meetings", values: d.series.map((p) => p.meetings) }]} kind="bar" format={(v) => num(v)} />
          </div>
          <div className="clay card">
            <Chart title="Audio hours per day" labels={days} series={[{ name: "Audio hours", values: d.series.map((p) => p.audio_hours) }]} kind="bar" format={(v) => hours(v)} />
          </div>
          <div className="clay card">
            <Chart title="AI tokens per day" labels={days} series={[{ name: "Tokens", values: d.series.map((p) => p.llm_tokens) }]} kind="bar" format={(v) => num(v)} />
          </div>
          <div className="clay card">
            <Chart title="Failed jobs per day" labels={days} series={[{ name: "Failed jobs", values: d.series.map((p) => p.failed_jobs) }]} kind="bar" format={(v) => num(v)} empty="No failed jobs in this range" />
          </div>
        </div>
      </Section>

      <Section title="Speech recognition">
        <div className="kpi-row">
          <Stat label="Words" value={num(t.words)} note={`${num(t.avg_words_per_meeting)} per meeting`} />
          <Stat label="Avg speakers" value={num(t.avg_speakers, 1)} />
          <Stat label="Avg queue wait" value={duration(t.avg_queue_wait_ms)} />
          <Stat label="Avg time to transcript" value={duration(t.avg_to_transcript_ms)} note="from upload" />
          <Stat label="Fallbacks" value={num(t.fallbacks)} note={Object.entries(t.fallback_reasons).map(([k, v]) => `${FALLBACK_REASONS[k] ?? k}: ${v}`).join(" · ") || undefined} />
          <Stat label="Word confidence" value={`${num(t.word_confidence_meetings)} of ${num(t.meetings)}`} />
        </div>
        <Table
          head={["Provider", "Model", "Meetings", "Audio", "Avg real-time factor", "Avg processing", "Avg queue wait", "Fallbacks", "Words"]}
          rows={d.asr.map((a) => [a.provider, a.model || DASH, num(a.meetings), hours(a.audio_hours), rtf(a.avg_real_time_factor), duration(a.avg_processing_ms), duration(a.avg_queue_wait_ms), num(a.fallbacks), num(a.words)])}
        />
        <Table
          head={["Provider", "Peak memory", "CPU threads", "Speakers", "Screening", "Summary", "Action points"]}
          rows={d.asr.map((a) => [
            a.provider,
            a.max_peak_memory_mb ? `${(a.max_peak_memory_mb / 1024).toFixed(1)} GB` : DASH,
            a.threads ? num(a.threads) : DASH,
            duration(a.avg_speakers_ms ?? null),
            duration(a.avg_screening_ms ?? null),
            duration(a.avg_summary_ms ?? null),
            duration(a.avg_action_points_ms ?? null),
          ])}
        />
        <p className="muted">
          Audio source: {Object.entries(t.captures).map(([k, v]) => `${CAPTURE_LABEL[k] ?? k} ${v}`).join(" · ") || DASH} · Screening: {num(t.pii_spans)} personal numbers, {num(t.instruction_flags)} lines that look like AI instructions
        </p>
      </Section>

      {d.speaker_suggestions && <SpeakerSection s={d.speaker_suggestions} />}

      <Section title="AI calls">
        <Table
          head={["Provider", "Model", "Calls", "Errors", "Tokens in / out", "Avg latency", "p95 latency", "API-equivalent (est.)"]}
          rows={d.llm.by_model.map((r) => [r.provider, r.model, num(r.calls), num(r.errors), `${num(r.prompt_tokens)} / ${num(r.completion_tokens)}`, duration(r.avg_latency_ms), duration(r.p95_latency_ms), inr(r.cost_inr_estimate)])}
        />
        <Table
          head={["Step", "Calls", "Errors", "Tokens in / out", "Avg latency", "p95 latency", "API-equivalent (est.)"]}
          rows={d.llm.by_step.map((r) => [STEP_LABEL[r.step] ?? r.step, num(r.calls), num(r.errors), `${num(r.prompt_tokens)} / ${num(r.completion_tokens)}`, duration(r.avg_latency_ms), duration(r.p95_latency_ms), inr(r.cost_inr_estimate)])}
        />
        <Table
          head={["Prompt version", "Calls", "Errors", "Tokens in / out", "Avg latency", "p95 latency", "API-equivalent (est.)"]}
          rows={d.llm.by_prompt.map((r) => [<code key="p">{r.prompt}</code>, num(r.calls), num(r.errors), `${num(r.prompt_tokens)} / ${num(r.completion_tokens)}`, duration(r.avg_latency_ms), duration(r.p95_latency_ms), inr(r.cost_inr_estimate)])}
        />
      </Section>

      <Section title="Quality">
        <div className="kpi-row">
          <Stat label="Evaluator: supported" value={num(q.verdicts.supported ?? 0)} note={`${num(q.verdicts.partial ?? 0)} partial · ${num(q.verdicts.unsupported ?? 0)} unsupported`} />
          <Stat label="Avg pass rate" value={pct(q.avg_pass_rate)} />
          <Stat label="Dropped by the verifier" value={num(q.verifier_drops)} />
          <Stat label="Action points" value={num(q.action_points)} note={`assignees ${num(q.assignees_confirmed)} of ${num(q.assignees)} confirmed`} />
          <Stat label="Proposals confirmed" value={num(q.proposals.confirmed ?? 0)} note={`${num(q.proposals.rejected ?? 0)} rejected · ${num(q.proposals.pending ?? 0)} pending`} />
          <Stat
            label="Human corrections"
            value={num(Object.values(q.edits).reduce((n, e) => n + e.count, 0))}
            note={Object.entries(q.edits).map(([k, e]) => `${k.replace("_", " ")} ${e.count} (${e.total_distance} chars)`).join(" · ") || undefined}
          />
        </div>
      </Section>

      <Section title="Pipeline health">
        <div className="kpi-row">
          <Stat label="Waiting now" value={num(Object.values(d.pipeline.queue_now).reduce((a, b) => a + b, 0))} note={Object.entries(d.pipeline.queue_now).map(([k, v]) => `${k} ${v}`).join(" · ") || undefined} />
          <Stat label="Running now" value={num(d.pipeline.running_now)} />
          <Stat label="Failed jobs" value={num(failedJobs)} />
          <Stat label="Slowest stage" value={d.pipeline.slowest[0]?.stage ?? DASH} note={duration(d.pipeline.slowest[0]?.avg_run_ms)} />
        </div>
        <Table
          head={["Stage", "Jobs", "Failed", "Failure rate", "Retries", "Avg run", "p95 run", "Avg queue wait", "Error types"]}
          rows={d.pipeline.stages.map((s) => [
            s.stage,
            num(s.jobs),
            <span key="f" className={s.failed ? "danger-text" : undefined}>{num(s.failed)}</span>,
            pct(s.failure_rate),
            num(s.retries),
            duration(s.avg_run_ms),
            duration(s.p95_run_ms),
            duration(s.avg_queue_wait_ms),
            Object.entries(s.error_types).map(([k, v]) => `${k} ${v}`).join(", ") || DASH,
          ])}
        />
      </Section>

      <Section title="Cost">
        <div className="kpi-row">
          <Stat label="Total charged" value={inr(d.cost.total_inr)} note="Sarvam + on premises" />
          <Stat label="Per meeting" value={inr(d.cost.per_meeting_inr)} />
          <Stat label="Per audio hour" value={inr(d.cost.per_audio_hour_inr)} />
          <Stat
            label="Sarvam"
            value={inr(d.cost.sarvam_inr)}
            note={`${hours(d.cost.sarvam_seconds / 3600)} billed${d.cost.rates.sarvam_inr_per_audio_hour != null ? ` at ₹${d.cost.rates.sarvam_inr_per_audio_hour}/h` : ""}`}
          />
          <Stat
            label="On premises"
            value={d.cost.onprem_inr == null ? duration(d.cost.onprem_compute_seconds * 1000) : inr(d.cost.onprem_inr)}
            note={onprem(d.cost.onprem_inr, d.cost.onprem_compute_seconds)}
          />
          <Stat label="Claude (cloud, dev only)" value={inr(d.cost.claude_inr_estimate)} note={CLAUDE_ESTIMATE_LABEL} />
        </div>
        {d.cost.rates_missing.filter((r) => r !== "ONPREM_INR_PER_COMPUTE_HOUR").length > 0 && (
          <p className="perf-note">
            Rate not set: {d.cost.rates_missing.filter((r) => r !== "ONPREM_INR_PER_COMPUTE_HOUR").join(", ")}.
          </p>
        )}
        <div className="perf-charts">
          <div className="clay card">
            <Chart title="Charged cost per day (₹)" labels={days} series={[{ name: "Cost", values: d.series.map((p) => p.cost_inr) }]} kind="bar" format={inr} empty="No cost in this range" />
          </div>
          <div className="clay card">
            <h3 className="chart-title">Sarvam credit meter</h3>
            {d.cost.sarvam_meter ? (
              <>
                <p>
                  Today {hours(d.cost.sarvam_meter.today_hours)} · this month {hours(d.cost.sarvam_meter.month_hours)}
                  {d.cost.sarvam_meter.budget_hours ? ` of ${d.cost.sarvam_meter.budget_hours} h` : ""}
                </p>
                {d.cost.sarvam_meter.budget_percent != null && (
                  <p className={d.cost.sarvam_meter.budget_percent >= 80 ? "danger-text" : "muted"}>
                    {d.cost.sarvam_meter.budget_percent}% of the monthly budget
                  </p>
                )}
              </>
            ) : (
              <p className="muted">The install's Sarvam account is shown to its operator.</p>
            )}
            <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <th scope="col">Month</th>
                  <th scope="col">Meetings</th>
                  <th scope="col">Audio</th>
                  <th scope="col">Charged</th>
                  <th scope="col" title={CLAUDE_ESTIMATE_LABEL}>Claude est.</th>
                </tr>
              </thead>
              <tbody>
                {d.cost.months.map((m) => (
                  <tr key={m.month}>
                    <td>{m.month}</td>
                    <td>{num(m.meetings)}</td>
                    <td>{hours(m.audio_hours)}</td>
                    <td>{inr(m.cost_inr)}</td>
                    <td>{inr(m.claude_inr_estimate)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            </div>
          </div>
        </div>
      </Section>

      <Section title="Meetings">
        <Table
          head={["Meeting", "Date", "Type", "Audio", "Provider", "Real-time factor", "Words", "AI calls", "Charged", ""]}
          rows={d.meetings.map((m) => [
            <code key="id">{m.conversation_id.slice(0, 8)}</code>,
            new Date(m.created_at).toLocaleDateString(),
            m.meeting_type === "online" ? "Online" : "In the room",
            duration(m.audio_ms),
            `${m.provider ?? DASH}${m.fallback ? " (fallback)" : ""}`,
            rtf(m.real_time_factor),
            num(m.words),
            num(m.llm_calls),
            inr(m.cost_inr),
            <button key="b" type="button" className="btn btn-sm" onClick={() => setMeeting(m.conversation_id)}>
              Metrics
            </button>,
          ])}
        />
        {meeting && <MeetingPanel id={meeting} onClose={() => setMeeting(null)} />}
      </Section>
    </>
  );
}

function MeetingPanel({ id, onClose }: { id: string; onClose: () => void }) {
  const m = useAsync(() => metrics.getAdminMeetingMetrics(id), [id]);
  return (
    <section className="perf-section" aria-label="Meeting metrics">
      <div className="row">
        <h3 className="card-title">
          Meeting <code>{id.slice(0, 8)}</code>
        </h3>
        <div className="spacer" />
        <button type="button" className="btn btn-icon btn-sm" onClick={onClose} aria-label="Close meeting metrics">
          <X size={16} />
        </button>
      </div>
      <ErrorAlert error={m.error} />
      {m.data ? <MeetingMetricsView m={m.data} /> : <Loading />}
    </section>
  );
}

function EvalSection({
  runs,
  suites,
  error,
  onImported,
}: {
  runs: EvalRun[];
  suites: Record<string, string>;
  error: Error | undefined;
  onImported: () => void;
}) {
  const file = useRef<HTMLInputElement>(null);
  const [message, setMessage] = useState<string>();
  const [importError, setImportError] = useState<string>();
  const coverage = [...runs].reverse().find((r) => r.coverage_note)?.coverage_note;

  async function onFile(e: ChangeEvent<HTMLInputElement>) {
    const files = Array.from(e.target.files ?? []);
    setMessage(undefined);
    setImportError(undefined);
    let ok = 0;
    for (const f of files) {
      try {
        await metrics.importEvalRun(JSON.parse(await f.text()), f.name);
        ok += 1;
      } catch (err) {
        setImportError(`${f.name}: ${(err as Error).message}`);
      }
    }
    if (ok) {
      setMessage(`Imported ${ok} result file${ok === 1 ? "" : "s"} (numbers only).`);
      onImported();
    }
    e.target.value = "";
  }

  return (
    <Section title="Evaluation results over time">
      <div className="row" style={{ gap: 12, flexWrap: "wrap" }}>
        <p className="muted" style={{ margin: 0 }}>
          From <code>make eval</code>. Only numbers are kept: no questions, references or transcripts.
        </p>
        <div className="spacer" />
        <input ref={file} type="file" accept="application/json,.json" multiple hidden onChange={onFile} aria-label="Eval result files" />
        <button type="button" className="btn btn-sm" onClick={() => file.current?.click()}>
          <Upload size={14} /> Import eval results
        </button>
      </div>
      {coverage && <p className="perf-note">{coverage}</p>}
      {message && <p className="muted">{message}</p>}
      <ErrorAlert error={error ?? importError} />
      <div className="perf-charts">
        {DASHBOARD_SUITES.map((suite) => (
          <SuiteCard key={suite} suite={suite} label={suites[suite] ?? suite} runs={runs.filter((r) => r.suite === suite)} />
        ))}
      </div>
    </Section>
  );
}

function SuiteCard({ suite, label, runs }: { suite: string; label: string; runs: EvalRun[] }) {
  const verified = runs.filter((r) => (r.verified_samples ?? 0) > 0);
  const defs = SUITE_METRICS[suite] ?? [];
  const [metric, setMetric] = useState(0);
  if (!verified.length || !defs.length) {
    return (
      <div className="clay card">
        <h3 className="chart-title">{label}</h3>
        <p className="muted">
          No verified golden data yet
          {runs.length ? ` (${runs.length} run${runs.length === 1 ? "" : "s"} on draft samples only, not scored)` : ""}.
        </p>
      </div>
    );
  }
  const def = defs[Math.min(metric, defs.length - 1)];
  const providers = [...new Set(verified.map((r) => r.provider ?? "default"))].slice(0, 3);
  const labels = [...new Set(verified.map((r) => r.run_at.slice(0, 16).replace("T", " ")))];
  const series = providers.map((p) => ({
    name: p,
    values: labels.map((l) => {
      const run = verified.find((r) => (r.provider ?? "default") === p && r.run_at.slice(0, 16).replace("T", " ") === l);
      return run?.totals[def.key] ?? null;
    }),
  }));
  const latest = providers.map((p) => [...verified].reverse().find((r) => (r.provider ?? "default") === p)!);
  const isRatio = !["mrr"].includes(def.key);
  return (
    <div className="clay card">
      <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
        <h3 className="chart-title" style={{ margin: 0 }}>
          {label}
        </h3>
        <div className="spacer" />
        <select className="input" value={metric} onChange={(e) => setMetric(Number(e.target.value))} aria-label={`${label} metric`}>
          {defs.map((m, i) => (
            <option key={m.key} value={i}>
              {m.label}
              {m.lowerIsBetter ? " (lower is better)" : ""}
            </option>
          ))}
        </select>
      </div>
      <Chart title={`${def.label} per run`} labels={labels} series={series} format={(v) => (isRatio ? pct(v) : v.toFixed(3))} />
      <div className="table-scroll">
      <table className="data-table">
        <thead>
          <tr>
            <th scope="col">Provider (latest)</th>
            {defs.map((m) => (
              <th key={m.key} scope="col">
                {m.label}
              </th>
            ))}
            <th scope="col">Verified</th>
          </tr>
        </thead>
        <tbody>
          {latest.map((r) => (
            <tr key={r.id}>
              <td>
                {r.provider ?? "default"}
                {r.model ? ` · ${r.model}` : ""}
                {r.prompts ? (
                  <>
                    <br />
                    <code>{r.prompts}</code>
                  </>
                ) : null}
              </td>
              {defs.map((m) => (
                <td key={m.key}>{r.totals[m.key] == null ? DASH : m.key === "mrr" ? r.totals[m.key].toFixed(3) : pct(r.totals[m.key])}</td>
              ))}
              <td>{num(r.verified_samples)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      </div>
    </div>
  );
}

/** Speaker suggestions (plan 10.15): how often the suggested person was the one people
 *  confirmed. Numbers only; no names. */
function SpeakerSection({ s }: { s: SpeakerSuggestionQuality }) {
  const days = s.days.map((p) => p.day);
  const pct = (v: number | null) => (v == null ? DASH : `${Math.round(v * 100)}%`);
  return (
    <Section title="Speaker suggestions">
      <div className="kpi-row">
        <Stat label="Suggestions" value={num(s.suggested)} note={`${num(s.judged)} confirmed or rejected`} />
        <Stat label="Accuracy" value={pct(s.accuracy)} note="right person ÷ judged" />
        <Stat label="Enrolled users" value={num(s.enrolled_users ?? 0)} note="with a voiceprint now" />
        <Stat label="False suggestions" value={pct(s.false_suggestion_rate)} note="wrong person ÷ judged" />
        <Stat label="Missed" value={num(s.missed)} note="enrolled attendee named, no suggestion" />
        <Stat label="Mean match score" value={`${pct(s.mean_score_correct)} / ${pct(s.mean_score_wrong)}`} note="right / wrong" />
      </div>
      <div className="perf-charts">
        <div className="clay card">
          <Chart title="Suggestion accuracy per day" labels={days}
                 series={[{ name: "Accuracy", values: s.days.map((p) => p.accuracy == null ? null : p.accuracy * 100) },
                          { name: "False suggestions", values: s.days.map((p) => p.false_suggestion_rate == null ? null : p.false_suggestion_rate * 100) }]}
                 format={(v) => `${Math.round(v)}%`} empty="No suggestion was judged in this range" />
        </div>
        <div className="clay card">
          <Chart title="Suggestions per day" labels={days} kind="bar"
                 series={[{ name: "Right", values: s.days.map((p) => p.correct) }, { name: "Wrong", values: s.days.map((p) => p.wrong) },
                          { name: "Missed", values: s.days.map((p) => p.missed) }]}
                 format={(v) => num(v)} empty="No suggestions in this range" />
        </div>
      </div>
      <p className="muted">{s.note}.</p>
    </Section>
  );
}  // prettier-ignore
