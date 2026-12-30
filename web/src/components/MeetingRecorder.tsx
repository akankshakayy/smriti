import { AlertTriangle, Circle, Mic, MonitorSpeaker, Square, UploadCloud } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import * as api from "../api/endpoints";
import type { Conversation, ReceivedChunks } from "../api/types";
import { formatBytes, formatTime, formatTimestamp } from "../lib/format";
import { GapDetector, missedText, type Gap } from "../lib/recordingGap";
import { gapReason, gapTimes } from "./RecordingGapsNote";
import { holdPage } from "../lib/pageHold";
import { MicCheck, soundAlarm, type MicState } from "../lib/recordingGuard";
import { toast } from "../lib/toast";
import { isPhone, ScreenAwake } from "../lib/wakeLock";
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

/** "stopped": the browser ended the recording by itself; what was recorded is kept. */
type Phase = "idle" | "notice" | "recording" | "stopped" | "finishing" | "done";

/** Window event another part of the app sends to this page's recorder. */
export const RECORDER_EVENT = "smriti:recorder";

function pickMimeType(): string {
  const candidates = ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus", "audio/mp4"]; // Safari: mp4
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
  // 12.10: minutes missed while the device slept or the microphone was taken away.
  const [gaps, setGaps] = useState<Gap[]>([]);
  const [seen, setSeen] = useState(0); // gaps the person has acknowledged
  const [screenOn, setScreenOn] = useState(false);
  const [now, setNow] = useState(0);
  const detector = useRef<GapDetector | undefined>(undefined);
  const heardMs = useRef(0);
  const missed = useRef(0);
  const partClosed = useRef(false);
  const lastChunk = useRef(0);
  const unsent = useRef<Gap[]>([]);
  // 12.11: is the microphone live after every start and continue?
  const [mic, setMic] = useState<MicState>("checking");
  const micCheck = useRef<MicCheck | undefined>(undefined);
  const awake = useRef<ScreenAwake | undefined>(undefined);
  if (!awake.current) awake.current = new ScreenAwake(setScreenOn);
  useEffect(() => () => awake.current?.stop(), []);

  /** Keep the gap on the meeting too (its page names it); sent again until it arrives. */
  const sendGaps = useCallback(async () => {
    const waiting = unsent.current.splice(0);
    for (const gap of waiting) {
      try {
        await api.reportRecordingGap(id, gap);
      } catch {
        unsent.current.push(gap);
      }
    }
  }, [id]);

  const noteGap = useCallback(
    (gap: Gap) => {
      setGaps((all) => [...all.filter((g) => g.start !== gap.start), gap]);
      if (gap.end) missed.current += gap.end - gap.start;
      unsent.current.push(gap);
      void sendGaps();
    },
    [sendGaps],
  );

  // How long nothing has been recorded, while that lasts.
  const openGap = gaps.find((g) => !g.end);
  useEffect(() => {
    if (!openGap) return;
    setNow(Date.now());
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [openGap]);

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

  // 12.11: another page or tab of the meeting would close the recorder: held back while
  // it runs; if it is closed all the same, the person hears and reads it.
  const running = phase === "recording";
  useEffect(() => {
    if (!running) return;
    return holdPage(() => toast("Recording is running. Press Stop and save before leaving this page."));
  }, [running]);
  useEffect(
    () => () => {
      if (!startedAt.current) return;
      soundAlarm();
      toast("Recording stopped: the meeting page was closed. Open the meeting and press Continue recording.");
    },
    [],
  );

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
    const source = context.createMediaStreamSource(media);
    source.connect(analyser);
    // For the microphone check: 170 ms at a time, so no sound falls between two looks.
    const listener = context.createAnalyser();
    listener.fftSize = 8192;
    source.connect(listener);
    const all = new Float32Array(listener.fftSize);
    setAnalyser(analyser);
    const samples = new Float32Array(analyser.fftSize);
    lastSound.current = Date.now();
    const track = media.getAudioTracks()[0];
    // The audio clock: it stands still while no sound is processed (12.10).
    let before = Date.now();
    let clock = context.currentTime ?? 0;
    heardMs.current = 0;
    const timer = window.setInterval(() => {
      const at = Date.now();
      const passed = at - before;
      const running = context.state === undefined || context.state === "running";
      if (running && context.currentTime !== undefined) heardMs.current += (context.currentTime - clock) * 1000;
      // A meter the browser holds back says nothing: the recorder's own parts do.
      else if (passed < 2000 && at - lastChunk.current < CHUNK_MS + 3000) heardMs.current += passed;
      before = at;
      clock = context.currentTime ?? 0;
      if (!running && document.visibilityState === "visible") void context.resume?.().catch(() => {});
      const gap = detector.current?.tick(at, heardMs.current, Boolean(track?.muted));
      if (gap) noteGap(gap);
      analyser.getFloatTimeDomainData(samples);
      const rms = Math.sqrt(samples.reduce((sum, x) => sum + x * x, 0) / samples.length);
      setLevel(Math.min(1, rms * 4));
      if (micCheck.current && micCheck.current.state !== "live") {
        listener.getFloatTimeDomainData(all);
        const heard = micCheck.current.tick(at, all.reduce((most, x) => Math.max(most, Math.abs(x)), 0));
        if (heard) setMic(heard);
        if (heard === "silent") soundAlarm();
      }
      const now = Date.now();
      if (rms > SILENCE_LEVEL) lastSound.current = now;
      setSilent(now - lastSound.current > SILENCE_MS);
      if (startedAt.current) setElapsed(now - startedAt.current - missed.current);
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
    if (starting.current || recorder.current?.state === "recording") return false;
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
      rec.ondataavailable = (e) => {
        lastChunk.current = Date.now();
        up.add(e.data);
      };
      rec.onstop = lost; // not by us: the microphone was unplugged or taken away
      rec.onerror = lost;
      recorder.current = rec;
      startedAt.current = Date.now();
      lastChunk.current = Date.now();
      missed.current = 0;
      detector.current = new GapDetector(Date.now(), heardMs.current);
      awake.current?.start();
      lastSound.current = Date.now();
      micCheck.current = new MicCheck(Date.now());
      setMic("checking");
      setElapsed(0);
      rec.start(CHUNK_MS);
      setPhase("recording");
      return true;
    } catch (err) {
      setError(`Recording could not start: ${(err as Error).message}`);
      setPhase("idle");
      return false;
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
    detector.current = undefined;
    awake.current?.stop();
    stopMeter();
    try {
      await uploader.current!.flush();
      await sendGaps();
      await finish(uploader.current!.count, rec.mimeType || mimeType.current || "audio/webm");
    } catch (err) {
      setError(`Saving the recording failed: ${(err as Error).message}. Reload to retry; nothing uploaded is lost.`);
      setPhase("idle");
    }
  }

  /** The browser ended the recording by itself. Everything up to here is kept. */
  function lost() {
    if (recorder.current === undefined || !startedAt.current) return;
    startedAt.current = 0;
    recorder.current.onstop = recorder.current.onerror = null;
    const gap = detector.current?.stop(Date.now()) ?? { start: Date.now(), reason: "stopped" as const };
    detector.current = undefined;
    awake.current?.stop();
    stopMeter();
    noteGap(gap);
    setPhase("stopped");
    soundAlarm();
  }

  /** Close what was recorded so far as one part of the meeting and record the next part
   *  (10.22). The person confirms again that everyone knows (the button says so). */
  async function continueRecording(saved: number, type: string, since: Gap, micId = deviceId) {
    setError(undefined);
    try {
      await openMic(micId || undefined); // first: without a microphone nothing changes
    } catch (err) {
      setError(`The microphone could not be opened: ${(err as Error).message}`);
      return;
    }
    setPhase("finishing");
    try {
      if (saved > 0 && !partClosed.current) {
        await uploader.current?.flush();
        await api.finalizeChunks(id, "mic", saved, type);
        await api.completeRecording(id);
        partClosed.current = true;
      }
      if (partClosed.current) {
        await api.continueRecording(id);
        partClosed.current = false;
      }
      await api.confirmRecordingConsent(id, cloudSummaries ? CLOUD_NOTICE_VERSION : NOTICE_VERSION);
      setRecovered(undefined);
      recorder.current = undefined;
      if (!(await start())) return;
      noteGap({ ...since, end: Date.now() });
      missed.current = 0; // the new part counts its own time
      setSeen(0);
    } catch (err) {
      stopMeter();
      setError(`Recording could not continue: ${(err as Error).message}. What was recorded is saved.`);
      setPhase("stopped");
    }
  }

  /** From the warnings: go on after a stop, or with a microphone that gives nothing
   *  (`micId`: another one the person picked). */
  async function goOn(micId?: string) {
    const rec = recorder.current;
    if (!rec) return;
    // A silent microphone (12.11): nothing was heard since this part started.
    const since: Gap = openGap ?? { start: startedAt.current || Date.now(), reason: "no_sound" };
    if (startedAt.current) {
      startedAt.current = 0;
      detector.current = undefined;
      await new Promise<void>((resolve) => {
        rec.onerror = null;
        rec.onstop = () => resolve();
        if (rec.state === "inactive") resolve();
        else rec.stop();
      });
    }
    await continueRecording(uploader.current?.count ?? 0, rec.mimeType || mimeType.current || "audio/webm", since, micId);
  }

  async function saveStopped() {
    setPhase("finishing");
    try {
      await uploader.current!.flush();
      await sendGaps();
      if (partClosed.current) await onDone();
      else await finish(uploader.current!.count, recorder.current?.mimeType || mimeType.current || "audio/webm");
    } catch (err) {
      setError(`Saving the recording failed: ${(err as Error).message}. Reload to retry; nothing uploaded is lost.`);
      setPhase("stopped");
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
      if (recovered.last_received_at)
        noteGap({ start: Date.parse(recovered.last_received_at), reason: "stopped" });
      await finish(recovered.next_index, pickMimeType() || "audio/webm");
      setRecovered(undefined);
    } catch (err) {
      setError((err as Error).message);
      setPhase("idle");
    }
  }

  const recording = running;
  const silentMic = recording && !openGap && mic === "silent";
  // Seen in the browser's tab bar too, whatever tab is open (12.11).
  const trouble = phase === "stopped" || (recording && Boolean(openGap)) || silentMic;
  useEffect(() => {
    if (!trouble) return;
    const before = document.title;
    document.title = "⚠ NOT RECORDING – Smriti";
    return () => {
      document.title = before;
    };
  }, [trouble]);
  const phone = isPhone();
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
          </button>{" "}
          <button
            className="btn btn-sm btn-primary"
            type="button"
            onClick={() =>
              void continueRecording(recovered.next_index, pickMimeType() || "audio/webm", {
                start: recovered.last_received_at ? Date.parse(recovered.last_received_at) : Date.now(),
                reason: "stopped",
              })
            }
          >
            Continue recording
          </button>
          <span className="faint"> By continuing you confirm everyone in the room knows it is being recorded.</span>
        </div>
      )}

      {recording ? (
        <div className="recording-indicator" role="status" aria-live="polite">
          <span className="rec-dot" aria-hidden /> Recording · <span className="mono">{formatTimestamp(elapsed)}</span>
          <span className="faint">
            {" "}
            · {upload.uploaded} part{upload.uploaded === 1 ? "" : "s"} saved
            {upload.pending > 0 ? `, ${upload.pending} waiting` : ""}
            {screenOn ? " · screen stays on" : ""}
            {mic === "live" ? " · microphone works" : mic === "checking" ? " · checking the microphone" : ""}
          </span>
        </div>
      ) : (
        <p className="muted" style={{ fontWeight: 650, margin: "-6px 0 14px" }}>
          Uses this device's microphone. The audio is saved every {CHUNK_MS / 1000} seconds while you record, so a
          crash or a closed tab loses at most the last few seconds.
        </p>
      )}
      {(phase === "idle" || phase === "notice") && <KeepOpen phone={phone} />}
      {recording && !screenOn && (
        <p className="faint" style={{ fontSize: 13 }}>
          This browser is not keeping the screen on. Please keep it awake yourself:{" "}
          {phone ? "do not lock the phone." : "leave the lid open and turn off sleep."}
        </p>
      )}

      {openGap && (recording || phase === "stopped") && (
        <div className="alert" role="alert" ref={inView} style={{ marginBottom: 12 }}>
          <AlertTriangle size={18} style={{ flexShrink: 0 }} />
          <div>
            <strong>
              {phase === "stopped" ? "Recording stopped" : "Nothing is being recorded"} since{" "}
              {formatTime(new Date(openGap.start).toISOString())}.
            </strong>{" "}
            {missedText(Math.max(0, now - openGap.start))} missed so far.{" "}
            {phase === "stopped"
              ? "The microphone was disconnected or taken by a call or another app. Everything before is saved."
              : "The microphone gives no sound: a call or another app may be using it."}
            <div className="row" style={{ gap: 8, marginTop: 8, flexWrap: "wrap" }}>
              <button className="btn btn-sm btn-primary" type="button" onClick={() => void goOn()}>
                Continue recording
              </button>
              {phase === "stopped" && (
                <button className="btn btn-sm" type="button" onClick={() => void saveStopped()}>
                  Save what was recorded
                </button>
              )}
              <span className="faint">By continuing you confirm everyone in the room knows it is being recorded.</span>
            </div>
          </div>
        </div>
      )}
      {silentMic && (
        <div className="alert" role="alert" ref={inView} style={{ marginBottom: 12 }}>
          <AlertTriangle size={18} style={{ flexShrink: 0 }} />
          <div>
            <strong>The microphone is silent.</strong> Nothing has been heard since recording started. Say a few
            words: this warning goes away as soon as there is sound. If it stays, pick another microphone below or
            reconnect this one.
            <div className="row" style={{ gap: 8, marginTop: 8, flexWrap: "wrap" }}>
              <button className="btn btn-sm btn-primary" type="button" onClick={() => void goOn()}>
                Reconnect the microphone
              </button>
              <span className="faint">By continuing you confirm everyone in the room knows it is being recorded.</span>
            </div>
          </div>
        </div>
      )}
      {recording && !openGap && gaps.length > seen && (
        <div className="alert" role="alert" ref={inView} style={{ marginBottom: 12 }}>
          <AlertTriangle size={18} style={{ flexShrink: 0 }} />
          <div>
            <strong>
              Not recorded: about {missedText(gaps.slice(seen).reduce((sum, g) => sum + ((g.end ?? g.start) - g.start), 0))}
            </strong>{" "}
            ({gaps.slice(seen).map((g) => gapTimes(g)).join(", ")}). {gapReason(gaps[gaps.length - 1])} Recording is
            running again; what was said in between is missing.
            <div style={{ marginTop: 8 }}>
              <button className="btn btn-sm btn-primary" type="button" onClick={() => setSeen(gaps.length)}>
                Continue recording
              </button>
            </div>
          </div>
        </div>
      )}

      <div className="row" style={{ flexWrap: "wrap", gap: 10 }}>
        {devices.length > 0 ? (
          <select
            className="select"
            aria-label="Microphone"
            value={deviceId}
            disabled={(recording && !silentMic) || phase === "stopped" || phase === "finishing"}
            onChange={(e) => void (recording ? goOn(e.target.value) : openMic(e.target.value))}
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
        {phase === "stopped" ? null : recording || phase === "finishing" ? (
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

      {silent && recording && !silentMic && (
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
          {phone && (
            <p>
              <strong>On a phone:</strong> switching apps, locking the screen or taking a call can stop the recording.
              Keep Smriti open on the screen until you press Stop.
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

/** The warning must be seen by someone who scrolled down or just woke the device. */
function inView(el: HTMLElement | null) {
  el?.scrollIntoView?.({ block: "center" });
}

/** 12.10: said before recording, where it can still be acted on. */
function KeepOpen({ phone }: { phone: boolean }) {
  return (
    <p className="alert alert-info" role="note" style={{ display: "block" }}>
      {phone ? (
        <>
          <strong>Keep Smriti open while recording.</strong> Switching to another app, locking the phone or taking a
          call can stop the recording. Smriti keeps the screen on for you; plug the phone in for a long meeting.
        </>
      ) : (
        <>
          <strong>Keep the laptop open while recording.</strong> Smriti keeps the screen on, but closing the lid still
          puts it to sleep and stops the recording.
        </>
      )}
    </p>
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

