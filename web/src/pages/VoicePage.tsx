import { CheckCircle2, Circle, History, Laptop, Mic2, Plus, RotateCcw, ShieldCheck, Square, Trash2 } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";

import { useConfirm } from "../components/ConfirmDialog";
import * as api from "../api/endpoints";
import type { EnrollmentKind, VoiceQuality, VoiceStatus, VoiceVersion } from "../api/types";
import { Empty, ErrorAlert, Loading } from "../components/ui";
import { formatDateTime } from "../lib/format";
import { formatLength, joinRecording } from "../lib/recording";
import { SpeechMeter, rms } from "../lib/speech";
import { useAsync, useInterval } from "../lib/useAsync";
import { usePageTitle } from "../lib/title";
import { toast, toastError } from "../lib/toast";
import { VoiceArt } from "../components/Art";
import { LiveWaveform } from "../components/LiveWaveform";

/** One finished recording, joined from all its chunks (10.41). */
interface Clip {
  blob: Blob;
  kind: EnrollmentKind;
  speech: number;
  seconds: number;
  trimmed: boolean;
}

const TICK_MS = 100;
// The recorder hands over a chunk every second; they are joined into one recording.
const CHUNK_MS = 1000;

/** What made each version of the voiceprint (10.38). */
const CHANGE: Record<VoiceVersion["change"], string> = {
  enrolled: "First recording",
  re_recorded: "Recorded again",
  device_added: "Recording on another device added",
  learned: "Refined from a meeting where your name was confirmed",
  rolled_back: "Went back to an earlier version",
  rebuilt: "Made again from a meeting where your name was confirmed (better voice model)",
};

/** The quality check's verdict, for the person (the reason in words comes from the server). */
const VERDICT: Record<VoiceQuality, string> = {
  accepted: "Accepted",
  too_short: "Too short",
  too_quiet: "Too quiet",
  too_loud: "Too loud",
  too_noisy: "Too noisy",
  unreadable: "Could not be used",
};

/** Opt-in voice enrollment (plan 10.12): the person talks freely for about 40 seconds
 *  (at least 30 s of speech), with explicit consent. The recording becomes a voiceprint
 *  on Eko's servers and is then deleted; an optional second recording on another device
 *  is added to it. The person sees only its status and can re-record or delete it. */
