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
  ui_theme?: "light" | "dark" | "system";
  /** A profile photo is set (GET /me/photo), 14.13. */
  has_photo?: boolean;
  /** Changes with every new photo (14.16): screens fetch /me/photo?v=<this>. */
  photo_version?: string | null;
}

/** The admin's people list: e-mail and whether the person still has to set a password. */
export interface AdminUser extends User {
  email: string | null;
  invite_pending: boolean;
  /** Signs in with Google (plan 3.10). */
  google?: boolean;
}

/** PATCH /admin/users/{id}: with maker-checker on, making someone an admin files a
 *  request (202) instead of changing the role. */
export interface UserChange extends User {
  admin_grant_request_id?: string | null;
}

/** How people can sign in (asked before anyone is signed in). */
export interface SignInProviders {
  google: boolean;
  /** null when several organizations sign in here. */
  google_domain: string | null;
  /** false: only the emergency admin account may still use a password. */
  password: boolean;
  /** For the sign-in footer (14.18). */
  version?: string;
  release?: string | null;
  support_email?: string | null;
}

/** Shown once: the web app turns the token into <app>/set-password#token=… */
export interface SetupLink {
  user: AdminUser;
  setup_token: string;
  expires_at: string;
}

export interface BulkInviteRow {
  display_name: string;
  email: string;
  created: boolean;
  error: string | null;
  result: SetupLink | null;
}

export interface SetupLinkInfo {
  username: string;
  display_name: string;
  expires_at: string;
}

export interface DirectoryUser {
  id: string;
  username: string;
  display_name: string;
}

/** An attendee offered when a meeting starts (10.31). */
export interface SuggestedUser extends DirectoryUser {
  shared_meetings: number;
  workspace: boolean;
}

export interface Conversation {
  id: string;
  title: string;
  owner_id: string;
  meeting_type: MeetingType;
  created_at: string;
  recording_completed_at: string | null;
  /** When the recorder confirmed participants were told about the recording. */
  recording_consent_at?: string | null;
  recording_notice_version?: string | null;
  /** Parts of the recording (plan 10.22): more than 1 once it was continued; while
   *  the recording is open, the last part is the one being added. */
  recording_parts?: number;
  has_transcript: boolean;
  /** Diarized: segments carry anonymous speaker labels ("Speaker 1"). */
  has_speakers: boolean;
  /** The current transcript version has a summary. */
  has_summary: boolean;
  /** From its jobs; "running" means the worker is still on it. */
  pipeline_state: PipelineState;
  /** The signed-in user's access; only on GET /conversations/{id}. */
  my_access?: AccessLevel | null;
  /** When a processing stage last finished successfully (freshness, plan 14.5). */
  processed_at?: string | null;
  // Who transcribed the current version and, after a fallback, why (plan 4.11).
  transcribed_with?: string | null;
  transcription_fallback?: string | null;
  // Stretches whose speakers were told apart in a simpler way (10.78).
  simple_separation?: { source: string; start_ms: number; end_ms: number }[];
  // Minutes missing from the recording (12.10); no end: it was not continued.
  recording_gaps?: { started_at: string; ended_at: string | null; reason: "slept" | "no_sound" | "stopped" }[];
}

