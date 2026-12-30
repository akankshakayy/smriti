import { API_BASE, rawRequest, request, tokens, upload } from "./client";
import type {
  VoiceCommand,
  VoiceCommandStatus,
  AdminApprovalRequest,
  ConversationEmail,
  EmailRecipient,
  MeetingEmailOverview,
  AssistantMessage,
  TranscriptScripts,
  TranscriptView,
  AppNotification,
  PendingProposal,
  ToolApproval,
  SourceLine,
  ActionPoint,
  ActionStatus,
  AssigneeStatus,
  AccessLevel,
  CompleteResult,
  Conversation,
  DirectoryUser,
  SuggestedUser,
  ConversationStatus,
  MeetingType,
  Question,
  ReceivedChunks,
  QuestionListItem,
  Role,
  Segment,
  SearchResponse,
  Share,
  StageName,
  SwitchableSource,
  Summary,
  TokenResponse,
  Track,
  TrackSource,
  User,
  AdminUser,
  Branding,
  OrganizationSettings,
  OrganizationUpdate,
  SignInProviders,
  UserChange,
  BulkInviteRow,
  SetupLink,
  SetupLinkInfo,
  MyCounts,
  MyHome,
  MyPreferences,
  Attendee,
  AttendeeInput,
  SpeakerClips,
  SpeakerEditorView,
  VoiceConsent,
  VoiceEnrollmentOverview,
  EnrollmentKind,
  VoiceStatus,
  VoiceVersion,
  AboutInfo,
  ConfigValue,
  DirectoryPerson,
  GlossaryTerm,
  MeetingShares,
  ServiceTokenInfo,
  SessionInfo,
} from "./types";

export async function login(username: string, password: string): Promise<void> {
  tokens.set(await request<TokenResponse>("/auth/login", { method: "POST", json: { username, password } }));
}

export const me = () => request<User>("/auth/me");

export const signInProviders = () => request<SignInProviders>("/auth/providers");

/** Where "Sign in with Google" goes: the server sends the browser on to Google. */
export const googleStartUrl = () => `${API_BASE}/auth/google/start`;

/** Trade the one-time hand-off code from Google's redirect for Smriti's tokens. */
export async function completeGoogleSignIn(handoff: string): Promise<void> {
  tokens.set(await request<TokenResponse>("/auth/google/complete", { method: "POST", json: { handoff } }));
}

export const savePreferences = (prefs: { ui_theme: "light" | "dark" | "system" }) =>
  request<User>("/auth/me/preferences", { method: "PUT", json: prefs });

export const listConversations = () => request<Conversation[]>("/conversations");

export const getConversation = (id: string) => request<Conversation>(`/conversations/${id}`);

export const createConversation = (title: string, meeting_type: MeetingType, attendees: AttendeeInput[] = []) =>
  request<Conversation>("/conversations", { method: "POST", json: { title, meeting_type, attendees } });

export const listSegments = (id: string, script?: TranscriptView) =>
  request<Segment[]>(`/conversations/${id}/segments`, { query: script && script !== "original" ? { script } : undefined });

/** Which script views exist for a meeting and the one I last chose (plan 10.29). */
export const getScripts = (id: string) => request<TranscriptScripts>(`/conversations/${id}/scripts`);

export const chooseScript = (id: string, script: TranscriptView) =>
  request<{ script: TranscriptView }>(`/conversations/${id}/scripts/choice`, { method: "PUT", json: { script } });

/** Ask for the English machine translation (queued; an AI stage). */
export const requestTranslation = (id: string) =>
  request<{ job_id: string | null }>(`/conversations/${id}/translation`, { method: "POST" });

/** The current transcript version's summary; null until the worker has written it. */
/** The cited lines the caller may see, in the order asked (plan 14.2). */
export const getSources = (segmentIds: string[]) =>
  request<SourceLine[]>(`/sources?${segmentIds.map((id) => `segment_ids=${encodeURIComponent(id)}`).join("&")}`);

export const getSummary = (id: string) => request<Summary | null>(`/conversations/${id}/summary`);

/** Hybrid search (keyword across scripts + meaning) over meetings you can access. */
export const searchMeetings = (q: string, signal?: AbortSignal) =>
  request<SearchResponse>("/search", { query: { q, limit: 50 }, signal });

