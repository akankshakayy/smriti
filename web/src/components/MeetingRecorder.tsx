import { AlertTriangle, Circle, Mic, MonitorSpeaker, Square, UploadCloud } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import * as api from "../api/endpoints";
import type { Conversation, ReceivedChunks } from "../api/types";
import { formatBytes, formatTimestamp } from "../lib/format";
import { ChunkUploader, type UploaderState } from "../lib/chunkUploader";
import { ErrorAlert } from "./ui";
import { LiveWaveform } from "./LiveWaveform";
import { VoiceStop } from "./VoiceStop";
import { setRecordingActive } from "../lib/voice";

/** The recording notice; its version is stored with the consent. */
export const NOTICE_VERSION = "web-recorder-1";
/** 10.35: the notice when summaries use a cloud AI service (Claude). */
export const CLOUD_NOTICE_VERSION = "web-recorder-2-cloud-summaries";
export const CHUNK_MS = 10_000;
export const SILENCE_MS = 60_000;
const SILENCE_LEVEL = 0.01;

type Phase = "idle" | "notice" | "recording" | "finishing" | "done";

/** Window event another part of the app sends to this page's recorder. */
export const RECORDER_EVENT = "smriti:recorder";

function pickMimeType(): string {
  const candidates = ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus"];
  const supported = typeof MediaRecorder !== "undefined" && MediaRecorder.isTypeSupported;
  return candidates.find((t) => (supported ? MediaRecorder.isTypeSupported(t) : false)) ?? "";
}

interface Props {
  conversation: Conversation;
  onDone: () => Promise<void> | void;
}

/** Record an in-person meeting from the browser's microphone (plan 12.8). */
export function MeetingRecorder({ conversation, onDone }: Props) {
  if (conversation.meeting_type === "online") {
    return (
      <section className="clay card rise recorder">
        <h2 className="card-title">
          <MonitorSpeaker size={20} /> Recording online meetings
        </h2>
        <p className="muted" style={{ fontWeight: 650, margin: 0 }}>
          The browser can only hear your microphone, not the other people in a call. Online meetings are recorded
          with the Smriti desktop app, which captures your microphone and the meeting audio as two separate tracks.
          You can still upload both tracks below.
        </p>
      </section>
    );
  }
  return <InRoomRecorder conversation={conversation} onDone={onDone} />;
}

