import type { Conversation, MeetingType, TrackSource } from "../api/types";

export type PipelineStatus = "awaiting_audio" | "transcribing" | "transcribed";

/** Where a conversation is in the pipeline, from what the API reports. */
export function pipelineStatus(c: Pick<Conversation, "recording_completed_at" | "has_transcript">): PipelineStatus {
  if (c.has_transcript) return "transcribed";
  if (c.recording_completed_at) return "transcribing";
  return "awaiting_audio";
}

export const STATUS_LABEL: Record<PipelineStatus, string> = {
  awaiting_audio: "Awaiting audio",
  transcribing: "Transcribing",
  transcribed: "Transcribed",
};

export const STATUS_TONE: Record<PipelineStatus, string> = {
  awaiting_audio: "pill-sun",
  transcribing: "pill-sky",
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
