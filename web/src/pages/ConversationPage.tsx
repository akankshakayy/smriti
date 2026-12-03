import {
  ArrowLeft,
  AudioLines,
  CircleSlash,
  CircleStop,
  Clock3,
  FileText,
  Gauge,
  Loader2,
  MessageCircleQuestion,
  MonitorSpeaker,
  Users,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";

import * as api from "../api/endpoints";
import { getMeetingMetrics } from "../api/metrics";
import type { Segment, SpeakerEditorView, StageName, TrackSource, TranscriptView } from "../api/types";
import { useUser } from "../auth/AuthContext";
import { FallbackBanner } from "../components/FallbackBanner";
import { PipelineProblems } from "../components/PipelineProblems";
import { PipelineStepper } from "../components/PipelineStepper";
import { DeleteMeetingPanel } from "../components/DeleteMeetingPanel";
import { SharePanel } from "../components/SharePanel";
import { AttendeesPanel } from "../components/AttendeesPanel";
import { SpeakerEditor } from "../components/SpeakerEditor";
import { EditSpeakersButton, SPEAKERS_CARD_ID } from "../components/EditSpeakersButton";
import { SummaryPanel } from "../components/SummaryPanel";
import { TrackPlayer } from "../components/TrackPlayer";
import { Transcript } from "../components/Transcript";
import { ScriptViewToggle } from "../components/ScriptViewToggle";
import { Freshness } from "../components/Freshness";
import { MeetingActionPoints } from "../components/MeetingActionPoints";
import { MeetingMetricsView } from "../components/MeetingMetrics";
import { ContinueRecording } from "../components/ContinueRecording";
import { MeetingRecorder } from "../components/MeetingRecorder";
import { UploadPanel } from "../components/UploadPanel";
import { Empty, ErrorAlert, Loading, StatusPill } from "../components/ui";
import { formatDateTime } from "../lib/format";
import { displayStatus, hasText, MEETING_LABEL, pipelineStatus, shouldPoll, stageOf } from "../lib/status";
import { useAsync, useInterval } from "../lib/useAsync";

export function ConversationPage() {
  const { id = "" } = useParams();
  const [params, setParams] = useSearchParams();
  const user = useUser();

  const conversation = useAsync(() => api.getConversation(id), [id]);
  const tracks = useAsync(() => api.listTracks(id), [id]);
  // Script views (10.29): Roman by default, my last choice for this meeting remembered.
  const scripts = useAsync(() => api.getScripts(id), [id]);
  const [picked, setPicked] = useState<TranscriptView>();
  const view: TranscriptView = picked ?? scripts.data?.choice ?? "roman";
  const segments = useAsync(() => api.listSegments(id, view), [id, view]);
  const uiSettings = useAsync(() => api.getUiSettings(), []);
  const summary = useAsync(() => api.getSummary(id), [id]);
  const jobs = useAsync(() => api.getStatus(id), [id]);
  // Who each speaker is, and the attendees (plans 10.11-10.14).
  const speakerEditor = useAsync(() => api.getSpeakerEditor(id), [id]);
  const [speakerEdits, setSpeakerEdits] = useState<SpeakerEditorView>();
  const speakers = speakerEdits ?? speakerEditor.data;

  const c = conversation.data;
  const status = c ? pipelineStatus(c) : undefined;

  const reloadAll = useCallback(async () => {
    setSpeakerEdits(undefined);
    await Promise.all([
      conversation.reload(), tracks.reload(), segments.reload(), summary.reload(), jobs.reload(), speakerEditor.reload(),
    ]);
  }, [conversation, tracks, segments, summary, jobs, speakerEditor]);

  const retry = useCallback(
    async (stage: StageName, providers?: string[]) => {
      await api.retryStage(id, stage, providers);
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
      await reloadAll();
    } catch (err) {
      setStopError(err as Error);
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
  const wasTranslating = useRef(false);
  useEffect(() => {
    // The translation just finished: show it.
    if (wasTranslating.current && !translating && scripts.data?.translation === "ready") setPicked("english");
    wasTranslating.current = translating;
  }, [translating, scripts.data?.translation]);
  const chooseView = useCallback((v: TranscriptView) => {
    setPicked(v);
    void api.chooseScript(id, v).catch(() => undefined);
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
  const tab = isOwner && params.get("tab") === "metrics" ? "metrics" : "meeting";
  const setTab = (next: "meeting" | "metrics") =>
    setParams(
      (prev) => {
        const out = new URLSearchParams(prev);
        if (next === "metrics") out.set("tab", "metrics");
        else out.delete("tab");
        return out;
      },
      { replace: true },
    );
  const online = c.meeting_type === "online";
  const trackList = tracks.data ?? [];

  return (
    <>
      <BackLink />
      <section className="hero clay rise">
        <div className="row" style={{ alignItems: "flex-start", gap: 18 }}>
          <div className={`orb ${online ? "orb-sky" : "orb-coral"}`} style={{ width: 60, height: 60, borderRadius: 22 }}>
            {online ? <MonitorSpeaker size={28} /> : <Users size={28} />}
          </div>
          <div style={{ minWidth: 0 }}>
            <h1 className="page-title" style={{ overflowWrap: "anywhere" }}>{c.title}</h1>
            <div className="hero-meta">
              {status && <StatusPill status={displayStatus(status, jobs.data?.state)} />}
              <span className="pill">{MEETING_LABEL[c.meeting_type]}</span>
              <span className="pill">
                <Clock3 size={13} /> {formatDateTime(c.created_at)}
              </span>
              <Freshness at={c.processed_at} />
              {c.owner_id !== user.id && <span className="pill pill-violet">Shared with you · {c.my_access}</span>}
              {status && hasText(status) && (
                <Link className="pill pill-sky" to={`/ask?conversation=${c.id}`}>
                  <MessageCircleQuestion size={13} /> Ask about this meeting
                </Link>
              )}
            </div>
          </div>
        </div>
        <PipelineStepper conversation={c} trackCount={trackList.length} jobs={jobs.data} />
      </section>

      {isOwner && (
        <div className="metrics-tabs" role="tablist" aria-label="Meeting views">
          <button
            type="button"
            role="tab"
            aria-selected={tab === "meeting"}
            className={`btn btn-sm${tab === "meeting" ? " btn-primary" : ""}`}
            onClick={() => setTab("meeting")}
          >
            <FileText size={14} /> Meeting
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "metrics"}
            className={`btn btn-sm${tab === "metrics" ? " btn-primary" : ""}`}
            onClick={() => setTab("metrics")}
          >
            <Gauge size={14} /> Metrics
          </button>
        </div>
      )}

      {tab === "metrics" ? (
        <OwnerMetrics conversationId={c.id} />
      ) : (
      <div className="detail">
        <div className="stack" style={{ gap: 24 }}>
          <ErrorAlert error={jobs.error ?? stopError} />
          {running && (c.owner_id === user.id || user.role === "admin") && (
            <div className="row" style={{ gap: 12 }}>
              <button className="btn btn-sm" type="button" onClick={() => void stop()} disabled={stopping}>
                {stopping ? <Loader2 size={14} className="spin" /> : <CircleStop size={14} />} Stop processing
              </button>
              <span className="faint" style={{ fontSize: 13, fontWeight: 700 }}>
                Stops what is running within seconds; what is done so far is kept, and you can start it again later.
              </span>
            </div>
          )}
          <PipelineProblems status={jobs.data} canRetry={canEdit} onRetry={retry} />
          <FallbackBanner
            conversation={c}
            canRetranscribe={
              (c.owner_id === user.id || user.role === "admin") &&
              (uiSettings.data?.cloud_providers ?? []).includes("sarvam")
            }
            onQueued={() => void reloadAll()}
          />

          {status !== "awaiting_audio" && jobs.data?.state === "idle" && status !== "summarized" && (
            <div className="clay rise">
              <Empty icon={<CircleSlash size={30} />} tone="orb-sun" title="Processing isn't running">
                Nothing is queued for this meeting and nothing failed, so it won't finish on its own. An admin
                can queue it again from the worker (backfill).
              </Empty>
            </div>
          )}

          {status !== "awaiting_audio" && (
            <ContinueRecording
              conversation={c}
              tracks={trackList}
              isOwner={isOwner}
              canEdit={canEdit}
              onChange={reloadAll}
            />
          )}

          {status === "awaiting_audio" &&
            (canEdit ? (
              <>
                {trackList.length === 0 && <MeetingRecorder conversation={c} onDone={reloadAll} />}
                <UploadPanel conversation={c} tracks={trackList} onChange={reloadAll} />
              </>
            ) : (
              <div className="clay">
                <Empty icon={<AudioLines size={30} />} tone="orb-sun" title="Waiting for audio">
                  The meeting's audio hasn't been uploaded yet.
                </Empty>
              </div>
            ))}

          {status === "transcribing" && running && (
            <div className="clay rise">
              <Empty icon={<Loader2 size={30} className="spin" />} tone="orb-sky" title="Transcribing…">
                The worker is turning the audio into text. This page updates by itself when it's done; on a
                laptop CPU it can take about as long as the meeting itself.
              </Empty>
            </div>
          )}

          {status && hasText(status) && (
            <>
              <ErrorAlert error={summary.error} />
              <SummaryPanel
                summary={summary.data}
                segments={segments.data ?? []}
                pending={status === "summarizing" && running}
                failed={!summary.data && failed("summarize")}
                onCite={showSegment}
                onJump={jumpTo}
                conversationId={c.id}
                onEditItem={canEdit ? async (item, text) => {
                  await api.editSummaryItem(c.id, item.id, text);
                  await summary.reload();
                } : undefined}
              />
              <MeetingActionPoints conversationId={c.id} />
            </>
          )}

          {speakers?.has_transcript && (
            <section className="clay card rise" aria-label="Speakers" id={SPEAKERS_CARD_ID} tabIndex={-1}>
              <h2 className="card-title">
                <Users size={20} /> Speakers
              </h2>
              <ErrorAlert error={speakerEditor.error} />
              <SpeakerEditor conversationId={c.id} view={speakers} canEdit={canEdit} onChange={onSpeakers} ownerName={ownerName}
                             lines={segments.data ?? []} onReidentify={() => void reloadAll()} />
            </section>
          )}

          {status && hasText(status) && (
            <section className="clay card rise">
              <h2 className="card-title">
                <FileText size={20} /> Transcript
                <span className="spacer" />
                <EditSpeakersButton canEdit={canEdit} hasSpeakers={!!speakers?.has_transcript && speakers.speakers.length > 0} />
                <span className="faint" style={{ fontSize: 13, fontWeight: 750 }}>
                  {segments.data?.length ?? 0} segments · click a line to play it
                </span>
              </h2>
              {status === "finding_speakers" && running && (
                <p className="faint" style={{ margin: "0 0 12px", fontSize: 13, fontWeight: 700 }}>
                  <Loader2 size={13} className="spin" style={{ verticalAlign: "-2px" }} /> Finding who spoke when.
                  Speaker labels appear here when that's done.
                </p>
              )}
              <ScriptViewToggle view={view} scripts={scripts.data} onChoose={chooseView}
                                onTranslate={async () => {
                                  await api.requestTranslation(id);
                                  await scripts.reload();
                                }} />
              <ErrorAlert error={segments.error ?? player.error} />
              {segments.data?.length ? (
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
                    await segments.reload();
                  }}
                  speakerNames={speakerNames}
                  speakerChoices={canEdit && speakers ? speakers.speakers.filter((x) => x.state !== "me").map((x) => ({ label: x.label, source: x.source })) : undefined}
                  onMoveSpeaker={async (s, to) => onSpeakers(await api.moveLine(c.id, s.id, to))}
                />
              ) : (
                <Empty icon={<FileText size={30} />} title="No speech found">
                  The recognizer didn't find any speech in this recording.
                </Empty>
              )}
            </section>
          )}
        </div>

        <aside className="detail-side">
          {trackList.length > 0 && (
            <section className="clay card">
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
          {speakers && (
            <AttendeesPanel conversationId={c.id} attendees={speakers.attendees} canEdit={canEdit}
                            onChange={(attendees) => setSpeakerEdits({ ...speakers, attendees })} />
          )}
          {c.owner_id === user.id && <SharePanel conversationId={c.id} ownerId={c.owner_id} />}
          {c.owner_id === user.id && <DeleteMeetingPanel conversationId={c.id} title={c.title} />}
        </aside>
      </div>
      )}
    </>
  );
}

/** The owner's view of the meeting's numbers (plan 16.7): speed, cost, AI calls,
 *  quality. Numbers only. */
function OwnerMetrics({ conversationId }: { conversationId: string }) {
  const m = useAsync(() => getMeetingMetrics(conversationId), [conversationId]);
  if (m.error) return <ErrorAlert error={m.error} />;
  return m.data ? <MeetingMetricsView m={m.data} /> : <Loading label="Adding up" />;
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
