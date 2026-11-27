import { CheckCircle2, Circle, Mic2, RotateCcw, ShieldCheck, Square, Trash2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import * as api from "../api/endpoints";
import type { VoiceStatus } from "../api/types";
import { Empty, ErrorAlert, Loading } from "../components/ui";
import { formatDateTime } from "../lib/format";
import { useAsync, useInterval } from "../lib/useAsync";

/** Opt-in voice enrollment (plan 10.12): about 30 seconds of reading, with explicit
 *  consent. The recording becomes a voiceprint on Eko's servers and is then deleted;
 *  the person sees only its status and can re-record or delete it at any time. */
export function VoicePage() {
  const consent = useAsync(() => api.getVoiceConsent(), []);
  const status = useAsync(() => api.getMyVoice(), []);
  const [current, setCurrent] = useState<VoiceStatus>();
  const [error, setError] = useState<string>();
  const [agreed, setAgreed] = useState(false);
  const [recording, setRecording] = useState(false);
  const [seconds, setSeconds] = useState(0);
  const [clip, setClip] = useState<Blob>();
  const [busy, setBusy] = useState(false);
  const recorder = useRef<MediaRecorder | null>(null);
  const chunks = useRef<Blob[]>([]);
  const stream = useRef<MediaStream | null>(null);
  const me = current ?? status.data;
  const working = me?.last_enrollment?.status === "pending";

  useInterval(() => setSeconds((s) => s + 1), 1000, recording);
  useInterval(() => void api.getMyVoice().then(setCurrent, () => undefined), 3000, !!working);
  useEffect(() => () => stream.current?.getTracks().forEach((t) => t.stop()), []);

  async function start() {
    setError(undefined);
    setClip(undefined);
    try {
      stream.current = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch {
      setError("The microphone could not be opened. Allow microphone access and try again.");
      return;
    }
    chunks.current = [];
    const rec = new MediaRecorder(stream.current);
    rec.ondataavailable = (e) => e.data.size && chunks.current.push(e.data);
    rec.onstop = () => {
      setClip(new Blob(chunks.current, { type: rec.mimeType || "audio/webm" }));
      stream.current?.getTracks().forEach((t) => t.stop());
    };
    recorder.current = rec;
    rec.start();
    setSeconds(0);
    setRecording(true);
  }

  function stop() {
    recorder.current?.stop();
    setRecording(false);
  }

  async function submit() {
    if (!clip || !consent.data) return;
    setBusy(true);
    setError(undefined);
    try {
      setCurrent(await api.enrollVoice(clip, consent.data.version));
      setClip(undefined);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    if (!window.confirm("Delete your voiceprint now? Smriti will stop suggesting your name.")) return;
    setBusy(true);
    try {
      setCurrent(await api.deleteMyVoice());
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  if (consent.loading || status.loading) return <Loading label="Loading" />;
  if (consent.data && !consent.data.enabled) {
    return (
      <div className="clay">
        <Empty icon={<Mic2 size={30} />} title="Voice enrollment is not switched on">
          An administrator has not configured it on this server yet.
        </Empty>
      </div>
    );
  }
  const minSeconds = consent.data?.min_seconds ?? 15;
  return (
    <>
      <header className="page-head">
        <div>
          <h1 className="page-title">My voice</h1>
          <p className="page-sub">Optional. With a voiceprint, Smriti can suggest your name when you speak in meetings you attend; a person always confirms it.</p>
        </div>
      </header>
      <ErrorAlert error={error ?? consent.error ?? status.error} />

      <section className="clay card" aria-label="Status" style={{ marginBottom: 20 }}>
        <h2 className="card-title"><ShieldCheck size={19} /> Status</h2>
        {me?.enrolled ? (
          <>
            <p className="voice-status"><CheckCircle2 size={16} /> Enrolled on {formatDateTime(me.enrolled_at!)} (consent version {me.consent_version}).</p>
            <p className="faint my-hint">
              Refined from {me.learned_meetings} confirmed meeting{me.learned_meetings === 1 ? "" : "s"}. Nobody, including administrators, can see your voiceprint.
            </p>
            <button className="btn btn-sm btn-ghost delete-start" type="button" disabled={busy} onClick={() => void remove()}>
              <Trash2 size={14} /> Delete my voiceprint
            </button>
          </>
        ) : (
          <p className="voice-status"><Circle size={16} /> Not enrolled.</p>
        )}
        {me?.last_enrollment?.status === "pending" && <p className="faint my-hint" role="status">Your recording is being processed…</p>}
        {me?.last_enrollment?.status === "failed" && (
          <p className="danger-text my-hint" role="alert">The last recording could not be used: {me.last_enrollment.error}</p>
        )}
      </section>

      <section className="clay card" aria-label="Consent" style={{ marginBottom: 20 }}>
        <h2 className="card-title">Before you record</h2>
        <div className="voice-consent">{consent.data?.text}</div>
        <label className="row" style={{ gap: 8, marginTop: 12, fontWeight: 800 }}>
          <input type="checkbox" checked={agreed} onChange={(e) => setAgreed(e.target.checked)} />
          I agree (version {consent.data?.version})
        </label>
      </section>

      <section className="clay card" aria-label="Recording">
        <h2 className="card-title"><Mic2 size={19} /> {me?.enrolled ? "Re-record" : "Record"} (about 30 seconds)</h2>
        <p className="faint my-hint">Read both paragraphs aloud at your normal pace, somewhere quiet.</p>
        <blockquote className="voice-reading" lang="hi">{consent.data?.reading.hi}</blockquote>
        <blockquote className="voice-reading" lang="en">{consent.data?.reading.en}</blockquote>
        {recording && (
          <p className="recording-indicator" role="status" aria-live="polite">
            <span className="rec-dot" /> Recording · {seconds} s
          </p>
        )}
        <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
          {!recording ? (
            <button className="btn btn-primary" type="button" disabled={!agreed || busy || working} onClick={() => void start()}>
              {clip ? <RotateCcw size={15} /> : <Mic2 size={15} />} {clip ? "Record again" : "Start recording"}
            </button>
          ) : (
            <button className="btn" type="button" onClick={stop}><Square size={15} /> Stop</button>
          )}
          {clip && !recording && (
            <>
              <audio controls src={URL.createObjectURL(clip)} aria-label="Your recording" />
              <button className="btn btn-primary" type="button" disabled={busy || !agreed || seconds < minSeconds}
                      onClick={() => void submit()}>
                Use this recording
              </button>
              {seconds < minSeconds && <span className="faint my-hint">At least {Math.round(minSeconds)} seconds are needed.</span>}
            </>
          )}
        </div>
      </section>
    </>
  );
}  // prettier-ignore