/** Ask the agent; it answers in the background (poll getQuestion while pending/running). */
export const askQuestion = (body: {
  question: string;
  conversation_id?: string | null;
  exclude_sources?: SwitchableSource[];
  exclude_conversation_ids?: string[];
  /** "mine": only my meetings (owned, attended, or where my action points come from). */
  scope?: "all" | "mine";
}) => request<Question>("/questions", { method: "POST", json: body });

export const getQuestion = (id: string) => request<Question>(`/questions/${id}`);

export const listQuestions = () => request<QuestionListItem[]>("/questions");

/** Fire-and-forget usage signal (the server queues it; never blocks the UI). */
export const sendEvent = (body: {
  type: "answer_copied";
  resource_type?: string;
  resource_id?: string;
  properties?: Record<string, unknown>;
}) => request<{ accepted: boolean }>("/telemetry/events", { method: "POST", json: body }).catch(() => undefined);

/** The recorder confirms participants were told the meeting is being recorded. */
export const confirmRecordingConsent = (id: string, noticeVersion: string) =>
  request(`/conversations/${id}/recording/consent`, {
    method: "POST",
    json: { participants_informed: true, notice_version: noticeVersion },
  });

/** One chunk of a track being recorded, with its SHA-256 (resumable upload). */
export const putChunk = (id: string, source: TrackSource, index: number, data: Blob, sha256: string) =>
  rawRequest(`/conversations/${id}/tracks/${source}/chunks/${index}`, {
    method: "PUT",
    body: data,
    headers: { "Content-Type": data.type || "audio/webm", "X-Chunk-SHA256": sha256 },
  }).then(() => undefined);

export const listChunks = (id: string, source: TrackSource) =>
  request<ReceivedChunks>(`/conversations/${id}/tracks/${source}/chunks`);

/** Join the uploaded chunks into the track (then completeRecording starts the pipeline). */
export const finalizeChunks = (id: string, source: TrackSource, chunkCount: number, contentType: string) =>
  request<Track>(`/conversations/${id}/tracks/${source}/chunks/finalize`, {
    method: "POST",
    json: { chunk_count: chunkCount, content_type: contentType.split(";")[0] },
  });

/** Action points you can see: by meeting, only yours, or by (derived) status. */
export const listActionPoints = (filter: { conversation_id?: string; mine?: boolean; action_status?: ActionStatus }) =>
  request<ActionPoint[]>("/action-points", {
    query: {
      conversation_id: filter.conversation_id,
      mine: filter.mine ? "true" : undefined,
      action_status: filter.action_status,
    },
  });

export const setAssigneeStatus = (pointId: string, assigneeId: string, status: AssigneeStatus) =>
  request<ActionPoint>(`/action-points/${pointId}/assignees/${assigneeId}`, { method: "PATCH", json: { status } });

export const acceptDeadline = (pointId: string) =>
  request<ActionPoint>(`/action-points/${pointId}/deadline/accept`, { method: "POST" });

export const changeDeadline = (pointId: string, dueDate: string, reason?: string) =>
  request<ActionPoint>(`/action-points/${pointId}/deadline`, {
    method: "PUT",
    json: { due_date: dueDate, reason: reason || null },
  });

export const decideProposal = (proposalId: string, decision: "confirm" | "reject") =>
  request<ActionPoint>(`/action-points/proposals/${proposalId}/decision`, { method: "POST", json: { decision } });

/** Settings the app needs to explain what it shows (e.g. the confidence threshold). */
// Admins: is the deployment healthy (plan 17.3)?
export interface SystemStatus {
  checked_at: string;
  healthy: boolean;
  environment: string;
  release: string | null;
  providers: Record<string, string>;
  cloud_providers: string[];
  cloud_allowed_recordings: number;
  checks: Record<string, string>;
  jobs: {
    pending: number;
    running: number;
    succeeded_24h: number;
    failed_24h: number;
    last_finished_at: string | null;
    oldest_pending_seconds: number | null;
  };
  backup: {
    started_at: string;
    finished_at: string | null;
    ok: boolean;
    dump: string | null;
    dump_bytes: number | null;
    storage_copy: string | null;
    storage_bytes: number | null;
    error: string | null;
    restore_test_ok: boolean | null;
    restore_test_seconds: number | null;
  } | null;
  disk: { total_bytes: number; free_bytes: number } | null;
  asr?: {
    chain: string[];
    sarvam_today_hours: number;
    sarvam_month_hours: number;
    sarvam_budget_hours: number | null;
    sarvam_budget_percent: number | null;
    fallback_meetings: number;
    recent?: {
      days: number;
      meetings: number;
      providers: Record<string, number>;
      fallback_reasons: Record<string, number>;
    };
  };
  sign_in?: {
    google: boolean;
    google_domain: string;
    password: boolean;
    emergency_admin_configured: boolean;
    admin_grant_requires_approval: boolean;
    session_max_hours: number;
    emergency_logins: { at: string; username: string; ip: string | null }[];
  };
}

