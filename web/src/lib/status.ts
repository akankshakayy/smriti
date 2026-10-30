import type { Conversation, MeetingType, TrackSource } from "../api/types";

export type PipelineStatus = "awaiting_audio" | "transcribing" | "finding_speakers" | "transcribed";

/** Where a conversation is in the pipeline, from what the API reports. */
export function pipelineStatus(
  c: Pick<Conversation, "recording_completed_at" | "has_transcript" | "has_speakers">,
): PipelineStatus {
  if (c.has_speakers) return "transcribed";
  if (c.has_transcript) return "finding_speakers";
  if (c.recording_completed_at) return "transcribing";
  return "awaiting_audio";
}

/** The worker is still on it: worth polling. */
export function inProgress(status: PipelineStatus): boolean {
  return status === "transcribing" || status === "finding_speakers";
}

/** There is text to read (with or without speaker labels yet). */
export function hasText(status: PipelineStatus): boolean {
  return status === "finding_speakers" || status === "transcribed";
}

export const STATUS_LABEL: Record<PipelineStatus, string> = {
  awaiting_audio: "Awaiting audio",
  transcribing: "Transcribing",
  finding_speakers: "Finding speakers",
  transcribed: "Transcribed",
};

export const STATUS_TONE: Record<PipelineStatus, string> = {
  awaiting_audio: "pill-sun",
  transcribing: "pill-sky",
  finding_speakers: "pill-violet",
  transcribed: "pill-mint",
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
