import type { EvalRuns, MeetingMetrics, PerformanceDashboard } from "../api/metrics";

export const MEETING: MeetingMetrics = {
  conversation_id: "abcdef12-0000-0000-0000-000000000000",
  meeting_type: "online",
  created_at: "2026-11-20T10:00:00Z",
  audio: {
    duration_ms: 120_000,
    size_bytes: 2_000_000,
    captures: ["recorder", "web"],
    tracks: [
      { source: "mic", capture: "web", content_type: "audio/webm", size_bytes: 1_000_000, duration_ms: 60_000 },
      { source: "system", capture: "recorder", content_type: "audio/webm", size_bytes: 1_000_000, duration_ms: 60_000 },
    ],
  },
  transcription: {
    provider: "faster_whisper", model: "large-v3-turbo", fallback_reason: "credits_exhausted",
    attempts: [{ provider: "sarvam", outcome: "unavailable", reason: "credits_exhausted" }, { provider: "faster_whisper", outcome: "used" }],
    versions: 1, current_version: "diarized", queue_wait_ms: 10_000, processing_ms: 40_000, recognition_ms: 30_000,
    real_time_factor: 0.25, rtf_measured: true, words: 1234, segments: 56, languages: { hi: 40, en: 16 },
    speakers: 3, word_confidence: true,
    golden: { sample: "call-01", by_provider: [{ provider: "faster_whisper", run_at: "2026-11-24T10:00:00Z", wer: 0.31, cer: 0.2, missed_speech_ratio: 0.05 }] },
  },
  screening: { pii_spans: 2, pii_by_kind: { phone: 2 }, instruction_flags: 1 },
  stages: [{ stage: "transcribe", status: "succeeded", attempts: 1, queue_wait_ms: 10_000, run_ms: 40_000 }],
  ai_steps: [
    { step: "summary", calls: 2, errors: 0, prompt_tokens: 4000, completion_tokens: 600, latency_ms: 8000, avg_latency_ms: 4000, cost_usd: null, cost_inr_estimate: null, retries: 0, failed_jobs: 0, providers: ["ollama"], models: ["qwen2.5:7b"] },
    { step: "action_extraction", calls: 2, errors: 1, prompt_tokens: 200, completion_tokens: 40, latency_ms: 4000, avg_latency_ms: 2000, cost_usd: null, cost_inr_estimate: null, retries: 1, failed_jobs: 0, providers: ["ollama"], models: ["qwen2.5:7b"] },
  ],
  cost: { sarvam_seconds: 0, sarvam_inr: null, claude_usd: 0.05, claude_inr_estimate: 4.4, onprem_compute_seconds: 42, onprem_inr: null, total_inr: 0, rates_missing: ["ONPREM_INR_PER_COMPUTE_HOUR"] },
  quality: {
    summary_items: 5, verdicts: { supported: 3, partial: 1, unsupported: 1, unchecked: 0 }, pass_rate: 0.6,
    action_points: 2, assignees: 3, assignees_confirmed: 2, extraction_dropped: {}, follow_up_dropped: {},
    verifier_drops: 1, proposals: { pending: 0, confirmed: 1, rejected: 1 },
    edits: { transcript: { count: 2, total_distance: 14 } },
  },
  timeline: {
    upload_finished_at: "2026-11-20T10:01:00Z", raw_transcript_at: "2026-11-20T10:03:00Z",
    transcript_ready_at: "2026-11-20T10:04:00Z", summary_ready_at: "2026-11-20T10:06:00Z",
    action_points_ready_at: "2026-11-20T10:08:00Z", to_transcript_ms: 180_000, to_summary_ms: 300_000, to_action_points_ms: 420_000,
  },
};  // prettier-ignore

const GROUP = { calls: 4, errors: 1, prompt_tokens: 4200, completion_tokens: 640, avg_latency_ms: 3000, p95_latency_ms: 4000, cost_usd: 0.03, cost_inr_estimate: 2.64 };