// Re-transcribe with Sarvam (owner or admin; plan 4.11).
export interface RetranscribeResult {
  conversation_id: string;
  queued: boolean;
  job_id: string | null;
  reason: string | null;
}

export const retranscribeWithSarvam = (id: string) =>
  request<RetranscribeResult>(`/conversations/${id}/retranscribe`, { method: "POST", json: { provider: "sarvam" } });

export interface FallbackMeeting {
  conversation_id: string;
  provider: string | null;
  fallback_reason: string;
  transcribed_at: string;
  allowed_for_cloud: boolean;
}

// Choosing the speech recognizer (10.61): no silent fallback.
export interface TranscriptionModel {
  provider: string;
  label: string;
  available: boolean;
  default: boolean;
  reason: string | null;
  down_since: string | null;
  cloud: boolean;
}

export const transcriptionModels = (id: string) =>
  request<TranscriptionModel[]>(`/conversations/${id}/transcription/models`);

export const useTranscriptionModel = (id: string, provider: string) =>
  request<{ conversation_id: string; job_id: string; provider: string; cancelled_jobs: number }>(
    `/conversations/${id}/transcription/use-model`,
    { method: "POST", json: { provider } },
  );

export interface TranscriptionHealth {
  indic_worker: "up" | "down" | "not_used";
  down_since: string | null;
}

export const transcriptionHealth = () => request<TranscriptionHealth>("/transcription/health");

export const listFallbackMeetings = () => request<FallbackMeeting[]>("/admin/fallback-meetings");

export const retranscribeMany = (ids: string[] | null) =>
  request<RetranscribeResult[]>("/admin/retranscribe", { method: "POST", json: { conversation_ids: ids } });

export const getSystemStatus = () => request<SystemStatus>("/admin/status");

export interface UiSettings {
  low_confidence_threshold: number;
  // Development-only cloud providers in use (e.g. "claude_cli"); empty on premises.
  cloud_providers?: string[];
  // 10.35: summaries of this organization's meetings use a cloud AI service (Claude).
  cloud_summaries?: boolean;
}

export const getUiSettings = () => request<UiSettings>("/settings/ui");

export const listTracks = (id: string) => request<Track[]>(`/conversations/${id}/tracks`);

export function uploadTrack(
  id: string,
  source: TrackSource,
  file: File,
  onProgress: (fraction: number) => void,
): Promise<Track> {
  const form = new FormData();
  form.append("file", file, file.name);
  return upload<Track>(`/conversations/${id}/tracks/${source}`, form, onProgress);
}

/** The track's audio as an object URL (the endpoint needs auth, so <audio src> can't fetch it). */
export async function trackAudioUrl(id: string, source: TrackSource): Promise<string> {
  const response = await rawRequest(`/conversations/${id}/tracks/${source}/audio`);
  return URL.createObjectURL(await response.blob());
}

/** Each pipeline stage's state, attempts and last error. */
export const getStatus = (id: string) => request<ConversationStatus>(`/conversations/${id}/status`);

/** Queue a failed or cancelled stage again (editors), transcription optionally with
 *  chosen providers; returns the new status. */
export const retryStage = (id: string, stage: StageName, providers?: string[]) =>
  request<ConversationStatus>(`/conversations/${id}/stages/${stage}/retry`, {
    method: "POST",
    ...(providers ? { json: { providers } } : {}),
  });

/** Stop the meeting's processing (owner or admin): running stages stop within seconds. */
export const cancelPipeline = (id: string) =>
  request<{ conversation_id: string; cancelled: { job_id: string; stage: string; was: string }[] }>(
    `/conversations/${id}/pipeline/cancel`,
    { method: "POST" },
  );