export interface Segment {
  id: string;
  conversation_id: string;
  transcript_id: string;
  /** The raw ASR segment this one was split from; null on raw segments. */
  source_segment_id: string | null;
  source: TrackSource | null;
  /** The speaker as corrected in the speaker editor (10.14), else as diarized. */
  speaker_label: string | null;
  /** People moved this line to another speaker (the diarized label is kept). */
  speaker_moved?: boolean;
  language: string | null;
  start_ms: number;
  end_ms: number;
  /** PII (Aadhaar, PAN, account, card, phone) appears as markers like "[PHONE]". */
  text: string;
  /** The PII kinds hidden in this segment. */
  redacted?: string[];
  /** Detector patterns when the line looks like an instruction to an AI. */
  instruction_flags?: string[];
  /** [start, end, confidence] character spans of words the recognizer was unsure of. */
  low_confidence?: [number, number, number][];
  /** Word confidences exist for this line. */
  confidence_known?: boolean;
  /** How loud the line was (dBFS), and whether it is quiet enough to check (10.21). */
  level_dbfs?: number | null;
  low_audio?: boolean;
  /** How sure the recognizer was of the line (10.37), and whether it is unclear
   *  (low confidence or low audio): shown as "[unclear]" unless the reader asks to see
   *  what the model heard. */
  line_confidence?: number | null;
  unclear?: boolean;
  unclear_reason?: "low_confidence" | "low_audio" | null;
  /** A person corrected this line (plan 14.3). */
  edited?: boolean;
  /** The script this line is shown in: original, roman, or english (machine translation). */
  script?: "original" | "roman" | "english";
}

/** Transcript views (plan 10.29): derived text; the recognizer's output is unchanged. */
export type TranscriptView = "roman" | "original" | "english";

export interface TranscriptScripts {
  lines: number;
  roman: { lines: number; converter: string | null };
  english: { lines: number; converter: string | null };
  translation: "none" | "waiting" | "running" | "ready" | "failed";
  choice: TranscriptView;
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
  /** 0 for the first recording, 1, 2, ... for audio added later (plan 10.22). */
  part?: number;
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
  /** null: a continued recording was closed with nothing added. */
  job_id: string | null;
  recording_parts?: number;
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
  /** The evaluator's verdict: supported, partial ("check this"), or null (not checked yet). */
  verdict?: "supported" | "partial" | null;
  verdict_reason?: string | null;
  /** A person corrected the wording (plan 14.3). */
  edited?: boolean;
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
  /** Share of items the separate evaluator found supported; null until checked. */
  pass_rate?: number | null;
  evaluated_at?: string | null;
  /** Items hidden because the evaluator found no support for them in their lines. */
  hidden_count?: number;
  /** Made with an older prompt that may name anonymous speakers (10.67). */
  outdated?: boolean;
}

export type StageName = "transcribe" | "diarize" | "screen" | "summarize" | "evaluate_summary" | "extract_actions" | "follow_up" | "index";
export type StageState = "not_started" | "pending" | "running" | "succeeded" | "failed" | "cancelled";
/** running: the worker is on it (poll); anything else: nothing moves on its own. */
export type PipelineState = "awaiting_audio" | "running" | "failed" | "cancelled" | "succeeded" | "idle";

export interface StageStatus {
  stage: StageName;
  state: StageState;
  job_id: string | null;
  /** The job that stands for the stage, e.g. transcribe_indic for transcribe. */
  job_stage?: string | null;
  attempts: number;
  max_attempts: number | null;
  /** Exception type and message of the last attempt, when it failed or is being retried. */
  error: string | null;
  /** Why it failed, as a code (lib/failures.ts has the words). */
  reason?: string | null;
  next_attempt_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  /** "ai_usage_limit": waiting for the AI provider's usage limit to reset, until `waiting_until`. */
  waiting_for?: string | null;
  /** "indic_worker": the Indic worker is down since `waiting_since` (10.61). */
  waiting_since?: string | null;
  waiting_until?: string | null;
}

