import { Mic, MicOff, Square, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";

import * as api from "../api/endpoints";
import { ApiError } from "../api/client";
import type { VoiceCommand, VoiceCommandStatus } from "../api/types";
import { type Expect, listenOnce, speak, stopSpeaking } from "../lib/voice";

/** Ask the voice panel to start its dialogue (from the assistant's mic, or a page). */
export const VOICE_EVENT = "smriti:voice";
const OFFERED = "smriti:voice-offered";

type Line = { who: "smriti" | "you"; text: string; ms?: number };
type State = "idle" | "speaking" | "listening" | "thinking";

class Stop extends Error {}

/** Talk to Smriti (plans 18.10, 18.11, 18.13). When the app opens, a panel offers a big
 *  "Talk to Smriti" button (browsers need one tap before the microphone). Then Smriti
 *  asks whether to record, the meeting's name and in the room or online, repeats both
 *  and starts on a spoken or tapped yes; no closes it. It listens only right after it
 *  asks, with a clear listening state, and everything it says is also shown as text.
 *  Voice can be turned off in Settings > Voice. */
export function VoicePanel() {
  const navigate = useNavigate();
  const [status, setStatus] = useState<VoiceCommandStatus | null>(null);
  const [open, setOpen] = useState(false);
  const [lines, setLines] = useState<Line[]>([]);
  const [state, setState] = useState<State>("idle");
  const [level, setLevel] = useState(0);
  const [pending, setPending] = useState<{ text: string; resolve: (yes: boolean) => void } | null>(null);
  const abort = useRef<AbortController | null>(null);
  const running = useRef(false);

  useEffect(() => {
    let alive = true;
    api
      .getVoiceCommandStatus()
      .then((s) => {
        if (!alive) return;
        setStatus(s);
        if (s.enabled && s.available && !sessionStorage.getItem(OFFERED)) {
          sessionStorage.setItem(OFFERED, "1");
          setOpen(true);
        }
      })
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, []);

  const add = (line: Line) => setLines((all) => [...all.slice(-11), line]);

  const say = useCallback(async (text: string) => {
    add({ who: "smriti", text });
    setState("speaking");
    await speak(text);
    setState("idle");
  }, []);

  /** Say something, then listen once for the answer. */
  const ask = useCallback(
    async (question: string, expect: Expect, tries = 2): Promise<VoiceCommand> => {
      for (let attempt = 0; attempt <= tries; attempt++) {
        await say(attempt === 0 ? question : `Sorry, I did not catch that. ${question}`);
        const controller = new AbortController();
        abort.current = controller;
        setState("listening");
        const heard = await listenOnce({ signal: controller.signal, onLevel: (l) => setLevel(l) });
        setLevel(0);
        if (controller.signal.aborted) throw new Stop();
        if (!heard.wav) continue;
        setState("thinking");
        try {
          const cmd = await api.sendVoiceCommand(heard.wav, expect, false, controller.signal);
          if (cmd.text) add({ who: "you", text: cmd.text, ms: cmd.total_ms });
          setState("idle");
          if (cmd.heard.intent === "unclear") continue;
          return cmd;
        } catch (err) {
          setState("idle");
          if (controller.signal.aborted) throw new Stop();
          await say(err instanceof ApiError ? err.message : "Something went wrong. Please try again or type.");
          throw new Stop();
        }
      }
      await say("I could not understand. You can tap the mic to try again, or type.");
      throw new Stop();
    },
    [say],
  );

  /** A change: confirmed both spoken and on screen. */
  const confirm = useCallback(
    async (text: string): Promise<boolean> => {
      const onScreen = new Promise<boolean>((resolve) => setPending({ text, resolve }));
      const spoken = ask(`${text}? Say yes or no.`, "yes_no").then((c) => {
        if (c.heard.intent === "yes") return true;
        if (c.heard.intent === "no" || c.heard.intent === "cancel") return false;
        return null;
      });
      const answer = await Promise.race([onScreen, spoken.catch(() => null)]);
      abort.current?.abort();
      setPending(null);
      return answer === true;
    },
    [ask],
  );

  const startRecording = useCallback(
    async (known: Record<string, string> = {}) => {
      let name = known.name ?? "";
      let where = known.meeting_type ?? "";
      if (!name) {
        const c = await ask("What is the meeting's name?", "meeting_name");
        if (c.heard.intent === "cancel") return say("Okay, cancelled.");
        name = c.heard.slots.name ?? c.text;
      }
      if (!where) {
        const c = await ask("Is it in the room, or online?", "meeting_type");
        if (c.heard.intent === "cancel") return say("Okay, cancelled.");
        where = c.heard.slots.meeting_type ?? "";
      }
      if (where === "online") {
        return say(
          "Online meetings are recorded with the Smriti desktop app. Here in the browser I can record meetings in the room.",
        );
      }
      const card = await api.proposeVoiceAction("start_recording", { title: name, meeting_type: "in_room" });
      if (card.status !== "awaiting_confirmation" || !card.approval_id) {
        return say(card.error ?? "I could not start that recording.");
      }
      if (!(await confirm(`Recording “${name}”, in the room. Shall I start`))) {
        await api.decideApproval(card.approval_id, "reject");
        return say("Okay, I did not start it.");
      }
      const done = await api.decideApproval(card.approval_id, "approve");
      const target = (done.result as { navigate?: string } | null)?.navigate;
      if (!target) return say(done.error ?? "I could not start that recording.");
      await say("Starting. Please confirm the recording notice on the screen.");
      setOpen(false);
      navigate(target);
    },
    [ask, confirm, say, navigate],
  );

  const talk = useCallback(
    async (start?: { intent?: string; slots?: Record<string, string> }) => {
      if (running.current) return;
      running.current = true;
      setOpen(true);
      try {
        if (start?.intent === "start_recording") {
          await startRecording(start.slots);
          return;
        }
        const c = await ask("Do you want to start recording?", "yes_no");
        if (c.heard.intent === "yes") await startRecording();
        else if (c.heard.intent === "start_recording") await startRecording(c.heard.slots);
        else if (c.heard.intent === "assistant") {
          window.dispatchEvent(new CustomEvent("smriti:assistant-voice", { detail: { text: c.text } }));
          setOpen(false);
        } else {
          await say("Okay.");
          setOpen(false);
        }
      } catch (err) {
        if (!(err instanceof Stop)) await say("Something went wrong. You can try again.");
      } finally {
        running.current = false;
        setState("idle");
      }
    },
    [ask, say, startRecording],
  );

  useEffect(() => {
    const onVoice = (e: Event) => void talk((e as CustomEvent).detail ?? undefined);
    window.addEventListener(VOICE_EVENT, onVoice);
    return () => window.removeEventListener(VOICE_EVENT, onVoice);
  }, [talk]);

  function close() {
    abort.current?.abort();
    stopSpeaking();
    pending?.resolve(false);
    setOpen(false);
  }

  if (!open || !status?.enabled) return null;
  const listening = state === "listening";
  return (
    <div className="voice-panel clay" role="dialog" aria-label="Talk to Smriti">
      <div className="row" style={{ justifyContent: "space-between" }}>
        <strong>Talk to Smriti</strong>
        <button type="button" className="btn btn-ghost btn-sm" onClick={close} aria-label="Close">
          <X size={16} />
        </button>
      </div>
      {!status.available && <p className="faint">{status.reason}</p>}
      {lines.length === 0 ? (
        <>
          <button
            type="button"
            className="btn btn-primary voice-big"
            disabled={!status.available}
            onClick={() => void talk()}
          >
            <Mic size={28} aria-hidden /> Talk to Smriti
          </button>
          <p className="faint">
            Smriti listens only after it asks you something. Your voice is recognized on Eko&apos;s own servers and
            never stored. <Link to="/settings/voice">Turn voice off</Link>
          </p>
        </>
      ) : (
        <ol className="voice-lines" aria-live="polite">
          {lines.map((l, i) => (
            <li key={i} className={l.who === "you" ? "voice-you" : "voice-smriti"}>
              <span className="faint">{l.who === "you" ? "You" : "Smriti"}:</span> {l.text}
              {l.ms !== undefined && <span className="faint"> · {(l.ms / 1000).toFixed(1)} s</span>}
            </li>
          ))}
        </ol>
      )}
      {pending && (
        <div className="assistant-confirm" role="group" aria-label={`Confirm: ${pending.text}`}>
          <p className="assistant-confirm-title">{pending.text}?</p>
          <div className="row" style={{ gap: 8 }}>
            <button type="button" className="btn btn-sm btn-primary" onClick={() => pending.resolve(true)}>
              Confirm
            </button>
            <button type="button" className="btn btn-sm btn-ghost" onClick={() => pending.resolve(false)}>
              Cancel
            </button>
          </div>
        </div>
      )}
      <div className="voice-state" aria-live="assertive">
        {listening ? (
          <>
            <span className="voice-dot" style={{ transform: `scale(${1 + Math.min(level, 1) * 0.4})` }} aria-hidden />
            Listening…
            <button type="button" className="btn btn-sm btn-ghost" onClick={() => abort.current?.abort()}>
              <Square size={14} /> Stop listening
            </button>
          </>
        ) : state === "thinking" ? (
          "Understanding…"
        ) : state === "speaking" ? (
          "Speaking…"
        ) : lines.length > 0 ? (
          <button type="button" className="btn btn-sm" onClick={() => void talk()} disabled={!status.available}>
            <Mic size={14} /> Tap to talk
          </button>
        ) : (
          <span className="faint">
            <MicOff size={14} aria-hidden /> Not listening
          </span>
        )}
      </div>
    </div>
  );
}