/** Tell the meeting that nothing was recorded for a while (12.10). */
export const reportRecordingGap = (id: string, gap: { start: number; end?: number; reason: string }) =>
  request(`/conversations/${id}/recording/gaps`, {
    method: "POST",
    json: {
      started_at: new Date(gap.start).toISOString(),
      ended_at: gap.end ? new Date(gap.end).toISOString() : null,
      reason: gap.reason,
    },
  });

/** Open a new part of a finished recording (owner only, plan 10.22). */
export const continueRecording = (id: string) =>
  request<{ conversation_id: string; recording_parts: number; part: number }>(
    `/conversations/${id}/recording/continue`,
    { method: "POST" },
  );

export const completeRecording = (id: string) =>
  request<CompleteResult>(`/conversations/${id}/recording/complete`, { method: "POST" });

export const listShares = (id: string) => request<Share[]>(`/conversations/${id}/shares`);

export const share = (id: string, user_id: string, level: AccessLevel) =>
  request(`/conversations/${id}/shares`, { method: "POST", json: { user_id, level } });

export const revokeShare = (id: string, userId: string) =>
  request<void>(`/conversations/${id}/shares/${userId}`, { method: "DELETE" });

export const searchUsers = (q: string) => request<DirectoryUser[]>("/users", { query: { q } });
export const suggestedAttendees = () => request<SuggestedUser[]>("/users/suggested");

export const adminListUsers = () => request<AdminUser[]>("/admin/users");

export const adminCreateUser = (body: {
  username: string;
  password: string;
  display_name?: string;
  role: Role;
}) => request<User>("/admin/users", { method: "POST", json: body });

// Accounts by one-time set-password link (17.8): no admin ever types a password.
export const adminInviteUser = (body: { display_name: string; email: string; username?: string; role: Role }) =>
  request<SetupLink>("/admin/users/invite", { method: "POST", json: body });

export const adminBulkInvite = (people: { display_name: string; email: string }[], role: Role) =>
  request<BulkInviteRow[]>("/admin/users/invite/bulk", { method: "POST", json: { people, role } });

export const adminNewSetupLink = (userId: string) =>
  request<SetupLink>(`/admin/users/${userId}/setup-link`, { method: "POST" });

export const checkSetupLink = (token: string) =>
  request<SetupLinkInfo>("/auth/setup-link/check", { method: "POST", json: { token } });

export const setPasswordWithLink = (token: string, password: string) =>
  request<SetupLinkInfo>("/auth/setup-link/password", { method: "POST", json: { token, password } });

export const adminUpdateUser = (
  userId: string,
  body: Partial<{ display_name: string; role: Role; is_active: boolean; password: string }>,
) => request<UserChange>(`/admin/users/${userId}`, { method: "PATCH", json: body });

// Inline editing (plan 14.3).
export const getEditableLine = (cid: string, sid: string) =>
  request<{ segment_id: string; text: string; edited: boolean }>(`/conversations/${cid}/segments/${sid}/editable`);

export const correctLine = (cid: string, sid: string, text: string) =>
  request<{ segment_id: string; text: string; edited: boolean; changed: boolean }>(
    `/conversations/${cid}/segments/${sid}`, { method: "PATCH", json: { text } },
  );

export const editSummaryItem = (cid: string, itemId: string, text: string) =>
  request<{ id: string; text: string; edited: boolean; changed: boolean }>(
    `/conversations/${cid}/summary/items/${itemId}`, { method: "PATCH", json: { text } },
  );

export const editActionTitle = (pointId: string, title: string) =>
  request<ActionPoint>(`/action-points/${pointId}`, { method: "PATCH", json: { title } });

// Approvals and notifications screen (plan 14.6).
export const listMyApprovals = () => request<ToolApproval[]>("/approvals");

export const decideApproval = (id: string, decision: "approve" | "reject", args?: Record<string, unknown>) =>
  request<ToolApproval>(`/approvals/${id}/decision`, {
    method: "POST",
    json: args ? { decision, arguments: args } : { decision },
  });

export const listPendingProposals = () => request<PendingProposal[]>("/action-points/proposals");