function InRoomRecorder({ conversation, onDone }: Props) {
  const id = conversation.id;
  const [phase, setPhase] = useState<Phase>("idle");
  const [devices, setDevices] = useState<MediaDeviceInfo[]>([]);
  const [deviceId, setDeviceId] = useState<string>("");
  const [level, setLevel] = useState(0);
  const [analyser, setAnalyser] = useState<AnalyserNode>();
  const [elapsed, setElapsed] = useState(0);
  const [silent, setSilent] = useState(false);
  const [informed, setInformed] = useState(false);
  const [consented, setConsented] = useState(Boolean(conversation.recording_consent_at));
  // 10.35: say in the notice when summaries use a cloud AI service.
  const [cloudSummaries, setCloudSummaries] = useState(false);
  useEffect(() => {
    api.getUiSettings().then((s) => setCloudSummaries(Boolean(s.cloud_summaries)), () => undefined);
  }, []);
  const [upload, setUpload] = useState<UploaderState>({ uploaded: 0, pending: 0 });
  const [recovered, setRecovered] = useState<ReceivedChunks>();
  const [error, setError] = useState<string>();

  const stream = useRef<MediaStream | undefined>(undefined);
  const recorder = useRef<MediaRecorder | undefined>(undefined);
  const uploader = useRef<ChunkUploader | undefined>(undefined);
  const audio = useRef<{ context: AudioContext; timer: number } | undefined>(undefined);
  const startedAt = useRef(0);
  const starting = useRef(false);
  const lastSound = useRef(0);
  const mimeType = useRef("");

  // A recording interrupted earlier (crash, closed tab): offer to keep what was saved.
  useEffect(() => {
    api.listChunks(id, "mic").then((r) => !r.finalized && r.chunks.length > 0 && setRecovered(r), () => {});
  }, [id]);

  const stopMeter = useCallback(() => {
    if (audio.current) {
      window.clearInterval(audio.current.timer);
      void audio.current.context.close();
      audio.current = undefined;
    }
    setAnalyser(undefined);
    stream.current?.getTracks().forEach((t) => t.stop());
    stream.current = undefined;
  }, []);

  useEffect(() => stopMeter, [stopMeter]);

  // Warn before the tab is closed while recording or uploading.
  useEffect(() => {
    if (phase !== "recording" && phase !== "finishing") return;
    const warn = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [phase]);

  async function openMic(chosen?: string) {
    setError(undefined);
    stopMeter();
    const media = await navigator.mediaDevices.getUserMedia({ audio: inRoomAudio(chosen) });
    stream.current = media;
    const inputs = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === "audioinput");
    setDevices(inputs);
    const active = media.getAudioTracks()[0]?.getSettings().deviceId ?? chosen ?? inputs[0]?.deviceId ?? "";
    setDeviceId(active);
    // Live level: RMS of the waveform, ten times a second.
    const context = new AudioContext();
    const analyser = context.createAnalyser();
    analyser.fftSize = 2048;
    context.createMediaStreamSource(media).connect(analyser);
    setAnalyser(analyser);
    const samples = new Float32Array(analyser.fftSize);
    lastSound.current = Date.now();
    const timer = window.setInterval(() => {
      analyser.getFloatTimeDomainData(samples);
      const rms = Math.sqrt(samples.reduce((sum, x) => sum + x * x, 0) / samples.length);
      setLevel(Math.min(1, rms * 4));
      const now = Date.now();
      if (rms > SILENCE_LEVEL) lastSound.current = now;
      setSilent(now - lastSound.current > SILENCE_MS);
      if (startedAt.current) setElapsed(now - startedAt.current);
    }, 100);
    audio.current = { context, timer };
    return media;
  }

  async function chooseMic() {
    try {
      await openMic();
    } catch (err) {
      setError(`The microphone could not be opened: ${(err as Error).message}`);
    }
  }

  async function confirmNotice() {
    try {
      await api.confirmRecordingConsent(id, cloudSummaries ? CLOUD_NOTICE_VERSION : NOTICE_VERSION);
      setConsented(true);
      await start();
    } catch (err) {
      setError((err as Error).message);
      setPhase("idle");
    }
  }

  function askToRecord() {
    if (!consented) setPhase("notice");
    else void start();
  }

  async function start() {
    // One recorder only: a second click while the first is starting made two, and Stop
    // then waited for ever for the one whose parts the server refused.
    if (starting.current || recorder.current?.state === "recording") return;
    starting.current = true;
    try {
      const media = stream.current ?? (await openMic(deviceId || undefined));
      const up = new ChunkUploader(
        { put: (i, data, sha) => api.putChunk(id, "mic", i, data, sha), received: async () => [] },
        setUpload,
      );
      uploader.current = up;
      mimeType.current = pickMimeType();
      const rec = new MediaRecorder(media, mimeType.current ? { mimeType: mimeType.current } : undefined);
      rec.ondataavailable = (e) => up.add(e.data);
      recorder.current = rec;
      startedAt.current = Date.now();
      lastSound.current = Date.now();
      setElapsed(0);
      rec.start(CHUNK_MS);
      setPhase("recording");
    } catch (err) {
      setError(`Recording could not start: ${(err as Error).message}`);
      setPhase("idle");
    } finally {
      starting.current = false;
    }
  }

  async function stop() {
    const rec = recorder.current;
    if (!rec) return;
    setPhase("finishing");
    await new Promise<void>((resolve) => {
      rec.onstop = () => resolve();
      rec.stop();
    });
    startedAt.current = 0;
    stopMeter();
    try {
      await uploader.current!.flush();
      await finish(uploader.current!.count, rec.mimeType || mimeType.current || "audio/webm");
    } catch (err) {
      setError(`Saving the recording failed: ${(err as Error).message}. Reload to retry; nothing uploaded is lost.`);
      setPhase("idle");
    }
  }

  // The Smriti Assistant (11.8) asks to stop only after the person confirmed it on
  // its card: the same stop as the button.
  const stopRef = useRef(stop);
  stopRef.current = stop;
  useEffect(() => {
    if (phase !== "recording") return;
    const onAsk = (e: Event) => {
      if ((e as CustomEvent<{ action?: string }>).detail?.action === "stop") void stopRef.current();
    };
    window.addEventListener(RECORDER_EVENT, onAsk);
    return () => window.removeEventListener(RECORDER_EVENT, onAsk);
  }, [phase]);

  // 18.11: Smriti stays silent while this recording runs.
  useEffect(() => {
    if (phase !== "recording") return;
    setRecordingActive(true);
    return () => setRecordingActive(false);
  }, [phase]);

  // Started by voice or the assistant (`?record=1`, 18.10): open the recorder at once;
  // the recording notice is still confirmed on screen first (rule 6).
  const askRef = useRef(askToRecord);
  askRef.current = askToRecord;
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (params.get("record") !== "1") return;
    params.delete("record");
    const rest = params.toString();
    window.history.replaceState(window.history.state, "", window.location.pathname + (rest ? `?${rest}` : ""));
    askRef.current();
  }, []);

  async function finish(count: number, type: string) {
    await api.finalizeChunks(id, "mic", count, type);
    await api.completeRecording(id); // starts transcription and the rest of the pipeline
    setPhase("done");
    await onDone();
  }

  async function finalizeRecovered() {
    if (!recovered) return;
    setPhase("finishing");
    try {
      await finish(recovered.next_index, "audio/webm");
      setRecovered(undefined);
    } catch (err) {
      setError((err as Error).message);
      setPhase("idle");
    }
  }

  const recording = phase === "recording";
  return (
    <section className={`clay card rise recorder${recording ? " is-recording" : ""}`} aria-label="Meeting recorder">
      <h2 className="card-title">
        <Mic size={20} /> Record this meeting
      </h2>

      {recovered && phase === "idle" && (
        <div className="alert alert-info" role="status">
          <UploadCloud size={18} /> A recording was interrupted: {recovered.next_index} part
          {recovered.next_index === 1 ? "" : "s"} ({formatBytes(recovered.total_bytes)}) were saved.{" "}
          <button className="btn btn-sm" type="button" onClick={finalizeRecovered}>
            Keep what was saved
          </button>
        </div>
      )}

      {recording ? (
        <div className="recording-indicator" role="status" aria-live="polite">
          <span className="rec-dot" aria-hidden /> Recording · <span className="mono">{formatTimestamp(elapsed)}</span>
          <span className="faint">
            {" "}
            · {upload.uploaded} part{upload.uploaded === 1 ? "" : "s"} saved
            {upload.pending > 0 ? `, ${upload.pending} waiting` : ""}
          </span>
        </div>
      ) : (
        <p className="muted" style={{ fontWeight: 650, margin: "-6px 0 14px" }}>
          Uses this device's microphone. The audio is saved every {CHUNK_MS / 1000} seconds while you record, so a
          crash or a closed tab loses at most the last few seconds.
        </p>
      )}

      <div className="row" style={{ flexWrap: "wrap", gap: 10 }}>
        {devices.length > 0 ? (
          <select
            className="select"
            aria-label="Microphone"
            value={deviceId}
            disabled={recording || phase === "finishing"}
            onChange={(e) => void openMic(e.target.value)}
          >
            {devices.map((d, i) => (
              <option key={d.deviceId || i} value={d.deviceId}>
                {d.label || `Microphone ${i + 1}`}
              </option>
            ))}
          </select>
        ) : (
          <button className="btn btn-sm" type="button" onClick={chooseMic}>
            <Mic size={15} /> Choose microphone
          </button>
        )}
        <div className="level-meter" role="meter" aria-label="Microphone level" aria-valuemin={0} aria-valuemax={100}
             aria-valuenow={Math.round(level * 100)}>
          <div style={{ width: `${Math.round(level * 100)}%` }} />
        </div>
        <div className="spacer" />
        {recording || phase === "finishing" ? (
          <button className="btn btn-vermillion" type="button" onClick={stop} disabled={phase === "finishing"}>
            <Square size={16} /> {phase === "finishing" ? "Saving…" : "Stop and save"}
          </button>
        ) : (
          <button
            className="btn btn-primary"
            type="button"
            onClick={askToRecord}
            disabled={phase === "done" || Boolean(recovered)}
            title={recovered ? "Keep the interrupted recording first" : undefined}
          >
            <Circle size={16} /> Record meeting
          </button>
        )}
      </div>
      {recording && <LiveWaveform analyser={analyser} />}
      {recording && stream.current && <VoiceStop stream={stream.current} onStop={() => void stopRef.current()} />}

      {silent && recording && (
        <div className="alert" role="alert" style={{ marginTop: 12 }}>
          <AlertTriangle size={18} /> No sound from the microphone for over a minute. Check that the right
          microphone is selected and not muted.
        </div>
      )}
      {upload.error && recording && (
        <p className="faint" style={{ fontSize: 13 }}>
          Upload is retrying ({upload.error}); the recording continues.
        </p>
      )}
      <ErrorAlert error={error} />

      {phase === "notice" && (
        <div className="notice clay-sunken" role="dialog" aria-label="Recording notice">
          <h3 style={{ marginTop: 0 }}>Before you record</h3>
          {cloudSummaries ? (
            <p>
              This meeting will be recorded and transcribed by Smriti, Eko's meeting assistant. The audio and the
              transcript stay on Eko's servers. <strong>The summary and action points are written by a cloud AI service
              (Claude)</strong>, which receives the transcript text. Everyone present must be told before recording
              starts, and anyone may ask for it to be stopped. The recording is visible only to people it is shared
              with.
            </p>
          ) : (
            <p>
              This meeting will be recorded and transcribed by Smriti, Eko's on-premises meeting assistant. Everyone
              present must be told before recording starts, and anyone may ask for it to be stopped. The recording is
              stored on Eko's servers and is visible only to people it is shared with.
            </p>
          )}
          <label className="row" style={{ gap: 8, fontWeight: 750 }}>
            <input type="checkbox" checked={informed} onChange={(e) => setInformed(e.target.checked)} />
            I have told everyone in the room that this meeting is being recorded.
          </label>
          <div className="row" style={{ marginTop: 12, gap: 8 }}>
            <button className="btn btn-primary" type="button" disabled={!informed} onClick={confirmNotice}>
              Start recording
            </button>
            <button className="btn btn-ghost" type="button" onClick={() => setPhase("idle")}>
              Cancel
            </button>
          </div>
        </div>
      )}
    </section>
  );
}

/** In-room recording (plan 10.21): the browser's noise suppression and echo
 *  cancellation treat a distant, quiet voice as noise and remove it, so both are off;
 *  automatic gain stays on to lift quiet speakers. Nothing plays back in the room,
 *  so there is no echo to cancel. */
export function inRoomAudio(deviceId?: string): MediaTrackConstraints {
  return {
    ...(deviceId ? { deviceId: { exact: deviceId } } : {}),
    noiseSuppression: false,
    echoCancellation: false,
    autoGainControl: true,
  };
}

