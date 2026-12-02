// Performance metrics (plans 16.2, 16.3, 16.7): numbers only, never meeting content.
import { request } from "./client";

export interface AiStep {
  step: string;
  calls: number;
  errors: number;
  prompt_tokens: number;
  completion_tokens: number;
  latency_ms: number;
  avg_latency_ms: number | null;
  cost_usd: number | null;
  // Claude CLI only: API-equivalent estimate in rupees (subscription, not charged).
  cost_inr_estimate: number | null;
  retries: number | null;
  failed_jobs: number | null;
  providers: string[];
  models: string[];
}

// Rupees. total_inr is what is charged (Sarvam + on premises); Claude CLI's cost is an
// API-equivalent estimate (subscription, not charged) and never part of the total.
export interface Cost {
  sarvam_seconds: number;
  sarvam_inr: number | null;
  claude_usd: number | null;
  claude_inr_estimate: number | null;
  onprem_compute_seconds: number;
  onprem_inr: number | null;
  total_inr: number;
  rates_missing: string[];
}

export interface GoldenScore {
  provider: string | null;
  run_at: string;
  wer: number | null;
  cer: number | null;
  missed_speech_ratio: number | null;
}

export interface MeetingMetrics {
  conversation_id: string;
  meeting_type: string;
  created_at: string;
  audio: {
    duration_ms: number | null;
    size_bytes: number;
    captures: string[];
    tracks: { source: string; capture: string | null; content_type: string; size_bytes: number; duration_ms: number | null }[];
  };
  transcription: {
    provider: string | null;
    model: string | null;
    fallback_reason: string | null;
    attempts: { provider?: string; outcome?: string; reason?: string }[];
    versions: number;
    current_version: string | null;
    queue_wait_ms: number | null;
    processing_ms: number | null;
    recognition_ms: number | null;
    real_time_factor: number | null;
    rtf_measured: boolean;
    words: number;
    segments: number;
    languages: Record<string, number>;
    speakers: number | null;
    word_confidence: boolean;
    golden: { sample: string; by_provider: GoldenScore[] } | null;
    peak_memory_mb?: number | null;
    threads?: number | null;
  };
  /** How long each part took (10.17). */
  speed?: {
    audio_ms: number | null;
    transcribe_ms: number | null;
    recognition_ms: number | null;
    real_time_factor: number | null;
    peak_memory_mb: number | null;
    threads: number | null;
    speakers_ms: number | null;
    screening_ms: number | null;
    summary_ms: number | null;
    action_points_ms: number | null;
  };
  screening: { pii_spans: number; pii_by_kind: Record<string, number>; instruction_flags: number };
  stages: { stage: string; status: string; attempts: number; queue_wait_ms: number | null; run_ms: number | null }[];
  ai_steps: AiStep[];
  cost: Cost;
  quality: {
    summary_items: number;
    verdicts: Record<string, number>;
    pass_rate: number | null;
    action_points: number;
    assignees: number;
    assignees_confirmed: number;
    extraction_dropped: Record<string, number>;
    follow_up_dropped: Record<string, number>;
    verifier_drops: number;
    proposals: Record<string, number>;
    edits: Record<string, { count: number; total_distance: number }>;
  };
  timeline: {
    upload_finished_at: string | null;
    raw_transcript_at: string | null;
    transcript_ready_at: string | null;
    summary_ready_at: string | null;
    action_points_ready_at: string | null;
    to_transcript_ms: number | null;
    to_summary_ms: number | null;
    to_action_points_ms: number | null;
  };
}

export interface LlmGroup {
  calls: number;
  errors: number;
  prompt_tokens: number;
  completion_tokens: number;
  avg_latency_ms: number | null;
  p95_latency_ms: number | null;
  cost_usd: number | null;
  cost_inr_estimate: number | null;
}

export interface DayPoint {
  day: string;
  meetings: number;
  audio_hours: number;
  llm_calls: number;
  llm_tokens: number;
  llm_errors: number;
  failed_jobs: number;
  cost_inr: number;
  sarvam_inr: number | null;
  claude_inr_estimate: number | null;
  onprem_inr: number | null;
  sarvam_seconds: number;
  onprem_compute_seconds: number;
}