/** Maker-checker requests of my organization (admins; 13.1, 11.8). */
export const listApprovalRequests = (status: "pending" | "approved" | "rejected" = "pending") =>
  request<AdminApprovalRequest[]>(`/admin/approval-requests?status=${status}`);

export const decideApprovalRequest = (id: string, decision: "approve" | "reject") =>
  request<AdminApprovalRequest>(`/admin/approval-requests/${id}/decision`, {
    method: "POST",
    json: { decision },
  });

export const listNotifications = () => request<AppNotification[]>("/notifications");

export const markNotificationRead = (id: string) =>
  request<AppNotification>(`/notifications/${id}/read`, { method: "POST" });

// Deleting a meeting (owner only, after typing its title; plan 13.2.5).
export interface DeletionResult {
  status: "deleted" | "pending_approval" | "none";
  request_id: string | null;
}

export const getDeletionState = (id: string) => request<DeletionResult>(`/conversations/${id}/deletion`);

export const deleteConversation = (id: string, confirmTitle: string) =>
  request<DeletionResult>(`/conversations/${id}/delete`, { method: "POST", json: { confirm_title: confirmTitle } });

// --- My Smriti (plan 14.8) ------------------------------------------------------------

export const getMyHome = () => request<MyHome>("/me/home");

export const getMyCounts = () => request<MyCounts>("/me/counts");

export const getMyPreferences = () => request<MyPreferences>("/me/preferences");

/** Only the fields given change; null clears summary_language or digest_time. */
export const saveMyPreferences = (
  prefs: Partial<
    Pick<
      MyPreferences,
      "summary_language" | "notification_channel" | "digest_time" | "home_page" | "action_board_view" | "time_zone" | "muted_notifications" | "voice_enabled"
    >
  >,
) => request<MyPreferences>("/me/preferences", { method: "PUT", json: prefs });

// --- Speaker identification (plans 10.11-10.15) -----------------------------------------

export const listAttendees = (id: string) => request<Attendee[]>(`/conversations/${id}/attendees`);

export const addAttendees = (id: string, people: AttendeeInput[]) =>
  request<Attendee[]>(`/conversations/${id}/attendees`, { method: "POST", json: people });

export const removeAttendee = (id: string, attendeeId: string) =>
  request<Attendee[]>(`/conversations/${id}/attendees/${attendeeId}`, { method: "DELETE" });

export const getSpeakerEditor = (id: string) => request<SpeakerEditorView>(`/conversations/${id}/speaker-editor`);

const speakerUrl = (id: string, label: string, action: string) =>
  `/conversations/${id}/speakers/${encodeURIComponent(label)}/${action}`;

export const renameSpeaker = (id: string, label: string, who: { user_id?: string; display_name?: string }) =>
  request<SpeakerEditorView>(speakerUrl(id, label, "name"), { method: "POST", json: who });

export const decideSpeakerSuggestion = (id: string, label: string, decision: "accept" | "reject") =>
  request<SpeakerEditorView>(speakerUrl(id, label, "suggestion"), { method: "POST", json: { decision } });

export const mergeSpeaker = (id: string, label: string, into: string) =>
  request<SpeakerEditorView>(speakerUrl(id, label, "merge"), { method: "POST", json: { into } });

export const markSpeakerUnknown = (id: string, label: string) =>
  request<SpeakerEditorView>(speakerUrl(id, label, "unknown"), { method: "POST" });

/** A real person who has not enrolled their voice (10.43); the optional name is for
 *  this meeting only and is never linked to a voice (10.47). */
export const markSpeakerNotEnrolled = (id: string, label: string, displayName: string | null) =>
  request<SpeakerEditorView>(speakerUrl(id, label, "not-enrolled"), { method: "POST", json: { display_name: displayName } });

/** 10.47: tell the organization's admins that a typed name keeps coming back without a voiceprint. */
export const suggestEnrollInvite = (id: string, label: string) =>
  request<{ meetings: number; notified: number; already: boolean }>(speakerUrl(id, label, "invite-suggestion"), { method: "POST" });

/** Two people (or more) under one label (10.74): not named until separated again. */
export const markSpeakerMixed = (id: string, label: string) =>
  request<SpeakerEditorView>(speakerUrl(id, label, "mixed"), { method: "POST" });