export interface ConversationStatus {
  conversation_id: string;
  state: PipelineState;
  stages: StageStatus[];
  /** Speech recognizers a person may choose when queueing transcription again. */
  providers?: string[];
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

/** Context sources a person may switch off for a question. */
export type SwitchableSource = "glossary" | "people" | "workspace_notes" | "pinned_meetings";

export type QuestionStatus = "pending" | "running" | "answered" | "unknown" | "failed" | "stopped";

export interface Citation {
  segment_id: string;
  conversation_id: string;
  conversation_title: string;
  start_ms: number;
  end_ms: number;
  /** A display name an editor set, else the anonymous label. */
  speaker: string | null;
  source: TrackSource | null;
  text: string;
}

export interface Claim {
  text: string;
  citations: Citation[];
}

/** One block the answer was built from (the context manifest). */
export interface AnswerSource {
  ref: string;
  layer: "global" | "workspace" | "session";
  source: string;
  kind: string;
  source_id: string;
  tokens: number;
  cites: string[];
  label?: string;
}

export interface Question {
  id: string;
  question: string;
  conversation_id: string | null;
  created_at: string;
  finished_at: string | null;
  status: QuestionStatus;
  /** A meeting the answer cites is no longer open to you: nothing is shown. */
  withheld: boolean;
  claims: Claim[];
  sources: AnswerSource[];
  excluded_sources: string[];
  /** Meetings switched off for this question (plan 14.5). */
  excluded_conversation_ids?: string[];
  /** Statements left out because they cited nothing or their sources did not support them. */
  dropped_count: number;
  error: string | null;
  /** "mine": searched only my meetings (My Smriti's Ask box). */
  scope?: "all" | "mine";
}

export interface QuestionListItem {
  id: string;
  question: string;
  conversation_id: string | null;
  created_at: string;
  status: QuestionStatus;
}

export interface ReceivedChunks {
  chunks: { index: number; size_bytes: number; sha256: string }[];
  total_bytes: number;
  next_index: number;
  finalized: boolean;
  /** When the last part arrived. */
  last_received_at?: string | null;
}

export type ActionStatus = "open" | "in_progress" | "blocked" | "overdue" | "done" | "dropped";
export type AssigneeStatus = "pending" | "in_progress" | "blocked" | "done";

export interface ActionAssignee {
  id: string;
  display_name: string;
  user_id: string | null;
  person_id: string | null;
  speaker_label: string | null;
  /** Named in the cited lines, or the speaker's name was confirmed. */
  confirmed: boolean;
  status: AssigneeStatus;
  evidence_segment_ids: string[];
}

export interface ActionDeadline {
  id: string;
  due_date: string | null;
  stated_as: string | null;
  quote: string | null;
  source: "stated" | "smriti_set" | "manual";
  reason: string | null;
  evidence_segment_ids: string[];
  acceptance: "binding" | "pending" | "accepted" | "changed";
  active: boolean;
  set_by: string | null;
  set_by_name: string | null;
  accepted_by: string | null;
  accepted_by_name: string | null;
  accepted_at: string | null;
  created_at: string;
}

export interface StatusProposal {
  id: string;
  assignee_id: string | null;
  conversation_id: string;
  conversation_title: string | null;
  proposed_status: AssigneeStatus;
  quote: string;
  segment_ids: string[];
  state: "pending" | "confirmed" | "rejected";
  decided_by: string | null;
  decided_at: string | null;
  created_at: string;
}

export interface ActionPoint {
  id: string;
  title: string;
  description: string | null;
  workspace_id: string | null;
  origin_conversation_id: string;
  origin_conversation_title: string | null;
  evidence_segment_ids: string[];
  status: ActionStatus;
  assignees: ActionAssignee[];
  deadline: ActionDeadline | null;
  deadline_history: ActionDeadline[];
  /** Dependencies you can open; others are only counted (hidden_*). */
  blocked_by: string[];
  blocks: string[];
  hidden_blocked_by?: number;
  hidden_blocks?: number;
  mentions: { conversation_id: string; kind: string; segment_ids: string[] }[];
  proposals: StatusProposal[];
  closed_at: string | null;
  created_at: string;
  /** The caller may edit the title (an editor of the origin meeting). */
  can_edit?: boolean;
}

/** A cited line behind a summary item, action point or answer (GET /sources). */
export interface SourceLine {
  segment_id: string;
  conversation_id: string;
  conversation_title: string;
  start_ms: number;
  end_ms: number;
  speaker: string | null;
  source: TrackSource | null;
  text: string;
}

/** A proposal waiting for my decision (GET /action-points/proposals, plan 14.6). */
export interface PendingProposal extends StatusProposal {
  action_point_id: string;
  action_point_title: string;
  assignee_name: string | null;
}

/** A tool call an agent wants to make for me (GET /approvals). */
export interface ToolApproval {
  id: string;
  created_at: string;
  run_id: string;
  tool_name: string;
  risk: string;
  arguments: Record<string, unknown> | string;
  approved_arguments: Record<string, unknown> | string | null;
  status: "pending" | "approved" | "rejected";
  decided_by: string | null;
  decided_at: string | null;
  result: unknown;
  error: string | null;
  redacted: boolean;
}

/** An in-app notification (GET /notifications). */
export interface AppNotification {
  id: string;
  created_at: string;
  kind: string;
  conversation_id: string | null;
  payload: Record<string, unknown>;
  read_at: string | null;
}

// --- My Smriti (GET /me/home, /me/counts, /me/preferences; plan 14.8) ---------------

export interface PointRef {
  id: string;
  title: string;
  status: ActionStatus;
  origin_conversation_id: string;
  origin_conversation_title: string | null;
}

export interface Blocker {
  point: PointRef;
  /** visible false: an action point you cannot open (nothing about it is shown). */
  waiting_on: { visible: boolean; point: PointRef | null; assignees: string[] } | null;
  since: string;
  kind: "dependency" | "status";
}

export interface SpeakersToConfirm {
  conversation_id: string;
  conversation_title: string;
  speaker_labels: string[];
  action_point_count: number;
}

export interface Notice {
  kind: "break_glass_started" | "deletion_pending" | string;
  conversation_id: string | null;
  conversation_title: string | null;
  created_at: string;
  notification_id: string | null;
  details: Record<string, unknown>;
}

export interface MyMeeting {
  id: string;
  title: string;
  meeting_type: MeetingType;
  created_at: string;
  role: "owner" | "attended";
  pipeline_state: string;
  summary_status: "ready" | "processing" | "failed" | "not_yet";
  my_action_points: PointRef[];
}

export interface MyCounts {
  overdue: number;
  to_confirm: number;
  /** Smriti-set deadlines on my action points waiting for my acceptance (14.12). */
  awaiting_acceptance?: number;
  /** Tool approvals and proposals I may decide, plus unread notifications (14.12). */
  inbox?: number;
}

export interface MyHome {
  my_day: {
    today: string;
    week_ends: string;
    due_today: ActionPoint[];
    due_this_week: ActionPoint[];
    overdue: ActionPoint[];
    awaiting_acceptance: ActionPoint[];
  };
  blockers: { blocking_me: Blocker[]; waiting_on_me: Blocker[] };
  to_confirm: {
    speakers: SpeakersToConfirm[];
    proposals: PendingProposal[];
    approvals: { id: string; tool_name: string; risk: string; created_at: string }[];
    notices: Notice[];
  };
  meetings: MyMeeting[];
  commitments: ActionPoint[];
  counts: MyCounts;
}

export type NotificationChannel = "in_app" | "email" | "teams";

export interface NotificationKind {
  kind: string;
  label: string;
  audience: "everyone" | "admins";
}

export interface SessionInfo {
  id: string;
  device: string | null;
  started_at: string | null;
  last_active_at: string;
  ends_at: string;
  current: boolean;
}

export interface MeetingShares {
  conversation_id: string;
  title: string;
  created_at: string;
  shared_with: { user_id: string; name: string; level: string; since: string }[];
}

export interface ConfigValue {
  group: string;
  label: string;
  value: string;
  env: string;
}

export interface AboutInfo {
  version: string;
  release: string | null;
  environment: string;
  /** The web build the server serves (null in development), 14.17. */
  web_build?: string | null;
  /** Who to contact for help (SUPPORT_EMAIL); null when unset. */
  support_email?: string | null;
}

export interface GlossaryTerm {
  id: string;
  term: string;
  aliases: string[];
  expansion: string;
  notes: string | null;
  updated_at: string;
}

export interface DirectoryPerson {
  id: string;
  name: string;
  aliases: string[];
  role: string | null;
  team: string | null;
  notes: string | null;
  updated_at: string;
}

export interface ServiceTokenInfo {
  id: string;
  name: string;
  scope: string;
  created_at: string;
  last_seen_at: string | null;
  revoked_at: string | null;
  alive: boolean;
}

export interface MyPreferences {
  /** null: the organization's default (default_summary_language). */
  summary_language: "English" | "Hindi" | null;
  notification_channel: NotificationChannel;
  /** "HH:MM:SS" local time, or null for no digest. */
  digest_time: string | null;
  home_page: "my_smriti" | "conversations";
  action_board_view: "mine" | "all" | "meeting";
  /** IANA zone; null = the organization's (default_time_zone). 14.13 */
  time_zone?: string | null;
  default_time_zone?: string;
  muted_notifications?: string[];
  /** Plan 18.10: Talk to Smriti and the mic; false = no voice for this person. */
  voice_enabled?: boolean;
  notification_kinds?: NotificationKind[];
  delivery_available: NotificationChannel[];
  digest_available: boolean;
  default_summary_language: string;
}

// --- Speaker identification (plans 10.11-10.15) -----------------------------------------

export interface Attendee {
  id: string;
  user_id: string | null;
  display_name: string;
  /** Has a voiceprint, so can be suggested (the voiceprint itself is never shown). */
  enrolled: boolean;
}

export interface AttendeeInput {
  user_id?: string;
  display_name?: string;
}

export interface SpeakerSuggestion {
  id: string;
  user_id: string;
  name: string;
  score: number;
  threshold: number;
}

/** Why a speaker was or was not suggested (10.36): unknown is better than wrong. */
export interface SpeakerMatch {
  outcome: "suggested" | "unknown";
  reason: "not_enough_speech" | "too_faint" | "not_enrolled" | "ambiguous" | "mixed_voices" | "another_voice" | null;
  message: string | null;
  score: number | null;
  second_score: number | null;
  could_be: string[];
  threshold: number | null;
  margin: number | null;
  consistency: number | null;
  clean_seconds: number;
  total_seconds: number;
}

export interface EditorSpeaker {
  label: string;
  source: TrackSource | null;
  lines: number;
  seconds: number;
  /** not_enrolled: a real person with no voiceprint (10.43), maybe named for this meeting only. */
  state: "confirmed" | "not_enrolled" | "mixed" | "unknown" | "unconfirmed" | "me";
  name: string | null;
  user_id: string | null;
  /** A confirmed Smriti user who has a voiceprint; null when no user is named. */
  enrolled?: boolean | null;
  /** 10.47: a typed name with no voiceprint: meetings I can open where it was given, and
   *  whether that is often enough to suggest inviting them to enroll. */
  named_meetings?: number | null;
  invite_suggested?: boolean;
  suggestion: SpeakerSuggestion | null;
  merge_with: string[];
  match?: SpeakerMatch | null;
}

/** Where to listen for each speaker (10.74): times only. */
export type SpeakerClips = Record<string, { source: TrackSource; start_ms: number; end_ms: number }[]>;

export interface SpeakerEditorView {
  conversation_id: string;
  meeting_type: MeetingType;
  speakers: EditorSpeaker[];
  attendees: Attendee[];
  has_transcript: boolean;
  /** How many people spoke, as set on the meeting (10.20), and the target diarization uses. */
  expected_speakers?: number | null;
  speakers_hint?: number | null;
}

export interface VoiceConsent {
  version: string;
  text: string;
  /** What to talk about: free speech, shown while recording. */
  prompt: string;
  enabled: boolean;
  /** Detected speech needed (silences do not count), the target, the cut-off. */
  min_speech_seconds: number;
  target_speech_seconds: number;
  max_seconds: number;
  max_recordings: number;
}

export type EnrollmentKind = "replace" | "add";

export type VoiceQuality = "accepted" | "too_short" | "too_quiet" | "too_loud" | "too_noisy" | "unreadable";

export type VoiceEnrollmentState = "enrolled" | "processing" | "needs_re_recording" | "deleted_by_person" | "not_enrolled";

/** One person on the admin "Voice enrollment" page: status only, never audio or a voiceprint. */
export interface VoiceEnrollmentPerson {
  user_id: string;
  username: string;
  display_name: string | null;
  status: VoiceEnrollmentState;
  enrolled: boolean;
  enrolled_at: string | null;
  devices: number;
  quality: VoiceQuality | null;
  last_updated: string | null;
  last_reminded_at: string | null;
  can_remind: boolean;
}

export interface VoiceEnrollmentOverview {
  enabled: boolean;
  users: number;
  enrolled: number;
  by_status: Partial<Record<VoiceEnrollmentState, number>>;
  people: VoiceEnrollmentPerson[];
}

export interface VoiceStatus {
  enabled: boolean;
  enrolled: boolean;
  consent_version: string | null;
  consent_at: string | null;
  enrolled_at: string | null;
  updated_at: string | null;
  learned_meetings: number;
  /** 10.73: made with an older voice model: unused until a meeting confirms this person. */
  waiting_for_meeting?: boolean;
  /** The voiceprint's current version (10.38); null when not enrolled. */
  version?: number | null;
  enrolled_seconds: number | null;
  /** Enrollment recordings in the voiceprint (a second one comes from another device). */
  recordings: number;
  last_enrollment: {
    status: "pending" | "done" | "failed";
    kind: EnrollmentKind;
    /** The quality check: accepted, or why to record again (error says it in words). */
    quality?: VoiceQuality | null;
    quality_metrics?: Record<string, number | null> | null;
    error: string | null;
    created_at: string;
    finished_at: string | null;
  } | null;
}

/** One version of my voiceprint (10.38): numbers and dates only, never the voiceprint
 *  or which meeting taught it. */
export interface VoiceVersion {
  version: number;
  change: "enrolled" | "re_recorded" | "device_added" | "learned" | "rolled_back" | "rebuilt";
  created_at: string;
  current: boolean;
  restored_version: number | null;
  /** False: made with an older voice model, kept but never used again (10.73). */
  usable?: boolean;
  samples: number;
  recordings: number;
}

/** The signed-in person's organization (plan 22.2): name and branding. */
export interface Branding {
  id: string;
  name: string;
  brand_name: string;
  has_logo: boolean;
  /** The organization that runs this install: its admins see install-wide pages. */
  is_operator: boolean;
}

/** One setting: its effective value and where it comes from. */
export interface OrgSetting<T> {
  value: T | null;
  /** organization: set here · install: the install's default (operator only) · none */
  source: "organization" | "install" | "none";
}

export interface OrganizationSettings {
  id: string;
  slug: string;
  name: string;
  is_operator: boolean;
  brand_name: OrgSetting<string>;
  has_logo: boolean;
  sign_in_domain: OrgSetting<string>;
  admin_emails: OrgSetting<string[]>;
  retention_days: OrgSetting<number>;
  /** Summaries and action points (10.18); English when not set. */
  summary_language?: OrgSetting<string>;
  retention_enforced: boolean;
  cloud_allowed_recordings: OrgSetting<string[]>;
  /** 10.35: Claude may run every meeting's AI steps (development only; transcription stays on premises). */
  cloud_llm_all_meetings?: OrgSetting<boolean>;
  operator_only: string[];
}

export interface OrganizationUpdate {
  name?: string;
  brand_name?: string | null;
  admin_emails?: string[] | null;
  retention_days?: number | null;
  summary_language?: "English" | "Hindi" | null;
  sign_in_domain?: string | null;
  cloud_allowed_recordings?: string[] | null;
  cloud_llm_all_meetings?: boolean | null;
}

/** The Smriti Assistant (plan 11.7). */
export type AssistantStatus = "pending" | "answered" | "unknown" | "stopped" | "failed";

export interface AssistantSectionLink {
  id: string;
  title: string;
  link: string;
}

export interface AssistantMessage {
  id: string;
  thread_id: string;
  text: string;
  page: string | null;
  status: AssistantStatus;
  answer: { text: string; sections: AssistantSectionLink[] }[];
  follow_up: string | null;
  error: string | null;
  created_at: string;
  finished_at: string | null;
  /** 11.8: how it was handled, a short line, and what it did or proposes. */
  mode?: "help" | "act" | "ask" | "refuse" | null;
  say?: string | null;
  actions?: AssistantAction[];
}

export type AssistantActionStatus = "done" | "awaiting_confirmation" | "cancelled" | "refused" | "error";

/** One thing the assistant did or proposes (11.8). Writes wait for the person:
 *  `title` (written by code, not the AI) is exactly what Confirm runs. */
export interface AssistantAction {
  tool: string;
  risk: "read" | "write" | "external" | string;
  status: AssistantActionStatus;
  title: string;
  error: string | null;
  approval_id: string | null;
  needs_title: boolean;
  done: string | null;
  navigate: string | null;
  client: string | null;
  arguments?: Record<string, unknown> | null;
  items: { title: string; link: string | null; detail: string | null }[];
}

/** A maker-checker request (13.1) a second admin decides (Inbox). */
export interface AdminApprovalRequest {
  id: string;
  created_at: string;
  kind: string;
  status: "pending" | "approved" | "rejected";
  summary: string;
  requested_by_name: string | null;
  can_decide: boolean;
  result: Record<string, unknown> | null;
}

// --- Voice commands (plans 18.9-18.13) ----------------------------------------------------

export interface VoiceCommandStatus {
  enabled: boolean;
  available: boolean;
  max_seconds: number;
  reason: string | null;
}

export type VoiceIntent =
  | "yes"
  | "no"
  | "cancel"
  | "repeat"
  | "start_recording"
  | "stop_recording"
  | "meeting_type"
  | "meeting_name"
  | "assistant"
  | "unclear"
  | "ignored";

export interface VoiceCommand {
  text: string;
  heard: { intent: VoiceIntent; slots: Record<string, string> };
  model: string | null;
  wait_ms: number | null;
  recognize_ms: number | null;
  total_ms: number;
}

/** Daily meeting e-mail (plan 18.6): one address on my own recipient list. */
export interface EmailRecipient {
  id: string;
  address: string;
  name: string | null;
  active: boolean;
}

export type MeetingEmailState = "asked" | "approved" | "declined" | "sent";

export interface MeetingEmailItem {
  conversation_id: string;
  title: string;
  state: MeetingEmailState;
  recipient_ids: string[];
  /** Which e-mail of the evening it goes in; null = not decided yet. */
  group_no: number | null;
  asked_at: string;
  decided_at: string | null;
  sent_at: string | null;
}

/** GET /me/meeting-emails */
export interface MeetingEmailOverview {
  enabled: boolean;
  mail_ready: boolean;
  send_time: string;
  next_send_at: string;
  asked: MeetingEmailItem[];
  tonight: MeetingEmailItem[];
  needs_grouping: boolean;
  recipients: EmailRecipient[];
}

/** GET /conversations/{id}/email */
export interface ConversationEmail {
  /** Approved after today's sending time: being sent right away. */
  sending_now?: boolean;
  enabled: boolean;
  can_decide: boolean;
  state: MeetingEmailState | null;
  recipient_ids: string[];
  sent_at: string | null;
  next_send_at: string;
  recipients: EmailRecipient[];
}
