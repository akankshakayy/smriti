// Mirrors the backend's response models (backend/src/smriti_backend/**/router.py).

export type Role = "admin" | "member";
export type MeetingType = "online" | "in_room";
export type TrackSource = "mic" | "system";
export type AccessLevel = "viewer" | "editor" | "owner";

export interface TokenResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;
  expires_in: number;
}

export interface User {
  id: string;
  username: string;
  display_name: string;
  role: Role;
  is_active: boolean;
  auth_provider: string;
}

export interface DirectoryUser {
  id: string;
  username: string;
  display_name: string;
}

export interface Conversation {
  id: string;
  title: string;
  owner_id: string;
  meeting_type: MeetingType;
  created_at: string;
  recording_completed_at: string | null;
  has_transcript: boolean;
  /** Diarized: segments carry anonymous speaker labels ("Speaker 1"). */
  has_speakers: boolean;
  /** The current transcript version has a summary. */
  has_summary: boolean;
  /** From its jobs; "running" means the worker is still on it. */
  pipeline_state: PipelineState;
  /** The signed-in user's access; only on GET /conversations/{id}. */
  my_access?: AccessLevel | null;
}

export interface Segment {
  id: string;
  conversation_id: string;
  transcript_id: string;
  /** The raw ASR segment this one was split from; null on raw segments. */
  source_segment_id: string | null;
  source: TrackSource | null;
  speaker_label: string | null;
  language: string | null;
  start_ms: number;
  end_ms: number;
  text: string;
}

export interface Track {
  id: string;
  conversation_id: string;
  source: TrackSource;
  content_type: string;
  size_bytes: number;
  sha256: string;
  original_filename: string | null;
  uploaded_by: string | null;
  created_at: string;
}

export interface Share {
  user_id: string;
  username: string;
  display_name: string;
  level: AccessLevel;
  created_at: string;
}

export interface CompleteResult {
  conversation_id: string;
  recording_completed_at: string;
  job_id: string;
}

export type SummaryItemKind = "point" | "decision" | "commitment" | "action_item";

export interface SummaryItem {
  id: string;
  kind: SummaryItemKind;
  text: string;
  /** null: the transcript doesn't say. Shown as "unknown", never guessed. */
  owner: string | null;
  due: string | null;
  /** Ids of the transcript segments this item rests on; never empty. */
  citations: string[];
}

export interface Summary {
  id: string;
  conversation_id: string;
  /** The transcript version summarized: the one listSegments returns. */
  transcript_id: string;
  model: string;
  prompt_version: string;
  created_at: string;
  items: SummaryItem[];
}

export type StageName = "transcribe" | "diarize" | "summarize" | "index";
export type StageState = "not_started" | "pending" | "running" | "succeeded" | "failed";
/** running: the worker is on it (poll); anything else: nothing moves on its own. */
export type PipelineState = "awaiting_audio" | "running" | "failed" | "succeeded" | "idle";

export interface StageStatus {
  stage: StageName;
  state: StageState;
  job_id: string | null;
  attempts: number;
  max_attempts: number | null;
  /** Exception type and message of the last attempt, when it failed or is being retried. */
  error: string | null;
  next_attempt_at: string | null;
  started_at: string | null;
  finished_at: string | null;
}

export interface ConversationStatus {
  conversation_id: string;
  state: PipelineState;
  stages: StageStatus[];
}

export interface SearchHit {
  chunk_id: string;
  conversation_id: string;
  conversation_title: string;
  meeting_date: string;
  source: TrackSource | null;
  start_ms: number;
  end_ms: number;
  /** Display names a person gave, else the anonymous labels ("Speaker 2", "Me"). */
  speakers: string[];
  /** The transcript segments it is made of: what a citation points at. */
  segment_ids: string[];
  text: string;
  /** The text with matched words in [[double brackets]] (keyword matches only). */
  highlight: string | null;
  score: number;
  keyword_rank: number | null;
  vector_rank: number | null;
}

export interface SearchResponse {
  query: string;
  /** What ran: hybrid falls back to keyword when meaning search is unavailable. */
  mode: "hybrid" | "keyword" | "vector";
  note: string | null;
  results: SearchHit[];
}