export function VoicePage() {
  usePageTitle("My voice");
  const consent = useAsync(() => api.getVoiceConsent(), []);
  const status = useAsync(() => api.getMyVoice(), []);
  const [current, setCurrent] = useState<VoiceStatus>();
  const [error, setError] = useState<string>();
  const [analyser, setAnalyser] = useState<AnalyserNode>();
  const [confirmDialog, ask] = useConfirm();
  const [agreed, setAgreed] = useState(false);
  const [recording, setRecording] = useState<EnrollmentKind>();
  const [elapsed, setElapsed] = useState(0);
  const [speech, setSpeech] = useState(0);
  const [speaking, setSpeaking] = useState(false);
  const [clip, setClip] = useState<Clip>();
  const [joining, setJoining] = useState<EnrollmentKind>();
  const [busy, setBusy] = useState(false);
  const recorder = useRef<MediaRecorder | null>(null);
  const chunks = useRef<Blob[]>([]);
  const stream = useRef<MediaStream | null>(null);
  const audio = useRef<{ context: AudioContext; timer: number } | undefined>(undefined);
  const startedAt = useRef(0);
  const me = current ?? status.data;
  const working = me?.last_enrollment?.status === "pending";
  const c = consent.data;
  const minSpeech = c?.min_speech_seconds ?? 30;
  const target = c?.target_speech_seconds ?? 40;
  const maxSeconds = c?.max_seconds ?? 120;
  const canAdd = !!me?.enrolled && !me.waiting_for_meeting && me.recordings < (c?.max_recordings ?? 2);
  // One playback address per recording, released when it is replaced.
  const clipUrl = useMemo(() => (clip ? URL.createObjectURL(clip.blob) : undefined), [clip]);
  useEffect(() => () => { if (clipUrl) URL.revokeObjectURL?.(clipUrl); }, [clipUrl]);  // prettier-ignore
  const last = me?.last_enrollment;
  // Reloaded whenever the voiceprint changes version (10.38).
  const versions = useAsync(() => (me?.enrolled ? api.getMyVoiceVersions() : Promise.resolve([])), [me?.enrolled, me?.version]);

  // From the clock, not by counting ticks (ticks drift in a busy or background tab).
  useInterval(() => setElapsed(Math.floor((Date.now() - startedAt.current) / 1000)), 250, !!recording);
  useInterval(() => void api.getMyVoice().then(setCurrent, () => undefined), 3000, working);
  useEffect(() => () => release(), []);
  useEffect(() => {
    if (recording && elapsed >= maxSeconds) stop();
  }, [recording, elapsed, maxSeconds]);  // prettier-ignore

  function release() {
    if (audio.current) {
      window.clearInterval(audio.current.timer);
      void audio.current.context.close().catch(() => undefined);
      setAnalyser(undefined);
      audio.current = undefined;
    }
    stream.current?.getTracks().forEach((t) => t.stop());
  }

  async function start(kind: EnrollmentKind) {
    setError(undefined);
    setClip(undefined);
    try {
      stream.current = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch {
      setError("The microphone could not be opened. Allow microphone access and try again.");
      return;
    }
    // Live speech estimate (the server makes the real check).
    const meter = new SpeechMeter();
    setSpeech(0);
    if (typeof AudioContext !== "undefined") {
      const context = new AudioContext();
      const analyser = context.createAnalyser();
      analyser.fftSize = 2048;
      context.createMediaStreamSource(stream.current).connect(analyser);
      setAnalyser(analyser);
      const samples = new Float32Array(analyser.fftSize);
      let last = Date.now();
      const timer = window.setInterval(() => {
        const now = Date.now();
        analyser.getFloatTimeDomainData(samples);
        // The time each reading stands for, capped so a paused tab does not count as speech.
        setSpeaking(meter.update(rms(samples), Math.min(now - last, 4 * TICK_MS)));
        last = now;
        setSpeech(meter.speechMs / 1000);
      }, TICK_MS);
      audio.current = { context, timer };
    }
    chunks.current = [];
    const rec = new MediaRecorder(stream.current);
    rec.ondataavailable = (e) => e.data.size && chunks.current.push(e.data);
    rec.onstop = () => {
      release();
      setSpeaking(false);
      const type = rec.mimeType || "audio/webm";
      const recorded = (Date.now() - startedAt.current) / 1000;
      const parts = chunks.current;
      setJoining(kind);
      // ONE recording from every chunk (10.41): joined, trimmed past the limit, never split.
      void joinRecording(parts, type, maxSeconds, Math.min(recorded, maxSeconds))
        .catch(() => null)
        .then((joined) => {
          const speechHeard = meter.speechMs / 1000;
          setClip(
            joined
              ? { blob: joined.blob, kind, speech: speechHeard, seconds: joined.seconds, trimmed: joined.trimmed }
              : // No decoder in this browser: the chunks as one file, as recorded (the server joins them).
                { blob: new Blob(parts, { type }), kind, speech: speechHeard, seconds: Math.min(recorded, maxSeconds), trimmed: false },
          );
        })
        .finally(() => setJoining(undefined));
    };
    recorder.current = rec;
    rec.start(CHUNK_MS);
    startedAt.current = Date.now();
    setElapsed(0);
    setRecording(kind);
  }

  function stop() {
    recorder.current?.stop();
    setRecording(undefined);
  }

  async function submit() {
    if (!clip || !c) return;
    setBusy(true);
    setError(undefined);
    try {
      setCurrent(await api.enrollVoice(clip.blob, c.version, clip.kind));
      setClip(undefined);
      toast("Recording saved. Smriti is checking it now.");
    } catch (err) {
      setError((err as Error).message);
      toastError(err);
    } finally {
      setBusy(false);
    }
  }

  function remove() {
    ask({
      title: "Delete your voiceprint?",
      message: "It is deleted at once. Smriti stops suggesting your name from your voice; names already confirmed stay.",
      confirmLabel: "Delete voiceprint",
      onConfirm: removeNow,
    });
  }

  function rollback(v: VoiceVersion) {
    ask({
      title: `Go back to version ${v.version}?`,
      message:
        "Your voiceprint becomes what it was then. What meetings taught it since is left out (you can come back to this version later).",
      confirmLabel: "Go back",
      onConfirm: async () => {
        setBusy(true);
        try {
          setCurrent(await api.rollbackMyVoice(v.version));
          toast("Your voice profile went back to that version.");
        } catch (err) {
          setError((err as Error).message);
        } finally {
          setBusy(false);
        }
      },
    });
  }

  async function removeNow() {
    setBusy(true);
    try {
      setCurrent(await api.deleteMyVoice());
      toast("Voice profile deleted.");
    } catch (err) {
      setError((err as Error).message);
      toastError(err);
    } finally {
      setBusy(false);
    }
  }

  if (consent.loading || status.loading) return <Loading label="Loading" />;
  if (c && !c.enabled) {
    return (
      <div className="clay">
        <Empty art={<VoiceArt />} title="Voice enrollment is not switched on">
          An administrator has not configured it on this server yet.
        </Empty>
      </div>
    );
  }
  const shown = recording ? speech : (clip?.speech ?? 0);
  const enough = shown >= minSpeech;
  const activeKind = recording ?? clip?.kind;
  // The live meter and the review controls appear in the card that started them.
  const live = (
    <>
      {recording && (
        <p className="recording-indicator" role="status" aria-live="polite">
          <span className="rec-dot" /> Recording · {formatLength(elapsed)} (up to {formatLength(maxSeconds)}){speaking ? " · hearing you" : ""}
        </p>
      )}
      {recording && <LiveWaveform analyser={analyser} />}
      {(recording || clip) && (
        <div className="stack" style={{ gap: 6, marginBottom: 12 }}>
          <div className="level-meter" role="meter" aria-label="Speech heard" aria-valuemin={0} aria-valuemax={target}
               aria-valuenow={Math.round(shown)}>
            <div style={{ width: `${Math.min(100, Math.round((shown / target) * 100))}%` }} />
          </div>
          <span className="faint my-hint">
            Speech heard: {Math.round(shown)} s of at least {Math.round(minSpeech)} s (aim for {Math.round(target)} s)
            {enough ? " · enough" : ""}
          </span>
        </div>
      )}
    </>
  );
  const review = clip && !recording && (
    <>
      <span className="faint my-hint">
        Your recording: <strong>{formatLength(clip.seconds)}</strong>
        {clip.trimmed ? ` (trimmed to the first ${formatLength(maxSeconds)})` : ""}. Listen to it before saving it (it stays on this
        device until you save):
      </span>
      <audio controls src={clipUrl} aria-label="Your recording" />
      <button className="btn btn-primary" type="button" disabled={busy || !agreed || !enough} onClick={() => void submit()}>
        {clip.kind === "add" ? "Add this recording" : "Use this recording"}
      </button>
      {!enough && <span className="faint my-hint">At least {Math.round(minSpeech)} seconds of speech are needed: record again and keep talking.</span>}
    </>
  );
  return (
    <>
      {confirmDialog}
      <header className="page-head">
        <div>
          <h1 className="page-title">My voice</h1>
          <p className="page-sub">Optional. With a voiceprint, Smriti can suggest your name when you speak in meetings you attend; a person always confirms it.</p>
        </div>
        <span className="page-art"><VoiceArt /></span>
      </header>
      <ErrorAlert error={error ?? consent.error ?? status.error} />

      <section className="clay card" aria-label="Status" style={{ marginBottom: 20 }}>
        <h2 className="card-title"><ShieldCheck size={19} /> Status</h2>
        {me?.enrolled ? (
          <>
            <p className="voice-status"><CheckCircle2 size={16} /> Enrolled on {formatDateTime(me.enrolled_at!)} (consent version {me.consent_version}).</p>
            {me.waiting_for_meeting ? (
              <p className="my-hint">
                Smriti now uses a better voice model. Your name will be suggested again once someone confirms you as a speaker in a
                meeting. You don't need to record again.
              </p>
            ) : (
              <p className="faint my-hint">
                {me.recordings === 0
                  ? "Made"
                  : `From ${me.recordings === 1 ? "1 recording" : `${me.recordings} recordings (different devices)`}${me.enrolled_seconds ? `, ${Math.round(me.enrolled_seconds)} s of speech` : ""}; refined`}{" "}
                from {me.learned_meetings} confirmed meeting{me.learned_meetings === 1 ? "" : "s"}. Nobody, including administrators, can see
                your voiceprint.
              </p>
            )}
            <button className="btn btn-sm btn-ghost delete-start" type="button" disabled={busy} onClick={() => void remove()}>
              <Trash2 size={14} /> Delete my voiceprint
            </button>
          </>
        ) : (
          <p className="voice-status"><Circle size={16} /> Not enrolled.</p>
        )}
        {working && <p className="faint my-hint" role="status">Your recording is being checked…</p>}
        {last?.status === "done" && (
          <p className="voice-status" role="status">
            <CheckCircle2 size={16} /> Last recording: <strong>{VERDICT[last.quality ?? "accepted"]}</strong>
            {last.quality_metrics?.speech_seconds != null ? ` (${Math.round(last.quality_metrics.speech_seconds)} s of speech)` : ""}. It was
            deleted once your voiceprint was made.
          </p>
        )}
        {last?.status === "failed" && (
          <p className="danger-text my-hint" role="alert">
            {last.error ?? `${last.quality ? VERDICT[last.quality] : "Could not be used"}.`} The recording was deleted; please record
            again.
          </p>
        )}
      </section>

      {me?.enrolled && (versions.data?.length ?? 0) > 1 && (
        <section className="clay card" aria-label="History" style={{ marginBottom: 20 }}>
          <h2 className="card-title"><History size={19} /> History</h2>
          <p className="faint my-hint">
            Each change to your voiceprint is kept as a version. If your name was suggested wrongly after a meeting, you can go back to an
            earlier one.
          </p>
          <ul className="voice-versions">
            {versions.data!.map((v) => (
              <li key={v.version} className="row" style={{ gap: 8, flexWrap: "wrap", alignItems: "center" }}>
                <span>
                  <strong>Version {v.version}</strong> · {CHANGE[v.change]}
                  {v.restored_version != null ? ` (version ${v.restored_version})` : ""} · {formatDateTime(v.created_at)}
                </span>
                {v.current ? (
                  <span className="faint">Current</span>
                ) : v.usable === false ? (
                  <span className="faint">Older voice model, not used</span>
                ) : (
                  <button className="btn btn-sm btn-ghost" type="button" disabled={busy} onClick={() => rollback(v)}>
                    <RotateCcw size={14} /> Go back to this version
                  </button>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}

      <section className="clay card" aria-label="Consent" style={{ marginBottom: 20 }}>
        <h2 className="card-title">Before you record</h2>
        <div className="voice-consent">{c?.text}</div>
        <label className="row" style={{ gap: 8, marginTop: 12, fontWeight: 800 }}>
          <input type="checkbox" checked={agreed} onChange={(e) => setAgreed(e.target.checked)} />
          I agree (version {c?.version})
        </label>
      </section>

      <section className="clay card" aria-label="Recording" style={{ marginBottom: 20 }}>
        <h2 className="card-title"><Mic2 size={19} /> {me?.enrolled ? "Record again" : "Record"} (about {Math.round(target)} seconds of talking)</h2>
        <p className="faint my-hint">Somewhere quiet, with the microphone you use for meetings. Talk; do not read.</p>
        <blockquote className="voice-reading">{c?.prompt}</blockquote>
        {activeKind === "replace" && live}
        <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
          {recording === "replace" ? (
            <button className="btn" type="button" onClick={stop}><Square size={15} /> Stop</button>
          ) : (
            <button className="btn btn-primary" type="button" disabled={!agreed || busy || working || !!recording || !!joining} onClick={() => void start("replace")}>
              {clip?.kind === "replace" ? <RotateCcw size={15} /> : <Mic2 size={15} />} {clip?.kind === "replace" ? "Record again" : "Start recording"}
            </button>
          )}
          {activeKind === "replace" && review}
          {joining === "replace" && <span className="faint my-hint" role="status">Preparing your recording…</span>}
        </div>
      </section>

      {canAdd && (
        <section className="clay card" aria-label="Second recording">
          <h2 className="card-title"><Laptop size={19} /> Optional: a second recording on another device</h2>
          <p className="faint my-hint">
            If you also join meetings from another device (a phone, or the laptop in a meeting room), open this page there and record
            once more. Smriti adds it to your voiceprint, so your name is suggested whichever microphone you use.
          </p>
          {activeKind === "add" && live}
          <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
            {recording === "add" ? (
              <button className="btn" type="button" onClick={stop}><Square size={15} /> Stop</button>
            ) : (
              <button className="btn" type="button" disabled={!agreed || busy || working || !!recording || !!joining} onClick={() => void start("add")}>
                <Plus size={15} /> {clip?.kind === "add" ? "Record again on this device" : "Record on this device"}
              </button>
            )}
            {activeKind === "add" && review}
            {joining === "add" && <span className="faint my-hint" role="status">Preparing your recording…</span>}
          </div>
        </section>
      )}
    </>
  );
}  // prettier-ignore
