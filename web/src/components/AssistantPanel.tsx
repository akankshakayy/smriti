import { Loader2, Mic, SendHorizonal, Sparkles, Square, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import {
  decideApproval,
  getAssistantMessage,
  getVoiceCommandStatus,
  listAssistantMessages,
  sendAssistantMessage,
  sendVoiceCommand,
} from "../api/endpoints";
import type { VoiceCommand } from "../api/types";
import { type Expect, listenOnce, quotedTitle, sameName, speak, stopSpeaking } from "../lib/voice";
import { VOICE_EVENT } from "./VoicePanel";
import type { AssistantAction, AssistantMessage } from "../api/types";
import { errorMessage } from "../api/client";
import { useInterval } from "../lib/useAsync";
import { toast } from "../lib/toast";
import { AssistantActionCard, afterConfirmed } from "./AssistantActions";

const THREAD_KEY = "smriti.assistant.thread";
/** What the assistant says back, spoken and shown (18.12). */
export function spokenReply(m: AssistantMessage): string {
  const parts = [m.say, ...m.answer.map((a) => a.text), m.follow_up, m.error].filter(Boolean) as string[];
  return parts.join(" ").replace(/\s+/g, " ").trim().slice(0, 600) || "Done.";
}
const SUGGESTIONS = [
  "How do I record a meeting?",
  "Open my action points",
  "Voice enroll kaise karu?",
  "मेरी पिछली मीटिंग खोलो",
];
// Tools whose only result is a page to open: opened at once when they finish.
const OPENS = new Set(["open_page", "open_meeting", "search_meetings"]);

function storedThread(): string | null {
  try {
    return sessionStorage.getItem(THREAD_KEY);
  } catch {
    return null;
  }
}

/** The Smriti Assistant (plans 11.7, 11.8): on every page it explains the app from the
 *  app guide and does things for the person with their own permissions. A change is a
 *  card with exactly what will run; nothing happens until they tap Confirm. The panel
 *  is a dialog on desktop and full screen on phones. */
export function AssistantPanel() {
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const [messages, setMessages] = useState<AssistantMessage[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const location = useLocation();
  const navigate = useNavigate();
  const opened = useRef(new Set<string>());
  const input = useRef<HTMLTextAreaElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const opener = useRef<HTMLButtonElement>(null);
  const pending = messages.some((m) => m.status === "pending");

  const loaded = useRef(false);
  useEffect(() => {
    if (!open) return;
    input.current?.focus();
    // This tab's earlier chat comes back after a reload (only the writer's own).
    const thread = storedThread();
    if (loaded.current || !thread) return;
    loaded.current = true;
    void listAssistantMessages(thread)
      .then((earlier) => setMessages((now) => (now.length ? now : earlier)))
      .catch(() => undefined);
  }, [open]);

  useEffect(() => {
    const el = list.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [messages]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setOpen(false);
        opener.current?.focus();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  const closeOnPhone = useCallback(() => setOpen(window.matchMedia("(min-width: 901px)").matches), []);

  const refresh = useCallback(
    async (id: string) => {
      const fresh = await getAssistantMessage(id);
      setMessages((all) => all.map((x) => (x.id === fresh.id ? fresh : x)));
      // "Open my action points": go there as soon as the answer is in (once).
      const [only] = fresh.actions ?? [];
      if (fresh.status !== "pending" && fresh.actions?.length === 1 && only.status === "done" && OPENS.has(only.tool) && only.navigate && !opened.current.has(fresh.id)) {
        opened.current.add(fresh.id);
        navigate(only.navigate);
        closeOnPhone();
      }
      return fresh;
    },
    [navigate, closeOnPhone],
  );

  const poll = useCallback(() => {
    for (const m of messages.filter((x) => x.status === "pending")) {
      void refresh(m.id).catch(() => undefined);
    }
  }, [messages, refresh]);

  const decided = useCallback(
    async (messageId: string, action: AssistantAction, typedTitle: string) => {
      const fresh = await refresh(messageId);
      const now = fresh.actions?.find((a) => a.approval_id === action.approval_id);
      if (!now || now.status !== "done") return;
      const said = await afterConfirmed(now, typedTitle, (path) => {
        navigate(path);
        closeOnPhone();
      });
      if (said ?? now.done) toast(said ?? now.done ?? "Done.");
    },
    [refresh, navigate, closeOnPhone],
  );
  useInterval(poll, 1500, open && pending);

  // --- Voice (18.12): everything the chat does, by voice. Listens only after a tap
  // or right after it asks; audio goes to Smriti's on-prem recognizer only.
  const [voiceOn, setVoiceOn] = useState(false);
  const [listening, setListening] = useState(false);
  const [level, setLevel] = useState(0);
  const listenAbort = useRef<AbortController | null>(null);
  const spokenIds = useRef(new Set<string>());
  const handled = useRef(new Set<string>());
  useEffect(() => {
    getVoiceCommandStatus()
      .then((v) => setVoiceOn(v.enabled && v.available))
      .catch(() => setVoiceOn(false));
  }, []);

  const hear = useCallback(async (expect: Expect): Promise<VoiceCommand | null> => {
    for (let attempt = 0; attempt < 2; attempt++) {
      const controller = new AbortController();
      listenAbort.current = controller;
      setListening(true);
      const heard = await listenOnce({ signal: controller.signal, onLevel: setLevel });
      setListening(false);
      setLevel(0);
      if (controller.signal.aborted || !heard.wav) return null;
      try {
        const cmd = await sendVoiceCommand(heard.wav, expect, false, controller.signal);
        if (cmd.heard.intent !== "unclear" && cmd.text) return cmd;
      } catch (e) {
        setError(errorMessage(e, "I could not hear that. Please type instead."));
        return null;
      }
      if (attempt === 0) await speak("Sorry, I did not catch that. Please say it again.");
    }
    return null;
  }, []);

  /** A change asked for by voice: confirmed spoken and on screen. Deleting needs the
   *  meeting's name, not just yes; anything unclear leaves the card for a tap. */
  const confirmByVoice = useCallback(
    async (messageId: string, action: AssistantAction) => {
      if (!action.approval_id || handled.current.has(action.approval_id)) return;
      handled.current.add(action.approval_id);
      if (action.needs_title) {
        const title = quotedTitle(action.title) ?? "";
        await speak(`${action.title}. This cannot be undone. To delete it, say the meeting's name.`);
        const cmd = await hear("meeting_name");
        if (!cmd || cmd.heard.intent === "cancel" || cmd.heard.intent === "no") {
          await speak("Okay, nothing was deleted.");
          return;
        }
        if (!title || !sameName(cmd.heard.slots.name ?? cmd.text, title)) {
          await speak("That is not the meeting's name, so nothing was deleted. You can type the name on the card.");
          return;
        }
        await decideApproval(action.approval_id, "approve", { ...(action.arguments ?? {}), confirm_title: title });
        await decided(messageId, action, title);
        return;
      }
      await speak(`${action.title}. Shall I do it? Say yes or no.`);
      const cmd = await hear("yes_no");
      if (cmd?.heard.intent === "yes") {
        await decideApproval(action.approval_id, "approve");
        await decided(messageId, action, "");
      } else if (cmd && (cmd.heard.intent === "no" || cmd.heard.intent === "cancel")) {
        await decideApproval(action.approval_id, "reject");
        await refresh(messageId);
        await speak("Okay, I did not do it.");
      } else {
        await speak("I left it on the screen. Tap Confirm or Cancel.");
      }
    },
    [hear, decided, refresh],
  );

  // Speak a voice question's answer once it is in, then confirm by voice.
  useEffect(() => {
    for (const m of messages) {
      if (!spokenIds.current.has(m.id) || m.status === "pending") continue;
      spokenIds.current.delete(m.id);
      void (async () => {
        await speak(spokenReply(m));
        const waiting = (m.actions ?? []).find((a) => a.status === "awaiting_confirmation");
        if (waiting) await confirmByVoice(m.id, waiting);
      })();
    }
  }, [messages, confirmByVoice]);

  async function talk(text?: string) {
    stopSpeaking();
    let said = text;
    if (!said) {
      const cmd = await hear("nothing");
      if (!cmd) return;
      if (cmd.heard.intent === "start_recording") {
        // The recording dialogue (name, in the room or online, repeat, confirm).
        window.dispatchEvent(new CustomEvent(VOICE_EVENT, { detail: { intent: cmd.heard.intent, slots: cmd.heard.slots } }));
        return;
      }
      said = cmd.text;
    }
    const sent = await send(said);
    if (sent) spokenIds.current.add(sent.id);
  }

  // The Talk to Smriti panel hands over anything that is not about recording.
  useEffect(() => {
    const onVoice = (e: Event) => {
      const text = (e as CustomEvent<{ text?: string }>).detail?.text;
      if (!text) return;
      setOpen(true);
      void talk(text);
    };
    window.addEventListener("smriti:assistant-voice", onVoice);
    return () => window.removeEventListener("smriti:assistant-voice", onVoice);
  });

  async function send(question: string): Promise<AssistantMessage | null> {
    const body = question.trim();
    if (!body || sending) return null;
    setSending(true);
    setError(null);
    try {
      const sent = await sendAssistantMessage({ text: body, page: location.pathname, thread_id: storedThread() });
      try {
        sessionStorage.setItem(THREAD_KEY, sent.thread_id);
      } catch {
        /* private mode: the chat simply starts afresh next time */
      }
      setMessages((all) => [...all, sent]);
      setText("");
      return sent;
    } catch (e) {
      setError(errorMessage(e, "Could not send. Please try again."));
      return null;
    } finally {
      setSending(false);
    }
  }

  return (
    <>
      <button
        ref={opener}
        type="button"
        className="assistant-fab"
        aria-label="Smriti Assistant: help and actions"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        <Sparkles size={22} aria-hidden />
        <span className="assistant-fab-label">Assistant</span>
      </button>
      {open && (
        <section className="assistant-panel clay" role="dialog" aria-modal="false" aria-label="Smriti Assistant">
          <header className="assistant-head">
            <div>
              <h2 className="card-title">Smriti Assistant</h2>
              <p className="faint">Ask how the app works, or tell me what to do. English, हिंदी or Hinglish.</p>
            </div>
            <button type="button" className="btn btn-icon btn-ghost" aria-label="Close the assistant" onClick={() => setOpen(false)}>
              <X size={18} />
            </button>
          </header>
          <div className="assistant-list" ref={list} aria-live="polite">
            {messages.length === 0 && (
              <div className="assistant-suggestions">
                {SUGGESTIONS.map((s) => (
                  <button key={s} type="button" className="chip" onClick={() => void send(s)}>
                    {s}
                  </button>
                ))}
              </div>
            )}
            {messages.map((m) => (
              <div key={m.id} className="assistant-turn">
                <p className="assistant-you">{m.text}</p>
                <AssistantAnswer message={m} onNavigate={closeOnPhone} onDecided={(a, t) => decided(m.id, a, t)} />
              </div>
            ))}
          </div>
          {listening && (
            <p className="assistant-listening" aria-live="assertive">
              <span className="voice-dot" aria-hidden /> Listening… speak now
            </p>
          )}
          {error && (
            <p className="danger-text" role="alert">
              {error}
            </p>
          )}
          <form
            className="assistant-form"
            onSubmit={(e) => {
              e.preventDefault();
              void send(text);
            }}
          >
            <textarea
              ref={input}
              className="input"
              rows={2}
              maxLength={2000}
              value={text}
              placeholder="Ask, or tell me what to do…"
              aria-label="Your message to the assistant"
              onChange={(e) => setText(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  void send(text);
                }
              }}
            />
            {voiceOn &&
              (listening ? (
                <button
                  type="button"
                  className="btn btn-icon btn-vermillion"
                  aria-label="Stop listening"
                  onClick={() => listenAbort.current?.abort()}
                  style={{ transform: `scale(${1 + level * 0.3})` }}
                >
                  <Square size={18} />
                </button>
              ) : (
                <button type="button" className="btn btn-icon" aria-label="Speak to the assistant" disabled={sending} onClick={() => void talk()}>
                  <Mic size={18} />
                </button>
              ))}
            <button type="submit" className="btn btn-primary btn-icon" aria-label="Send" disabled={sending || !text.trim()}>
              {sending ? <Loader2 size={18} className="spin" /> : <SendHorizonal size={18} />}
            </button>
          </form>
        </section>
      )}
    </>
  );
}

function AssistantAnswer({
  message,
  onNavigate,
  onDecided,
}: {
  message: AssistantMessage;
  onNavigate: () => void;
  onDecided: (action: AssistantAction, typedTitle: string) => Promise<void>;
}) {
  if (message.status === "pending") {
    return (
      <p className="assistant-reply faint">
        <Loader2 size={14} className="spin" aria-hidden /> Working on it…
      </p>
    );
  }
  if (message.status === "stopped" || message.status === "failed") {
    return <p className="assistant-reply danger-text">{message.error ?? "The assistant could not answer."}</p>;
  }
  const actions = message.actions ?? [];
  if (message.mode && message.mode !== "help" && (message.say || actions.length)) {
    return (
      <div className="assistant-reply">
        {message.say && <p>{message.say}</p>}
        {actions.map((a, i) => (
          <AssistantActionCard key={`${a.tool}-${a.approval_id ?? i}`} action={a} onNavigate={onNavigate} onDecided={onDecided} />
        ))}
      </div>
    );
  }
  if (message.status === "unknown") {
    return (
      <p className="assistant-reply">
        I don&apos;t know that from the app guide. Try Settings &gt; Help, or ask in other words.
      </p>
    );
  }
  const links = new Map(message.answer.flatMap((a) => a.sections).map((s) => [s.link + s.id, s]));
  return (
    <div className="assistant-reply">
      <ol className="assistant-steps">
        {message.answer.map((a, i) => (
          <li key={i}>{a.text}</li>
        ))}
      </ol>
      {message.follow_up && <p className="faint">{message.follow_up}</p>}
      <div className="assistant-links">
        {[...links.values()].map((s) => (
          <Link key={s.link + s.id} to={s.link} className="chip" onClick={onNavigate}>
            {s.title}
          </Link>
        ))}
      </div>
    </div>
  );
}