export const getSpeakerClips = (id: string) => request<SpeakerClips>(`/conversations/${id}/speaker-clips`);

/** Split speaker (10.20): the chosen lines become one new speaker. */
export const splitSpeaker = (id: string, label: string, segmentIds: string[]) =>
  request<SpeakerEditorView>(speakerUrl(id, label, "split"), { method: "POST", json: { segment_ids: segmentIds } });

/** The meeting's number of speakers (10.20): a target for diarization, not a cap; null = attendees. */
export const setExpectedSpeakers = (id: string, expected: number | null) =>
  request<SpeakerEditorView>(`/conversations/${id}/expected-speakers`, { method: "PUT", json: { expected_speakers: expected } });

/** Re-identify speakers (10.20): diarize again with `n` speakers as the target (never a cap, 10.42), no re-transcription. */
export const reidentifySpeakers = (id: string, n: number) =>
  request<{ conversation_id: string; job_id: string; num_speakers: number }>(`/conversations/${id}/speakers/reidentify`, {
    method: "POST",
    json: { num_speakers: n },
  });

/** `to` null: the line starts a new speaker. */
export const moveLine = (id: string, segmentId: string, to: string | null) =>
  request<SpeakerEditorView>(`/conversations/${id}/segments/${segmentId}/speaker`, { method: "POST", json: { to } });

export const getVoiceConsent = () => request<VoiceConsent>("/me/voice/consent");

export const getMyVoice = () => request<VoiceStatus>("/me/voice");

export function enrollVoice(recording: Blob, consentVersion: string, kind: EnrollmentKind = "replace"): Promise<VoiceStatus> {
  const form = new FormData();
  const type = recording.type.split(";")[0] || "audio/webm";
  form.append("file", new File([recording], `voice.${type.split("/")[1] ?? "webm"}`, { type }));
  form.append("consent_version", consentVersion);
  form.append("agree", "true");
  form.append("kind", kind);
  return request<VoiceStatus>("/me/voice/enrollment", { method: "POST", body: form });
}

export const deleteMyVoice = () => request<VoiceStatus>("/me/voice", { method: "DELETE" });

export const getMyVoiceVersions = () => request<VoiceVersion[]>("/me/voice/versions");

export const rollbackMyVoice = (version: number) =>
  request<VoiceStatus>("/me/voice/rollback", { method: "POST", json: { version } });

export const getVoiceEnrollmentOverview = () => request<VoiceEnrollmentOverview>("/admin/voice-enrollment");

export const remindToEnroll = (userId: string) =>
  request<{ user_id: string; reminded_at: string }>(`/admin/voice-enrollment/${userId}/remind`, { method: "POST" });

// Organizations (plan 22.2): branding for everyone, settings for admins.
export const getBranding = () => request<Branding>("/organization");

/** The logo as an object URL (the endpoint needs auth, so <img src> can't fetch it). */
export async function organizationLogoUrl(): Promise<string> {
  const response = await rawRequest("/organization/logo");
  return URL.createObjectURL(await response.blob());
}

export const adminGetOrganization = () => request<OrganizationSettings>("/admin/organization");

export const adminUpdateOrganization = (body: OrganizationUpdate) =>
  request<OrganizationSettings>("/admin/organization", { method: "PATCH", json: body });

export function adminUploadLogo(file: File): Promise<Branding> {
  const form = new FormData();
  form.append("file", file, file.name);
  return request<Branding>("/admin/organization/logo", { method: "PUT", body: form });
}

export const adminDeleteLogo = () => request<void>("/admin/organization/logo", { method: "DELETE" });

// --- Settings (plan 14.13) -------------------------------------------------------

type ProfileOut = { display_name: string; has_photo: boolean; photo_version: string | null };

export const saveProfile = (display_name: string) =>
  request<ProfileOut>("/me/profile", { method: "PUT", json: { display_name } });

/** My photo as an object URL; `version` makes each new photo a new address (no stale copy). */
export async function myPhotoUrl(version?: string | null): Promise<string> {
  const response = await rawRequest(version ? `/me/photo?v=${encodeURIComponent(version)}` : "/me/photo");
  return URL.createObjectURL(await response.blob());
}