export interface PerformanceDashboard {
  from: string;
  to: string;
  timezone: string;
  totals: {
    meetings: number;
    audio_hours: number;
    audio_size_bytes: number;
    captures: Record<string, number>;
    words: number;
    segments: number;
    avg_words_per_meeting: number | null;
    avg_speakers: number | null;
    avg_real_time_factor: number | null;
    avg_queue_wait_ms: number | null;
    avg_processing_ms: number | null;
    avg_to_transcript_ms: number | null;
    avg_to_summary_ms: number | null;
    avg_to_action_points_ms: number | null;
    fallbacks: number;
    fallback_reasons: Record<string, number>;
    word_confidence_meetings: number;
    pii_spans: number;
    instruction_flags: number;
  };
  quality: {
    verdicts: Record<string, number>;
    avg_pass_rate: number | null;
    action_points: number;
    assignees: number;
    assignees_confirmed: number;
    verifier_drops: number;
    proposals: Record<string, number>;
    edits: Record<string, { count: number; total_distance: number }>;
  };
  /** Speaker suggestions judged by people's confirmations (plan 10.15); optional on
   *  older servers. */
  speaker_suggestions?: SpeakerSuggestionQuality;
  asr: {
    provider: string;
    model: string;
    meetings: number;
    audio_hours: number;
    avg_real_time_factor: number | null;
    avg_peak_memory_mb?: number | null;
    max_peak_memory_mb?: number | null;
    threads?: number | null;
    avg_speakers_ms?: number | null;
    avg_screening_ms?: number | null;
    avg_summary_ms?: number | null;
    avg_action_points_ms?: number | null;
    avg_processing_ms: number | null;
    avg_queue_wait_ms: number | null;
    fallbacks: number;
    words: number;
  }[];
  llm: {
    by_model: ({ provider: string; model: string } & LlmGroup)[];
    by_prompt: ({ prompt: string } & LlmGroup)[];
    by_step: ({ step: string } & LlmGroup)[];
    total: LlmGroup;
  };
  pipeline: {
    stages: {
      stage: string;
      jobs: number;
      succeeded: number;
      failed: number;
      failure_rate: number | null;
      retries: number;
      avg_run_ms: number | null;
      p95_run_ms: number | null;
      avg_queue_wait_ms: number | null;
      error_types: Record<string, number>;
    }[];
    queue_now: Record<string, number>;
    running_now: number;
    slowest: { stage: string; avg_run_ms: number | null }[];
  };
  cost: Cost & {
    per_meeting_inr: number | null;
    per_audio_hour_inr: number | null;
    months: {
      month: string;
      cost_inr: number;
      claude_inr_estimate: number;
      meetings: number;
      audio_hours: number;
      sarvam_seconds: number;
    }[];
    rates: { sarvam_inr_per_audio_hour: number | null; onprem_inr_per_compute_hour: number | null; usd_to_inr: number | null };
    /** null: install-wide, shown to the operator's admins only. */
    sarvam_meter: { today_hours: number; month_hours: number; budget_hours: number | null; budget_percent: number | null } | null;
  };
  series: DayPoint[];
  meetings: {
    conversation_id: string;
    created_at: string;
    meeting_type: string;
    audio_ms: number | null;
    provider: string | null;
    real_time_factor: number | null;
    words: number;
    llm_calls: number;
    cost_inr: number;
    fallback: boolean;
  }[];
}

export interface EvalRun {
  id: string;
  suite: string;
  run_at: string;
  commit: string | null;
  dirty: boolean;
  provider: string | null;
  model: string | null;
  prompts: string | null;
  coverage_note: string | null;
  verified_samples: number | null;
  sample_count: number;
  totals: Record<string, number>;
}

export interface EvalRuns {
  suites: Record<string, string>;
  runs: EvalRun[];
}

export const getMeetingMetrics = (id: string) => request<MeetingMetrics>(`/conversations/${id}/metrics`);

export const getAdminMeetingMetrics = (id: string) =>
  request<MeetingMetrics>(`/admin/performance/meetings/${id}`);

export const getPerformance = (from: string, to: string) =>
  request<PerformanceDashboard>(`/admin/performance?${new URLSearchParams({ from, to })}`);

export const listEvalRuns = () => request<EvalRuns>("/admin/eval-runs");

export const importEvalRun = (result: unknown, filename: string) =>
  request<EvalRun>(`/admin/eval-runs?${new URLSearchParams({ filename })}`, { method: "POST", json: result });

export interface SpeakerSuggestionDay {
  day: string;
  suggested: number;
  correct: number;
  wrong: number;
  missed: number;
  accuracy: number | null;
  false_suggestion_rate: number | null;
}

export interface SpeakerSuggestionQuality {
  note: string;
  /** Active users of the organization with a voiceprint now. */
  enrolled_users?: number;
  suggested: number;
  judged: number;
  correct: number;
  wrong: number;
  missed: number;
  accuracy: number | null;
  false_suggestion_rate: number | null;
  mean_score_correct: number | null;
  mean_score_wrong: number | null;
  days: SpeakerSuggestionDay[];
}
