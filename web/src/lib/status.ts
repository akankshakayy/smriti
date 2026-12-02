import type {
  Conversation,
  ConversationStatus,
  MeetingType,
  PipelineState,
  StageName,
  StageStatus,
  TrackSource,
} from "../api/types";

export type PipelineStatus =
  | "awaiting_audio"
  | "transcribing"
  | "finding_speakers"
  | "summarizing"
  | "summarized"
  | "failed"
  | "cancelled";

/** Where a conversation is in the pipeline, from what the API reports. */
export function pipelineStatus(
  c: Pick<Conversation, "recording_completed_at" | "has_transcript" | "has_speakers" | "has_summary">,
): PipelineStatus {
  if (c.has_speakers) return c.has_summary ? "summarized" : "summarizing";
  if (c.has_transcript) return "finding_speakers";
  if (c.recording_completed_at) return "transcribing";
  return "awaiting_audio";
}

/** The pill to show: a failed pipeline wins over how far it got. */
export function displayStatus(status: PipelineStatus, state: PipelineState | undefined): PipelineStatus {
  if (state === "failed" || state === "cancelled") return state;
  return status;
}

/** Poll only while the worker has a stage waiting or running. A failed, finished
 *  or stalled pipeline does not move on its own, so the page stops asking. */
export function shouldPoll(jobs: ConversationStatus | undefined): boolean {
  return jobs?.state === "running";
}

export function stageOf(jobs: ConversationStatus | undefined, stage: StageName): StageStatus | undefined {
  return jobs?.stages.find((s) => s.stage === stage);
}

/** Stages whose newest job failed or was cancelled, or that are waiting to retry after an error. */
export function troubledStages(jobs: ConversationStatus | undefined): StageStatus[] {
  return (jobs?.stages ?? []).filter(
    (s) =>
      s.state === "failed" ||
      s.state === "cancelled" ||
      (s.state === "pending" && (s.error || s.waiting_for)),
  );
}

/** Speech recognizers by name, as people read them. */
export const PROVIDER_LABEL: Record<string, string> = {
  indic_worker: "Indic worker (on premises)",
  faster_whisper: "Whisper (on premises)",
  sarvam: "Sarvam (cloud, dev only)",
};

export const STAGE_LABEL: Record<StageName, string> = {
  transcribe: "Transcription",
  diarize: "Speaker labelling",
  screen: "Privacy screening",
  summarize: "Summary",
  evaluate_summary: "Summary check",
  extract_actions: "Action points",
  follow_up: "Follow-up",
  index: "Search index",
};

/** The worker is still on it (from what the conversation already has). */
export function inProgress(status: PipelineStatus): boolean {
  return status === "transcribing" || status === "finding_speakers" || status === "summarizing";
}

/** There is text to read (with or without speaker labels yet). */
export function hasText(status: PipelineStatus): boolean {
  return status === "finding_speakers" || status === "summarizing" || status === "summarized";
}

export const STATUS_LABEL: Record<PipelineStatus, string> = {
  awaiting_audio: "Awaiting audio",
  transcribing: "Transcribing",
  finding_speakers: "Finding speakers",
  summarizing: "Summarizing",
  summarized: "Summarized",
  failed: "Failed",
  cancelled: "Stopped",
};

export const STATUS_TONE: Record<PipelineStatus, string> = {
  awaiting_audio: "pill-sun",
  transcribing: "pill-sky",
  finding_speakers: "pill-violet",
  summarizing: "pill-coral",
  summarized: "pill-mint",
  failed: "pill-danger",
  cancelled: "pill-sun",
};

export const MEETING_LABEL: Record<MeetingType, string> = {
  online: "Online meeting",
  in_room: "In-room meeting",
};

export const SOURCE_LABEL: Record<TrackSource, string> = {
  mic: "Microphone",
  system: "System audio",
};

/** Which tracks a recording needs; mirrors backend recordings.models.required_sources. */
export function requiredSources(type: MeetingType): TrackSource[] {
  return type === "online" ? ["mic", "system"] : ["mic"];
}
