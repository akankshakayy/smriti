import { HelpCircle, Loader2, SendHorizonal, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { getAssistantMessage, listAssistantMessages, sendAssistantMessage } from "../api/endpoints";
import type { AssistantMessage } from "../api/types";
import { errorMessage } from "../api/client";
import { useInterval } from "../lib/useAsync";

const THREAD_KEY = "smriti.assistant.thread";
const SUGGESTIONS = [
  "How do I record a meeting?",
  "Voice enroll kaise karu?",
  "मीटिंग शेयर कैसे करें?",
  "What does this page do?",
];

function storedThread(): string | null {
  try {
    return sessionStorage.getItem(THREAD_KEY);
  } catch {
    return null;
  }
}

/** The Smriti Assistant (plan 11.7): help on every page, answered from the app guide
 *  with links to the page. The panel is a dialog on desktop and full screen on phones. */
export function AssistantPanel() {
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const [messages, setMessages] = useState<AssistantMessage[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const location = useLocation();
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

  const poll = useCallback(() => {
    for (const m of messages.filter((x) => x.status === "pending")) {
      void getAssistantMessage(m.id)
        .then((fresh) => setMessages((all) => all.map((x) => (x.id === fresh.id ? fresh : x))))
        .catch(() => undefined);
    }
  }, [messages]);
  useInterval(poll, 1500, open && pending);

  async function send(question: string) {
    const body = question.trim();
    if (!body || sending) return;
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
    } catch (e) {
      setError(errorMessage(e, "Could not send. Please try again."));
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
        aria-label="Smriti Assistant: help with the app"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        <HelpCircle size={22} aria-hidden />
        <span className="assistant-fab-label">Help</span>
      </button>
      {open && (
        <section className="assistant-panel clay" role="dialog" aria-modal="false" aria-label="Smriti Assistant">
          <header className="assistant-head">
            <div>
              <h2 className="card-title">Smriti Assistant</h2>
              <p className="faint">How the app works, in English, Hindi or Hinglish.</p>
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
                <AssistantAnswer message={m} onNavigate={() => setOpen(window.matchMedia("(min-width: 901px)").matches)} />
              </div>
            ))}
          </div>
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
              placeholder="Ask how to do something…"
              aria-label="Your question"
              onChange={(e) => setText(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  void send(text);
                }
              }}
            />
            <button type="submit" className="btn btn-primary btn-icon" aria-label="Send" disabled={sending || !text.trim()}>
              {sending ? <Loader2 size={18} className="spin" /> : <SendHorizonal size={18} />}
            </button>
          </form>
        </section>
      )}
    </>
  );
}

function AssistantAnswer({ message, onNavigate }: { message: AssistantMessage; onNavigate: () => void }) {
  if (message.status === "pending") {
    return (
      <p className="assistant-reply faint">
        <Loader2 size={14} className="spin" aria-hidden /> Looking it up…
      </p>
    );
  }
  if (message.status === "unknown") {
    return (
      <p className="assistant-reply">
        I don&apos;t know that from the app guide. Try Settings &gt; Help, or ask in other words.
      </p>
    );
  }
  if (message.status !== "answered") {
    return <p className="assistant-reply danger-text">{message.error ?? "The assistant could not answer."}</p>;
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