/** The server's route is PUT /me/photo (14.16: the app used to POST and got 405). */
export function uploadMyPhoto(file: File) {
  const form = new FormData();
  form.append("file", file);
  return upload<ProfileOut>("/me/photo", form, () => undefined, "PUT");
}

export const deleteMyPhoto = () => request<void>("/me/photo", { method: "DELETE" });

export const listMySessions = () => request<SessionInfo[]>("/me/sessions");

export const signOutSession = (id: string) => request<void>(`/me/sessions/${id}/sign-out`, { method: "POST" });

export const signOutEverywhere = () => request<void>("/me/sessions/sign-out-all", { method: "POST" });

export const listMyShares = () => request<MeetingShares[]>("/me/shares");

/** Downloads my data as a JSON file (Settings > Privacy and data). */
export async function downloadMyData(): Promise<{ url: string; filename: string }> {
  const response = await rawRequest("/me/export");
  const disposition = response.headers.get("content-disposition") ?? "";
  const filename = /filename="([^"]+)"/.exec(disposition)?.[1] ?? "smriti-my-data.json";
  return { url: URL.createObjectURL(await response.blob()), filename };
}

export const sendFeedback = (message: string, page?: string) =>
  request<{ admins: number }>("/feedback", { method: "POST", json: { message, page } });

export const adminProviderSettings = () => request<ConfigValue[]>("/admin/settings/providers");

export const getAbout = () => request<AboutInfo>("/about");

export const adminListGlossary = () => request<GlossaryTerm[]>("/admin/glossary");

export const adminAddGlossary = (body: { term: string; aliases: string[]; expansion: string }) =>
  request<GlossaryTerm>("/admin/glossary", { method: "POST", json: body });

export const adminDeleteGlossary = (id: string) => request<void>(`/admin/glossary/${id}`, { method: "DELETE" });

export const adminListPeople = () => request<DirectoryPerson[]>("/admin/people");

export const adminAddPerson = (body: { name: string; aliases: string[]; role?: string | null; team?: string | null }) =>
  request<DirectoryPerson>("/admin/people", { method: "POST", json: body });

export const adminDeletePerson = (id: string) => request<void>(`/admin/people/${id}`, { method: "DELETE" });

export const adminListServiceTokens = () => request<ServiceTokenInfo[]>("/admin/service-tokens");

export const adminRevokeServiceToken = (id: string) =>
  request<ServiceTokenInfo>(`/admin/service-tokens/${id}/revoke`, { method: "POST" });

// Run again (10.62): transcribe again with a chosen model, compare versions, choose one.
export interface RunModelOption extends Omit<TranscriptionModel, "down_since"> {
  expected_seconds: number | null;
}

export interface RunOptions {
  kind: "transcribe";
  models: RunModelOption[];
  downstream: string[];
  audio_seconds: number | null;
  blocked: string | null;
}

export interface TranscriptVersion {
  raw_id: string;
  transcript_id: string;
  kind: string;
  provider: string | null;
  model_label: string;
  model: string | null;
  created_at: string;
  fallback_reason: string | null;
  lines: number;
  speakers: number;
  corrections: number;
  has_summary: boolean;
  current: boolean;
  state: "ready" | "preparing";
  run_id: string | null;
  requested_by: string | null;
  requested_at: string | null;
}

export interface PendingRun {
  run_id: string;
  provider: string;
  model_label: string;
  requested_by: string | null;
  requested_at: string;
  state: "queued" | "running" | "waiting" | "failed" | "cancelled";
  error: string | null;
}

export interface CompareLine {
  segment_id: string;
  source: string | null;
  start_ms: number;
  end_ms: number;
  speaker: string | null;
  text: string;
}

export interface CompareRow {
  start_ms: number;
  end_ms: number;
  a: CompareLine[];
  b: CompareLine[];
  similarity: number;
}

export interface Comparison {
  a: string;
  b: string;
  rows: CompareRow[];
  differing: number;
  similarity: number;
}

export interface CarryItem {
  segment_id: string;
  start_ms: number;
  end_ms: number;
  source: string | null;
  corrected: string;
  target_segment_id: string | null;
  target_text: string | null;
  reason: string | null;
}

export const runOptions = (id: string) => request<RunOptions>(`/conversations/${id}/runs/options`);

