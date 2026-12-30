import {
  ArrowLeft,
  AudioLines,
  CheckCircle2,
  CircleSlash,
  CircleStop,
  FileText,
  Gauge,
  Handshake,
  Download,
  Info,
  ListChecks,
  Loader2,
  MessageCircleQuestion,
  MonitorSpeaker,
  Sparkles,
  Users,
} from "lucide-react";
import { lazy, type ReactNode, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";

import * as api from "../api/endpoints";
import { getMeetingMetrics } from "../api/metrics";
import { getSpeakerVersions, matchingName, requestSpeakerVersion } from "../api/speakerVersions";
import type { Segment, SpeakerEditorView, StageName, SummaryItem, TrackSource, TranscriptView } from "../api/types";
import { useUser } from "../auth/AuthContext";
import { FallbackBanner } from "../components/FallbackBanner";
import { RecordingGapsNote } from "../components/RecordingGapsNote";
import { SimpleSeparationNote } from "../components/SimpleSeparationNote";
import { PipelineProblems } from "../components/PipelineProblems";
import { PipelineStepper } from "../components/PipelineStepper";
import { EditSpeakersButton, SPEAKERS_CARD_ID } from "../components/EditSpeakersButton";
import { countOf, SummaryPanel, type SummaryTab } from "../components/SummaryPanel";
import { TrackPlayer } from "../components/TrackPlayer";
import { Transcript } from "../components/Transcript";
import { ScriptViewToggle } from "../components/ScriptViewToggle";
import { Freshness } from "../components/Freshness";
import { ContinueRecording } from "../components/ContinueRecording";
import { RunAgainButton, TranscriptVersions } from "../components/RunAgain";
import { UploadPanel } from "../components/UploadPanel";
import { Empty, ErrorAlert, Loading, StatusPill } from "../components/ui";
import { formatDateTime } from "../lib/format";
import { displayStatus, hasText, MEETING_LABEL, pipelineStatus, PROVIDER_LABEL, shouldPoll, stageOf } from "../lib/status";
import { useAsync, useInterval } from "../lib/useAsync";
import { usePageTitle } from "../lib/title";
import { toast, toastError } from "../lib/toast";
import { SpeakerVersionStatus } from "../components/SpeakerVersionStatus";
import { ActionsArt, QuietArt } from "../components/Art";
import { ProcessingTimeline } from "../components/ProcessingTimeline";
import { takeConversation } from "../lib/prefetch";

// Only a meeting still waiting for audio needs the recorder (and its voice parts).
const MeetingRecorder = lazy(() => import("../components/MeetingRecorder").then((m) => ({ default: m.MeetingRecorder })));
// Only on the Metrics and Summary tabs: kept out of the first load (14.21 budget).
const MeetingMetricsView = lazy(() => import("../components/MeetingMetrics").then((m) => ({ default: m.MeetingMetricsView })));
const SummarizeAgainButton = lazy(() => import("../components/SummarizeAgain").then((m) => ({ default: m.SummarizeAgainButton })));
const MeetingDownloads = lazy(() => import("../components/MeetingDownloads").then((m) => ({ default: m.MeetingDownloads })));
// Other tabs and the cards below the transcript: after the first view (14.21 budget).
const ConfirmSpeakers = lazy(() => import("../components/ConfirmSpeakers").then((m) => ({ default: m.ConfirmSpeakers })));
const SpeakerEditor = lazy(() => import("../components/SpeakerEditor").then((m) => ({ default: m.SpeakerEditor })));
const SpeakerVersionPanel = lazy(() => import("../components/SpeakerVersionPanel").then((m) => ({ default: m.SpeakerVersionPanel })));
const AttendeesPanel = lazy(() => import("../components/AttendeesPanel").then((m) => ({ default: m.AttendeesPanel })));
const MeetingActionPoints = lazy(() => import("../components/MeetingActionPoints").then((m) => ({ default: m.MeetingActionPoints })));
const SharePanel = lazy(() => import("../components/SharePanel").then((m) => ({ default: m.SharePanel })));
const DeleteMeetingPanel = lazy(() => import("../components/DeleteMeetingPanel").then((m) => ({ default: m.DeleteMeetingPanel })));
// 18.6: only the owner sees it, on the Summary tab: kept out of the first load.
const MeetingEmailCard = lazy(() => import("../components/MeetingEmails").then((m) => ({ default: m.MeetingEmailCard })));

/** `?speakers=new` opens the new speaker version (the link sent when it is ready). */
function searchParamsView(): "current" | "new" {
  return new URLSearchParams(window.location.search).get("speakers") === "new" ? "new" : "current";
}

export function ConversationPage() {
  const { id = "" } = useParams();
  const [params, setParams] = useSearchParams();
  const user = useUser();

  const conversation = useAsync(() => takeConversation(id), [id]);
  usePageTitle("Meeting", conversation.data?.title);
  const tracks = useAsync(() => api.listTracks(id), [id]);
  // Script views (10.29): Roman by default, my last choice for this meeting remembered.
  const scripts = useAsync(() => api.getScripts(id), [id]);
  const [picked, setPicked] = useState<TranscriptView>();
  const view: TranscriptView = picked ?? scripts.data?.choice ?? "roman";
  const segments = useAsync(() => api.listSegments(id, view), [id, view]);
  const uiSettings = useAsync(() => api.getUiSettings(), []);
  const summary = useAsync(() => api.getSummary(id), [id]);
  const jobs = useAsync(() => api.getStatus(id), [id]);
  const actionPoints = useAsync(() => api.listActionPoints({ conversation_id: id }), [id]);
  // Who each speaker is, and the attendees (plans 10.11-10.14).
  const speakerEditor = useAsync(() => api.getSpeakerEditor(id), [id]);
  const [speakerEdits, setSpeakerEdits] = useState<SpeakerEditorView>();
  const speakers = speakerEdits ?? speakerEditor.data;

  const c = conversation.data;
  const status = c ? pipelineStatus(c) : undefined;

  const [downloadsOpen, setDownloadsOpen] = useState(false);
  // Run again (10.62): bumped when a run is asked for, so the versions list reloads.
  const [runsKey, setRunsKey] = useState(0);
  // Tabs fade in only when switched: on the first load a fade starts the page invisible
  // and delays its first content (the 2.5 s first-load budget, 14.19).
  const [tabChanged, setTabChanged] = useState(false);
  const reloadAll = useCallback(async () => {
    setSpeakerEdits(undefined);
    await Promise.all([
      conversation.reload(), tracks.reload(), segments.reload(), summary.reload(), jobs.reload(), speakerEditor.reload(),
      actionPoints.reload(),
    ]);
  }, [conversation, tracks, segments, summary, jobs, speakerEditor, actionPoints]);

  const retry = useCallback(
    async (stage: StageName, providers?: string[]) => {
      await api.retryStage(id, stage, providers);
      toast("Queued again.");
      await reloadAll();
    },
    [id, reloadAll],
  );
  const [stopping, setStopping] = useState(false);
  const [stopError, setStopError] = useState<Error>();
  const stop = useCallback(async () => {
    setStopping(true);
    setStopError(undefined);
    try {
      await api.cancelPipeline(id);
      toast("Processing stopped. Finished steps are kept.");
      await reloadAll();
    } catch (err) {
      setStopError(err as Error);
      toastError(err, "Couldn't stop processing");
    } finally {
      setStopping(false);
    }
  }, [id, reloadAll]);

  // A citation: show and flash the cited line (scroll again if it is already focused).
  const showSegment = useCallback(
    (segmentId: string) => {
      setParams((prev) => {
        const next = new URLSearchParams(prev);
        next.set("seg", segmentId);
        next.delete("tab"); // citations jump back into the transcript (14.9)
        return next;
      }, { replace: true });
      document.getElementById(`seg-${segmentId}`)?.scrollIntoView({ behavior: "smooth", block: "center" });
    },
    [setParams],
  );

  // Check back only while the worker has a stage waiting or running: a finished,
  // failed or stalled pipeline won't change on its own, so polling stops.
  const running = shouldPoll(jobs.data);
  useInterval(() => void reloadAll(), 5000, running);
  const translating = scripts.data?.translation === "waiting" || scripts.data?.translation === "running";
  useInterval(() => void scripts.reload(), 5000, translating);
  // 10.58: a new speaker version beside the current one (polled while it is made).
  const speakerVersions = useAsync(() => getSpeakerVersions(id), [id]);
  const newestVersion = speakerVersions.data?.[0];
  // 10.59: several new versions (another way of matching): pick one, newest first.
  const [versionId, setVersionId] = useState<string | null>(null);
  const shownVersion = speakerVersions.data?.find((v) => v.id === versionId) ?? newestVersion;
  const versionBusy = !!newestVersion && newestVersion.status !== "ready" && newestVersion.status !== "failed";
  useInterval(() => void speakerVersions.reload(), 15000, versionBusy);
  const [speakerView, setSpeakerView] = useState<"current" | "new">(searchParamsView());
  const wasTranslating = useRef(false);
  useEffect(() => {
    // The translation just finished: show it.
    if (wasTranslating.current && !translating && scripts.data?.translation === "ready") setPicked("english");
    wasTranslating.current = translating;
  }, [translating, scripts.data?.translation]);
  const chooseView = useCallback((v: TranscriptView) => {
    setPicked(v);
    // Remembering the choice is a convenience: a failure only means it isn't kept.
    void api.chooseScript(id, v).catch((err) => toastError(err, "Couldn't remember this view"));
  }, [id]);
  const failed = (stage: StageName) => stageOf(jobs.data, stage)?.state === "failed";

  const player = useTrackAudio(id);
  const { playAt } = player;
  const activeId = useMemo(() => {
    if (!player.position) return undefined;
    const { source, ms } = player.position;
    return segments.data?.find((s) => s.source === source && s.start_ms <= ms && ms < s.end_ms)?.id;
  }, [player.position, segments.data]);

  // A Sources line: show it and play the recording from that moment.
  const jumpTo = useCallback(
    (line: { segment_id: string; source: TrackSource | null; start_ms: number }) => {
      showSegment(line.segment_id);
      void playAt(line.source ?? "mic", line.start_ms);
    },
    [showSegment, playAt],
  );

  // Arrived from a Sources link elsewhere (?seg=…&play=1): start at that line once.
  const segParam = params.get("seg");
  const wantsPlay = params.get("play") === "1";
  useEffect(() => {
    if (!wantsPlay || !segParam || !segments.data) return;
    const line = segments.data.find((s) => s.id === segParam);
    setParams((prev) => {
      const next = new URLSearchParams(prev);
      next.delete("play");
      return next;
    }, { replace: true });
    if (line) jumpTo({ segment_id: line.id, source: line.source, start_ms: line.start_ms });
  }, [wantsPlay, segParam, segments.data, jumpTo, setParams]);

  if (conversation.error) {
    return (
      <>
        <BackLink />
        <ErrorAlert error={conversation.error} />
      </>
    );
  }
  if (!c) return <Loading label="Opening meeting" />;

  const canEdit = c.my_access === "owner" || c.my_access === "editor";
  const isOwner = c.owner_id === user.id;
  const ownerName = isOwner ? user.display_name || user.username : "the person who recorded";
  const speakerNames = Object.fromEntries(
    (speakers?.speakers ?? []).map((s) => [s.label, s.state === "me" ? ownerName : s.name ?? undefined]),
  );
  const onSpeakers = (next: SpeakerEditorView) => {
    setSpeakerEdits(next);
    void segments.reload();
  };
  const hasSpeakers = !!speakers?.has_transcript;
  const textReady = !!status && hasText(status);
  const points = actionPoints.data ?? [];
  const summaryActionItems = countOf(summary.data, "action_item");
  // The tabs this person may see (14.9): the transcript first; Speakers and Metrics
  // only where they apply.
  const tabs: { key: MeetingTab; label: string; icon: ReactNode; count?: number }[] = textReady
    ? [
        { key: "transcript", label: "Transcript", icon: <FileText size={16} /> },
        { key: "point", label: "Summary", icon: <Sparkles size={16} />, count: countOf(summary.data, "point") },
        { key: "decision", label: "Decisions", icon: <CheckCircle2 size={16} />, count: countOf(summary.data, "decision") },
        { key: "commitment", label: "Commitments", icon: <Handshake size={16} />, count: countOf(summary.data, "commitment") },
        { key: "actions", label: "Action points", icon: <ListChecks size={16} />, count: points.length || summaryActionItems },
        ...(hasSpeakers ? [{ key: "speakers" as const, label: "Speakers", icon: <Users size={16} />, count: speakers?.speakers.length }] : []),
        ...(isOwner ? [{ key: "metrics" as const, label: "Metrics", icon: <Gauge size={16} /> }] : []),
      ]
    : isOwner
      ? [{ key: "transcript", label: "Recording", icon: <AudioLines size={16} /> }, { key: "metrics", label: "Metrics", icon: <Gauge size={16} /> }]
      : [];
  const asked = params.get("tab") as MeetingTab | null;
  const tab: MeetingTab = asked && tabs.some((t) => t.key === asked) ? asked : "transcript";
  const setTab = (next: MeetingTab) => {
    setTabChanged(true);
    setParams(
      (prev) => {
        const out = new URLSearchParams(prev);
        if (next === "transcript") out.delete("tab");
        else out.set("tab", next);
        return out;
      },
      { replace: true },
    );
  };
  const online = c.meeting_type === "online";
  const trackList = tracks.data ?? [];
  const summaryProps = {
    summary: summary.data,
    segments: segments.data ?? [],
    // An earlier part's empty summary is not the answer while the rest is processed (12.11).
    pending: running && (status === "summarizing" || summary.data?.items.length === 0),
    failed: !summary.data && failed("summarize"),
    onCite: showSegment,
    onJump: jumpTo,
    conversationId: c.id,
    onEditItem: canEdit ? async (item: SummaryItem, text: string) => {
      await api.editSummaryItem(c.id, item.id, text);
      toast("Summary item saved.");
      await summary.reload();
    } : undefined,
  };

  return (
    <>
      <BackLink />
      <header className="meeting-head">
        <div className="meeting-title-row">
          <span className="meeting-icon" aria-hidden>{online ? <MonitorSpeaker size={20} /> : <Users size={20} />}</span>
          <h1 className="page-title meeting-title">{c.title}</h1>
        </div>
        <div className="meeting-meta">
          {status && <StatusPill status={displayStatus(status, jobs.data?.state)} />}
          <span>{MEETING_LABEL[c.meeting_type]}</span>
          <span aria-hidden>·</span>
          <span>{formatDateTime(c.created_at)}</span>
          {c.owner_id !== user.id && <span className="pill pill-violet">Shared with you · {c.my_access}</span>}
          {c.transcribed_with && (
            <span className={`pill ${c.transcription_fallback ? "pill-sun" : ""}`} title="The model that made the current transcript">
              Transcript: {PROVIDER_LABEL[c.transcribed_with] ?? c.transcribed_with}
              {c.transcription_fallback ? " (fallback)" : ""}
            </span>
          )}
          <span className="spacer" />
          {/* 10.62: transcribe again with a chosen model, as a new version. */}
          {canEdit && textReady && c.recording_completed_at && (
            <RunAgainButton conversationId={c.id} onQueued={() => setRunsKey((k) => k + 1)} />
          )}
          {/* 14.22: download and share, for anyone who can open the meeting. */}
          <button type="button" className="btn btn-sm" onClick={() => setDownloadsOpen(true)}>
            <Download size={15} /> Download & share
          </button>
          {textReady && (
            <Link className="btn btn-sm" to={`/ask?conversation=${c.id}`}>
              <MessageCircleQuestion size={15} /> Ask about this meeting
            </Link>
          )}
        </div>
        {downloadsOpen && (
          <Suspense fallback={null}>
            <MeetingDownloads conversationId={c.id} onClose={() => setDownloadsOpen(false)} />
          </Suspense>
        )}
        {/* Secondary information, one tap away (14.9). */}
        <details className="meeting-details">
          <summary>
            <Info size={15} /> Details
          </summary>
          <div className="meeting-details-body">
            <PipelineStepper conversation={c} trackCount={trackList.length} jobs={jobs.data} />
            <div className="meeting-meta">
              <Freshness at={c.processed_at} />
            </div>
            {running && (c.owner_id === user.id || user.role === "admin") && (
              <div className="row" style={{ gap: 12, flexWrap: "wrap" }}>
                <button className="btn btn-sm" type="button" onClick={() => void stop()} disabled={stopping}>
                  {stopping ? <Loader2 size={14} className="spin" /> : <CircleStop size={14} />} Stop processing
                </button>
                <span className="faint" style={{ fontSize: 13 }}>
                  Stops what is running within seconds; what is done so far is kept, and you can start it again later.
                </span>
              </div>
            )}
          </div>
        </details>
        {/* 10.61: a fallback is never hidden behind Details. */}
        <FallbackBanner
          conversation={c}
          canRetranscribe={
            (c.owner_id === user.id || user.role === "admin") &&
            (uiSettings.data?.cloud_providers ?? []).includes("sarvam")
          }
          onQueued={() => void reloadAll()}
        />
      </header>

      <div className="stack" style={{ gap: 16 }}>
        <ErrorAlert error={jobs.error ?? stopError} />
        <RecordingGapsNote conversation={c} isOwner={isOwner} onChange={reloadAll} />
        <SimpleSeparationNote conversation={c} />
        <PipelineProblems status={jobs.data} canRetry={canEdit} onRetry={retry} onChanged={() => void reloadAll()} />
        {status !== "awaiting_audio" && jobs.data?.state === "idle" && status !== "summarized" && (
          <Empty icon={<CircleSlash size={30} />} tone="orb-sun" title="Processing isn't running">
            Nothing is queued for this meeting and nothing failed, so it won't finish on its own. An admin
            can queue it again from the worker (backfill).
          </Empty>
        )}
      </div>

      {running && jobs.data && <ProcessingTimeline status={jobs.data} />}

      {tabs.length > 1 && <MeetingTabs tabs={tabs} current={tab} onChange={setTab} />}

      <div className="detail">
        <div className={tabChanged ? "stack tab-enter" : "stack"} key={tab} style={{ gap: 20, minWidth: 0 }}>
          {tab === "transcript" && (
            <>
              {status !== "awaiting_audio" && (
                <ContinueRecording conversation={c} tracks={trackList} isOwner={isOwner} canEdit={canEdit} onChange={reloadAll} />
              )}
              {status === "awaiting_audio" &&
                (canEdit ? (
                  <>
                    {trackList.length === 0 && (
                      <Suspense fallback={<Loading label="Loading the recorder" />}>
                        <MeetingRecorder conversation={c} onDone={reloadAll} />
                      </Suspense>
                    )}
                    <UploadPanel conversation={c} tracks={trackList} onChange={reloadAll} />
                  </>
                ) : (
                  <Empty art={<QuietArt />} title="Waiting for audio">
                    The meeting's audio hasn't been uploaded yet.
                  </Empty>
                ))}
              {status === "transcribing" && running && (
                <Empty icon={<Loader2 size={30} className="spin" />} tone="orb-sky" title="Transcribing…">
                  The worker is turning the audio into text. This page updates by itself when it's done.
                </Empty>
              )}
              {textReady && (
                <section className="card" aria-label="Transcript">
                  <div className="tab-toolbar">
                    <ScriptViewToggle view={view} scripts={scripts.data} onChoose={chooseView}
                                      onTranslate={async () => {
                                        try {
                                          await api.requestTranslation(id);
                                          toast("Translating to English. It appears here when ready.");
                                          await scripts.reload();
                                        } catch (err) {
                                          toastError(err, "Couldn't start the translation");
                                        }
                                      }} />
                    <span className="spacer" />
                    <EditSpeakersButton canEdit={canEdit} hasSpeakers={hasSpeakers && (speakers?.speakers.length ?? 0) > 0}
                                        onOpen={() => setTab("speakers")} />
                  </div>
                  {status === "finding_speakers" && running && (
                    <p className="faint" style={{ margin: "0 0 12px", fontSize: 13 }}>
                      <Loader2 size={13} className="spin" style={{ verticalAlign: "-2px" }} /> Finding who spoke when.
                      Speaker labels appear here when that's done.
                    </p>
                  )}
                  <ErrorAlert error={segments.error ?? player.error} />
                  {segments.data?.length ? (
                    <>
                      <p className="faint tab-hint">{segments.data.length} lines · tap a line to play it</p>
                      <Transcript
                        segments={segments.data}
                        activeId={activeId}
                        focusId={params.get("seg")}
                        onPlay={(s: Segment) => void player.playAt(s.source ?? "mic", s.start_ms)}
                        lowConfidenceThreshold={uiSettings.data?.low_confidence_threshold}
                        canEdit={canEdit}
                        loadEditable={async (s) => (await api.getEditableLine(c.id, s.id)).text}
                        onCorrect={async (s, text) => {
                          await api.correctLine(c.id, s.id, text);
                          toast("Line corrected.");
                          await segments.reload();
                        }}
                        speakerNames={speakerNames}
                        speakerChoices={canEdit && speakers ? speakers.speakers.filter((x) => x.state !== "me").map((x) => ({ label: x.label, source: x.source })) : undefined}
                        onMoveSpeaker={async (s, to) => onSpeakers(await api.moveLine(c.id, s.id, to))}
                      />
                    </>
                  ) : segments.data && jobs.data && jobs.data.state !== "succeeded" && jobs.data.state !== "idle" ? (
                    // 12.11: an earlier part may be empty while the rest is processed.
                    <Empty icon={<Loader2 size={30} className={running ? "spin" : undefined} />} tone="orb-sky"
                           title={running ? "Still being processed" : "Processing didn't finish"}>
                      {running
                        ? "The transcript appears here when it's ready. Please don't stop it: every new start begins this step again."
                        : "The recording is safe. Start the step again above to see the transcript."}
                    </Empty>
                  ) : segments.data ? (
                    <Empty art={<QuietArt />} title="No speech found">
                      The recognizer didn't find any speech in this recording.
                    </Empty>
                  ) : (
                    <Loading label="Loading the transcript" />
                  )}
                </section>
              )}
            </>
          )}

          {(tab === "point" || tab === "decision" || tab === "commitment") && (
            <section className="card">
              <ErrorAlert error={summary.error} />
              <SummaryPanel kind={tab} {...summaryProps} />
            </section>
          )}
          {tab === "point" && canEdit && summary.data && (
            <Suspense fallback={null}>
              <SummarizeAgainButton conversationId={c.id} outdated={!!summary.data.outdated}
                                    onQueued={() => void jobs.reload()} />
            </Suspense>
          )}
          {tab === "point" && isOwner && summary.data && (
            <div style={{ marginTop: 16 }}>
              <Suspense fallback={null}>
                <MeetingEmailCard conversationId={c.id} />
              </Suspense>
            </div>
          )}

          {tab === "actions" && (
            <section className="card">
              <ErrorAlert error={actionPoints.error} />
              {points.length > 0 ? (
                <Suspense fallback={<Loading label="Loading action points" />}>
                  <MeetingActionPoints conversationId={c.id} />
                </Suspense>
              ) : summaryActionItems > 0 ? (
                <SummaryPanel kind="action_item" {...summaryProps} />
              ) : actionPoints.data ? (
                <Empty art={<ActionsArt />} title="No action points">
                  Nothing in this meeting was found to be a task for someone.
                </Empty>
              ) : (
                <Loading label="Loading action points" />
              )}
            </section>
          )}

          {tab === "speakers" && speakers && (
            <Suspense fallback={<Loading label="Loading speakers" />}>
              <section className="card" aria-label="Speakers" id={SPEAKERS_CARD_ID} tabIndex={-1}>
                <ErrorAlert error={speakerEditor.error} />
                {canEdit && (
                  <div className="row wrap label-entry">
                    <span className="muted">Check who spoke each line, any number of speakers, and score Smriti on it.</span>
                    <div className="spacer" />
                    <Link className="btn btn-sm" to={`/conversations/${c.id}/label`}>
                      Label speakers line by line
                    </Link>
                  </div>
                )}
                {newestVersion && (
                  <SpeakerVersionStatus version={newestVersion} showing={speakerView === "new"}
                                        onShow={() => { setVersionId(null); setSpeakerView("new"); }}
                                        onRetry={canEdit ? () => void requestSpeakerVersion(id).then(() => speakerVersions.reload()).catch((err) => toastError(err)) : undefined} />
                )}
                {newestVersion && (
                  <div className="sv-switch" role="tablist" aria-label="Speaker version">
                    <button role="tab" aria-selected={speakerView === "current"} className={`btn btn-sm${speakerView === "current" ? " btn-primary" : ""}`}
                            onClick={() => setSpeakerView("current")}>
                      Current
                    </button>
                    <button role="tab" aria-selected={speakerView === "new"} className={`btn btn-sm${speakerView === "new" ? " btn-primary" : ""}`}
                            onClick={() => setSpeakerView("new")}>
                      New{newestVersion.status !== "ready" && newestVersion.status !== "failed" ? " – working" : ""}
                    </button>
                  </div>
                )}
                {newestVersion && speakerView === "new" && (speakerVersions.data?.length ?? 0) > 1 && (
                  <label className="field sv-pick">
                    <span>Version</span>
                    <select value={shownVersion?.id} onChange={(e) => setVersionId(e.target.value)}>
                      {speakerVersions.data?.map((v) => (
                        <option key={v.id} value={v.id}>
                          {formatDateTime(v.created_at)} · {matchingName(v)}
                        </option>
                      ))}
                    </select>
                  </label>
                )}
                {shownVersion && speakerView === "new" ? (
                  <SpeakerVersionPanel conversationId={c.id} version={shownVersion} canPlay={canEdit} />
                ) : (
                  <>
                  {canEdit && <ConfirmSpeakers conversationId={c.id} view={speakers} onChange={onSpeakers} onReidentify={() => void reloadAll()} />}
                  <SpeakerEditor conversationId={c.id} view={speakers} canEdit={canEdit} onChange={onSpeakers} ownerName={ownerName}
                                 lines={segments.data ?? []} onReidentify={() => void reloadAll()} />
                  </>
                )}
              </section>
              <AttendeesPanel conversationId={c.id} attendees={speakers.attendees} canEdit={canEdit}
                              onChange={(attendees) => setSpeakerEdits({ ...speakers, attendees })} />
            </Suspense>
          )}

          {tab === "metrics" && isOwner && <OwnerMetrics conversationId={c.id} />}
        </div>

        <aside className="detail-side">
          {canEdit && textReady && (
            <TranscriptVersions conversationId={c.id} refreshKey={runsKey} onChosen={() => void reloadAll()} />
          )}
          {trackList.length > 0 && (
            <section className="card">
              <h2 className="card-title">
                <AudioLines size={19} /> Audio
              </h2>
              <div className="stack" style={{ gap: 12 }}>
                {/* One player per track: a recording continued later plays as one timeline. */}
                {trackList.filter((t) => (t.part ?? 0) === 0).map((track) => (
                  <TrackPlayer
                    key={track.id}
                    track={track}
                    url={player.urls[track.source]}
                    loading={player.loading === track.source}
                    onLoad={() => void player.load(track.source)}
                    audioRef={player.ref(track.source)}
                    audio={player.elements[track.source] ?? null}
                  />
                ))}
              </div>
            </section>
          )}
          <Suspense fallback={null}>
            {speakers && tab !== "speakers" && (
              <AttendeesPanel conversationId={c.id} attendees={speakers.attendees} canEdit={canEdit}
                              onChange={(attendees) => setSpeakerEdits({ ...speakers, attendees })} />
            )}
            {c.owner_id === user.id && <SharePanel conversationId={c.id} ownerId={c.owner_id} />}
            {c.owner_id === user.id && <DeleteMeetingPanel conversationId={c.id} title={c.title} />}
          </Suspense>
        </aside>
      </div>
    </>
  );
}

type MeetingTab = "transcript" | SummaryTab | "actions" | "speakers" | "metrics";

/** The meeting page's views (14.9), as an ARIA tab list: arrow keys move between tabs. */
function MeetingTabs({
  tabs, current, onChange,
}: {
  tabs: { key: MeetingTab; label: string; icon: ReactNode; count?: number }[];
  current: MeetingTab;
  onChange: (tab: MeetingTab) => void;
}) {
  const refs = useRef<Partial<Record<MeetingTab, HTMLButtonElement | null>>>({});
  const move = (delta: number) => {
    const i = tabs.findIndex((t) => t.key === current);
    const next = tabs[(i + delta + tabs.length) % tabs.length].key;
    onChange(next);
    refs.current[next]?.focus();
  };
  return (
    <div
      className="meeting-tabs"
      role="tablist"
      aria-label="Meeting views"
      onKeyDown={(e) => {
        if (e.key === "ArrowRight") { e.preventDefault(); move(1); }
        if (e.key === "ArrowLeft") { e.preventDefault(); move(-1); }
      }}
    >
      {tabs.map((t) => (
        <button
          key={t.key}
          ref={(el) => { refs.current[t.key] = el; }}
          type="button"
          role="tab"
          aria-selected={current === t.key}
          tabIndex={current === t.key ? 0 : -1}
          className={`meeting-tab${current === t.key ? " active" : ""}`}
          onClick={() => onChange(t.key)}
        >
          {t.icon}
          <span>{t.label}</span>
          {t.count !== undefined && <span className="tab-count" aria-label={`${t.count} items`}>{t.count}</span>}
        </button>
      ))}
    </div>
  );
}

/** The owner's view of the meeting's numbers (plan 16.7): speed, cost, AI calls,
 *  quality. Numbers only. */
function OwnerMetrics({ conversationId }: { conversationId: string }) {
  const m = useAsync(() => getMeetingMetrics(conversationId), [conversationId]);
  if (m.error) return <ErrorAlert error={m.error} />;
  if (!m.data) return <Loading label="Adding up" />;
  return (
    <Suspense fallback={<Loading label="Adding up" />}>
      <MeetingMetricsView m={m.data} />
    </Suspense>
  );
}

function BackLink() {
  return (
    <Link to="/conversations" className="back-link">
      <ArrowLeft size={17} /> All meetings
    </Link>
  );
}

type Elements = Partial<Record<TrackSource, HTMLAudioElement>>;

/** Loads track audio on demand (it needs auth, so it's fetched as a blob) and
 *  plays a track from a given moment. Only one track plays at a time. */
function useTrackAudio(conversationId: string) {
  const [urls, setUrls] = useState<Partial<Record<TrackSource, string>>>({});
  const [elements, setElements] = useState<Elements>({});
  const [loading, setLoading] = useState<TrackSource | null>(null);
  const [error, setError] = useState<Error>();
  const [position, setPosition] = useState<{ source: TrackSource; ms: number } | null>(null);
  const pending = useRef<{ source: TrackSource; ms: number } | null>(null);
  const urlsRef = useRef(urls);
  urlsRef.current = urls;

  useEffect(() => () => Object.values(urlsRef.current).forEach((u) => u && URL.revokeObjectURL(u)), []);

  const load = useCallback(
    async (source: TrackSource) => {
      if (urlsRef.current[source]) return;
      setLoading(source);
      setError(undefined);
      try {
        const url = await api.trackAudioUrl(conversationId, source);
        setUrls((prev) => ({ ...prev, [source]: url }));
      } catch (err) {
        setError(err as Error);
      } finally {
        setLoading(null);
      }
    },
    [conversationId],
  );

  const elementsRef = useRef<Elements>({});
  const refCallbacks = useRef<Partial<Record<TrackSource, (audio: HTMLAudioElement | null) => void>>>({});

  const start = useCallback((audio: HTMLAudioElement, source: TrackSource, ms: number) => {
    Object.entries(elementsRef.current).forEach(([s, el]) => s !== source && el?.pause());
    audio.currentTime = ms / 1000;
    void audio.play().catch(() => undefined);
  }, []);

  const attach = useCallback(
    (source: TrackSource, audio: HTMLAudioElement | null) => {
      if (elementsRef.current[source] === (audio ?? undefined)) return;
      if (audio) {
        elementsRef.current[source] = audio;
        audio.ontimeupdate = () => setPosition({ source, ms: audio.currentTime * 1000 });
        audio.onplay = () => Object.entries(elementsRef.current).forEach(([s, el]) => s !== source && el?.pause());
        // A play requested before the audio had loaded.
        if (pending.current?.source === source) {
          const { ms } = pending.current;
          pending.current = null;
          audio.addEventListener("loadedmetadata", () => start(audio, source, ms), { once: true });
        }
      } else {
        delete elementsRef.current[source];
      }
      setElements({ ...elementsRef.current });
    },
    [start],
  );

  // One stable callback per track, so React doesn't detach/reattach on every render.
  const ref = useCallback(
    (source: TrackSource) => {
      refCallbacks.current[source] ??= (audio) => attach(source, audio);
      return refCallbacks.current[source];
    },
    [attach],
  );

  const playAt = useCallback(
    async (source: TrackSource, ms: number) => {
      const audio = elementsRef.current[source];
      if (audio) return start(audio, source, ms);
      pending.current = { source, ms };
      await load(source);
    },
    [load, start],
  );

  return { urls, elements, loading, error, position, load, ref, playAt };
}