export const DASHBOARD: PerformanceDashboard = {
  from: "2026-11-19", to: "2026-11-21", timezone: "Asia/Kolkata",
  totals: {
    meetings: 1, audio_hours: 0.033, audio_size_bytes: 2_000_000, captures: { web: 1, recorder: 1 }, words: 1234, segments: 56,
    avg_words_per_meeting: 1234, avg_speakers: 3, avg_real_time_factor: 0.25, avg_queue_wait_ms: 10_000, avg_processing_ms: 40_000,
    avg_to_transcript_ms: 180_000, avg_to_summary_ms: 300_000, avg_to_action_points_ms: 420_000, fallbacks: 1,
    fallback_reasons: { credits_exhausted: 1 }, word_confidence_meetings: 1, pii_spans: 2, instruction_flags: 1,
  },
  quality: { verdicts: { supported: 3, partial: 1, unsupported: 1 }, avg_pass_rate: 0.6, action_points: 2, assignees: 3, assignees_confirmed: 2, verifier_drops: 1, proposals: { confirmed: 1, rejected: 1 }, edits: {} },
  asr: [{ provider: "faster_whisper", model: "large-v3-turbo", meetings: 1, audio_hours: 0.033, avg_real_time_factor: 0.25, avg_processing_ms: 40_000, avg_queue_wait_ms: 10_000, fallbacks: 1, words: 1234 }],
  llm: {
    by_model: [{ provider: "claude_cli", model: "claude-sonnet-5-5", ...GROUP }],
    by_prompt: [{ prompt: "summary.extract@2", ...GROUP }],
    by_step: [{ step: "summary", ...GROUP }],
    total: GROUP,
  },
  pipeline: {
    stages: [{ stage: "follow_up", jobs: 2, succeeded: 1, failed: 1, failure_rate: 0.5, retries: 2, avg_run_ms: 5000, p95_run_ms: 5000, avg_queue_wait_ms: 1000, error_types: { LLMError: 2 } }],
    queue_now: { summarize: 2 }, running_now: 1, slowest: [{ stage: "follow_up", avg_run_ms: 5000 }],
  },
  cost: {
    sarvam_seconds: 3600, sarvam_inr: 30, claude_usd: 0.03, claude_inr_estimate: 2.64, onprem_compute_seconds: 60, onprem_inr: null, total_inr: 30,
    rates_missing: ["ONPREM_INR_PER_COMPUTE_HOUR"], per_meeting_inr: 30, per_audio_hour_inr: 909.09,
    months: [{ month: "2026-11", cost_inr: 30, claude_inr_estimate: 2.64, meetings: 1, audio_hours: 0.033, sarvam_seconds: 3600 }],
    rates: { sarvam_inr_per_audio_hour: 30, onprem_inr_per_compute_hour: null, usd_to_inr: 88 },
    sarvam_meter: { today_hours: 0.5, month_hours: 8.4, budget_hours: 10, budget_percent: 84 },
  },
  series: ["2026-11-19", "2026-11-20", "2026-11-21"].map((day, i) => ({
    day, meetings: i === 1 ? 1 : 0, audio_hours: i === 1 ? 0.033 : 0, llm_calls: i === 1 ? 4 : 0, llm_tokens: i === 1 ? 4840 : 0,
    llm_errors: 0, failed_jobs: 0, cost_inr: i === 1 ? 30 : 0, sarvam_inr: null, claude_inr_estimate: null, onprem_inr: null,
    sarvam_seconds: 0, onprem_compute_seconds: 0,
  })),
  meetings: [{ conversation_id: MEETING.conversation_id, created_at: "2026-11-20T10:00:00Z", meeting_type: "online", audio_ms: 120_000, provider: "faster_whisper", real_time_factor: 0.25, words: 1234, llm_calls: 4, cost_inr: 30, fallback: true }],
};  // prettier-ignore

export const EVALS: EvalRuns = {
  suites: { asr: "Transcription (ASR)", qa: "Search", summaries: "Summaries", actions: "Action points", answers: "Q&A" },
  runs: [
    { id: "1", suite: "asr", run_at: "2026-11-22T10:00:00+00:00", commit: "abc", dirty: false, provider: "faster_whisper", model: "faster-whisper:large-v3-turbo", prompts: null, coverage_note: "Golden set covers phone calls only (20 Sahayak calls).", verified_samples: 4, sample_count: 20, totals: { wer: 0.42, cer: 0.3, missed_speech_ratio: 0.1 } },
    { id: "2", suite: "asr", run_at: "2026-11-24T10:00:00+00:00", commit: "def", dirty: false, provider: "sarvam", model: "sarvam:saaras:v4", prompts: null, coverage_note: "Golden set covers phone calls only (20 Sahayak calls).", verified_samples: 4, sample_count: 20, totals: { wer: 0.31, cer: 0.2, missed_speech_ratio: 0.05 } },
    { id: "3", suite: "answers", run_at: "2026-11-22T11:00:00+00:00", commit: "abc", dirty: false, provider: null, model: "qwen", prompts: "qa.answer@1", coverage_note: null, verified_samples: 0, sample_count: 5, totals: { answer_rate: 0.4 } },
  ],
};  // prettier-ignore