export const requestRun = (id: string, model: string) =>
  request<{ run_id: string; job_id: string | null; model: string }>(`/conversations/${id}/runs`, {
    method: "POST",
    json: { kind: "transcribe", model },
  });

export const transcriptVersions = (id: string) =>
  request<{ versions: TranscriptVersion[]; pending: PendingRun[] }>(`/conversations/${id}/transcript-versions`);

export const compareVersions = (id: string, a: string, b: string) =>
  request<Comparison>(
    `/conversations/${id}/transcript-versions/compare?a=${encodeURIComponent(a)}&b=${encodeURIComponent(b)}`,
  );

export const carryOver = (id: string, transcriptId: string) =>
  request<CarryItem[]>(`/conversations/${id}/transcript-versions/${transcriptId}/carry-over`);

export const chooseVersion = (id: string, transcriptId: string, carry: string[]) =>
  request<{ transcript_id: string; carried: number; action_points_kept: boolean }>(
    `/conversations/${id}/transcript-versions/${transcriptId}/choose`,
    { method: "POST", json: { carry } },
  );
/** Smriti Assistant (11.7): send a message (answered in the background; poll it). */
export const sendAssistantMessage = (body: { text: string; page?: string | null; thread_id?: string | null }) =>
  request<AssistantMessage>("/assistant/messages", { method: "POST", json: body });

export const getAssistantMessage = (id: string) => request<AssistantMessage>(`/assistant/messages/${id}`);

export const listAssistantMessages = (threadId: string) =>
  request<AssistantMessage[]>(`/assistant/messages?thread_id=${encodeURIComponent(threadId)}`);

// --- Voice commands (plans 18.9-18.13): audio to Smriti's on-prem recognizer only ---------

export const getVoiceCommandStatus = () => request<VoiceCommandStatus>("/voice/status");

export async function sendVoiceCommand(
  wav: Blob,
  expect: string,
  recording = false,
  signal?: AbortSignal,
): Promise<VoiceCommand> {
  const r = await rawRequest("/voice/commands", {
    method: "POST",
    body: wav,
    headers: { "Content-Type": "audio/wav" },
    query: { expect, recording: recording ? "true" : "false" },
    signal,
  });
  return (await r.json()) as VoiceCommand;
}

/** The voice dialogue's own changes (start or stop a recording): a confirmation card. */
export const proposeVoiceAction = (tool: "start_recording" | "stop_recording", args: Record<string, unknown>) =>
  request<import("./types").AssistantAction>("/voice/actions", {
    method: "POST",
    json: { tool, arguments: args },
  });

// Daily meeting e-mail (plan 18.6): my recipient list, each meeting's yes / no, and
// how tonight's meetings are grouped into e-mails.
export const listEmailRecipients = () => request<EmailRecipient[]>("/me/email-recipients");

export const addEmailRecipient = (address: string, name?: string) =>
  request<EmailRecipient>("/me/email-recipients", { method: "POST", json: { address, name: name || null } });

export const updateEmailRecipient = (id: string, change: { name?: string; active?: boolean }) =>
  request<EmailRecipient>(`/me/email-recipients/${id}`, { method: "PATCH", json: change });

export const removeEmailRecipient = (id: string) =>
  request<void>(`/me/email-recipients/${id}`, { method: "DELETE" });

export const getMeetingEmails = () => request<MeetingEmailOverview>("/me/meeting-emails");

export const setMeetingEmailGrouping = (groups: string[][]) =>
  request<MeetingEmailOverview>("/me/meeting-emails/grouping", { method: "PUT", json: { groups } });

export const getConversationEmail = (cid: string) =>
  request<ConversationEmail>(`/conversations/${cid}/email`);

export const decideConversationEmail = (cid: string, send: boolean, recipientIds?: string[]) =>
  request<ConversationEmail>(`/conversations/${cid}/email`, {
    method: "PUT",
    json: recipientIds ? { send, recipient_ids: recipientIds } : { send },
  });

// Summarize again (10.67): a new summary with the current prompt; edited items are kept.
export const summarizeAgain = (cid: string) =>
  request<{ queued: number; busy: number }>(`/conversations/${cid}/summary/again`, { method: "POST" });

export const summarizeRecentAgain = (days = 14) =>
  request<{ queued: number; busy: number }>("/me/summaries/again", { method: "POST", json: { days } });
