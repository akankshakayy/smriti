import { Mic, MicOff } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import * as api from "../api/endpoints";
import { listenOnce } from "../lib/voice";

/** "Smriti, stop recording" during a recording (plans 18.11, 18.13).
 *
 *  While a meeting is being recorded Smriti never speaks. It listens to the recording's
 *  own microphone only for a short phrase standing on its own (under 3 seconds, a
 *  pause before and after); longer talk is the meeting and is never sent. The phrase
 *  goes to Smriti's on-prem recognizer, which answers only to "Smriti, stop recording"
 *  (everything else is dropped there, not even shown). Then the stop is confirmed on
 *  screen (tap, or a spoken yes), through the assistant's stop_recording tool. A visible
 *  line says this is on, and one tap turns it off for this recording. */
export function VoiceStop({ stream, onStop }: { stream: MediaStream; onStop: () => void }) {
  const [enabled, setEnabled] = useState<boolean | null>(null);
  const [asking, setAsking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const stopped = useRef(false);
  const abort = useRef<AbortController | null>(null);

  useEffect(() => {
    api
      .getVoiceCommandStatus()
      .then((s) => setEnabled(s.enabled && s.available))
      .catch(() => setEnabled(false));
  }, []);

  useEffect(() => {
    if (!enabled || asking) return;
    stopped.current = false;
    const controller = new AbortController();
    abort.current = controller;
    void (async () => {
      while (!controller.signal.aborted) {
        const heard = await listenOnce({
          stream,
          signal: controller.signal,
          startTimeoutMs: 30000,
          endSilenceMs: 700,
          maxMs: 4000,
          dropLongerMs: 3000,
        });
        if (controller.signal.aborted) return;
        if (!heard.wav) continue;
        try {
          const cmd = await api.sendVoiceCommand(heard.wav, "nothing", true, controller.signal);
          if (cmd.heard.intent === "stop_recording") {
            setAsking(true);
            return;
          }
        } catch {
          await new Promise((r) => setTimeout(r, 5000)); // recognizer busy or offline
        }
      }
    })();
    return () => controller.abort();
  }, [enabled, asking, stream]);

  async function confirmStop() {
    if (stopped.current) return;
    stopped.current = true;
    setError(null);
    try {
      const card = await api.proposeVoiceAction("stop_recording", {});
      if (!card.approval_id) throw new Error(card.error ?? "could not stop");
      await api.decideApproval(card.approval_id, "approve");
      onStop();
    } catch (err) {
      stopped.current = false;
      setError((err as Error).message);
    }
  }

  // A spoken yes or no while the question is on screen (no speaking: a recording runs).
  useEffect(() => {
    if (!asking) return;
    const controller = new AbortController();
    void (async () => {
      const heard = await listenOnce({ stream, signal: controller.signal, startTimeoutMs: 8000, maxMs: 3000 });
      if (controller.signal.aborted || !heard.wav) return;
      try {
        const cmd = await api.sendVoiceCommand(heard.wav, "yes_no", false, controller.signal);
        if (cmd.heard.intent === "yes") void confirmStop();
        else if (cmd.heard.intent === "no" || cmd.heard.intent === "cancel") setAsking(false);
      } catch {
        // The buttons still work.
      }
    })();
    return () => controller.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [asking, stream]);

  if (!enabled) return null;
  if (asking) {
    return (
      <div className="assistant-confirm" role="alertdialog" aria-label="Stop the recording?">
        <p className="assistant-confirm-title">Stop the recording?</p>
        <p className="faint" style={{ margin: 0 }}>
          Tap, or say yes or no.
        </p>
        {error && (
          <p className="danger-text" role="alert">
            {error}
          </p>
        )}
        <div className="row" style={{ gap: 8 }}>
          <button type="button" className="btn btn-sm btn-vermillion" onClick={() => void confirmStop()}>
            Stop recording
          </button>
          <button type="button" className="btn btn-sm btn-ghost" onClick={() => setAsking(false)}>
            Keep recording
          </button>
        </div>
      </div>
    );
  }
  return (
    <p className="faint row" style={{ gap: 6, margin: "6px 0 0" }}>
      <Mic size={14} aria-hidden /> Say “Smriti, stop recording” to stop.
      <button
        type="button"
        className="btn btn-sm btn-ghost"
        onClick={() => {
          abort.current?.abort();
          setEnabled(false);
        }}
      >
        <MicOff size={14} /> Turn off
      </button>
    </p>
  );
}
