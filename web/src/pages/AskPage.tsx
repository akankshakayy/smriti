import { Copy, HelpCircle, Layers, Lock, MessageCircleQuestion, Send, ShieldAlert, Sparkles } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import * as api from "../api/endpoints";
import type { AnswerSource, Citation, Conversation, Question, SwitchableSource } from "../api/types";
import { Freshness } from "../components/Freshness";
import { SourcesButton } from "../components/SourcesButton";
import { ErrorAlert, Loading } from "../components/ui";
import { formatDateTime, formatTimestamp } from "../lib/format";
import { useAsync, useInterval } from "../lib/useAsync";
import { usePageTitle } from "../lib/title";
import { toast } from "../lib/toast";

const SOURCES: { key: SwitchableSource; label: string }[] = [
  { key: "glossary", label: "Glossary" },
  { key: "people", label: "People" },
  { key: "workspace_notes", label: "Team notes" },
  { key: "pinned_meetings", label: "Pinned meetings" },
];

const SOURCE_LABEL: Record<string, string> = {
  search_chunk: "Meeting passage",
  transcript_segment: "Transcript line",
  context_summary_point: "Meeting summary point",
  glossary_term: "Glossary",
  person: "People directory",
  pinned_note: "Team note",
  conversation: "Pinned meeting",
  document_chunk: "Document",
  question: "Your question",
};

const working = (q: Question | undefined) => q?.status === "pending" || q?.status === "running";

export function AskPage() {
  usePageTitle("Ask");
  const [params, setParams] = useSearchParams();
  const scope = params.get("conversation");
  const openId = params.get("q");
  // My Smriti's "my work" scope (plan 14.8): only meetings I own, spoke in, or where
  // my action points come from.
  const [mine, setMine] = useState(params.get("scope") === "mine");
  const [text, setText] = useState("");
  const [off, setOff] = useState<Set<SwitchableSource>>(new Set());
  // Meetings switched off for the next question (plan 14.5).
  const [offMeetings, setOffMeetings] = useState<Set<string>>(new Set());
  const [question, setQuestion] = useState<Question>();
  const [error, setError] = useState<Error>();
  const [sending, setSending] = useState(false);
  const recent = useAsync(() => api.listQuestions(), []);

  // Open a question from the URL (?q=<id>), e.g. one from the recent list.
  useEffect(() => {
    if (!openId || question?.id === openId) return;
    api.getQuestion(openId).then(setQuestion, setError);
  }, [openId, question?.id]);

  const poll = useCallback(() => {
    if (!question) return;
    api
      .getQuestion(question.id)
      .then((q) => {
        setQuestion(q);
        if (!working(q)) void recent.reload();
      })
      .catch(setError);
  }, [question, recent]);
  useInterval(poll, 2000, working(question));

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    const q = text.trim();
    if (q.length < 3) return;
    setSending(true);
    setError(undefined);
    try {
      const asked = await api.askQuestion({
        question: q, conversation_id: scope, exclude_sources: [...off],
        exclude_conversation_ids: scope ? [] : [...offMeetings],
        scope: !scope && mine ? "mine" : "all",
      });
      setQuestion(asked);
      setParams(
        scope ? { conversation: scope, q: asked.id } : { q: asked.id, ...(mine ? { scope: "mine" } : {}) },
        { replace: true },
      );
      void recent.reload();
    } catch (err) {
      setError(err as Error);
    } finally {
      setSending(false);
    }
  }

  const toggle = (key: SwitchableSource) =>
    setOff((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });

  return (
    <>
      <header className="page-head">
        <div>
          <h1 className="page-title">Ask your meetings</h1>
          <p className="page-sub">
            Answers come only from meetings you can open, and every statement shows the lines it rests on.
          </p>
        </div>
      </header>

      <form className="clay ask-form" onSubmit={submit}>
        {scope && (
          <div className="pill pill-violet" style={{ marginBottom: 10 }}>
            About one meeting · <Link to={`/conversations/${scope}`}>open it</Link> ·{" "}
            <Link to="/ask">ask about all</Link>
          </div>
        )}
        <textarea
          className="input ask-input"
          placeholder="e.g. “What did we decide about the launch date?” or “Budget review kab hai?”"
          value={text}
          onChange={(e) => setText(e.target.value)}
          maxLength={1000}
          rows={3}
          aria-label="Your question"
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) void submit(e);
          }}
        />
        <div className="row" style={{ marginTop: 12, flexWrap: "wrap", gap: 10 }}>
          {!scope && (
            <label className="row faint" style={{ gap: 6, fontWeight: 800, fontSize: 13 }}>
              <input type="checkbox" checked={mine} onChange={(e) => setMine(e.target.checked)} />
              Only my work
            </label>
          )}
          <span className="faint" style={{ fontWeight: 800, fontSize: 13 }}>
            <Layers size={14} style={{ verticalAlign: "-2px" }} /> Use
          </span>
          <div className="chips clay-sunken" role="group" aria-label="Context sources">
            {SOURCES.map((s) => (
              <button
                key={s.key}
                type="button"
                className={`chip${off.has(s.key) ? "" : " active"}`}
                aria-pressed={!off.has(s.key)}
                onClick={() => toggle(s.key)}
              >
                {s.label}
              </button>
            ))}
          </div>
          {!scope && <MeetingSwitches off={offMeetings} setOff={setOffMeetings} />}
          <div className="spacer" />
          <button className="btn btn-primary" type="submit" disabled={sending || text.trim().length < 3 || working(question)}>
            <Send size={17} /> Ask
          </button>
        </div>
      </form>

      <ErrorAlert error={error} />
      {question && <AnswerCard question={question} />}

      {(recent.data?.length ?? 0) > 0 && (
        <section className="clay card" style={{ marginTop: 24 }}>
          <h2 className="card-title">Your recent questions</h2>
          <ul className="recent-questions">
            {recent.data!.map((q) => (
              <li key={q.id}>
                <Link to={`/ask?q=${q.id}`} onClick={() => setQuestion(undefined)}>
                  {q.question}
                </Link>
                <span className="faint"> · {formatDateTime(q.created_at)} · {q.status}</span>
              </li>
            ))}
          </ul>
        </section>
      )}
    </>
  );
}

function AnswerCard({ question: q }: { question: Question }) {
  const [copied, setCopied] = useState(false);

  async function copy() {
    const body = q.claims.map((c) => `• ${c.text}`).join("\n");
    try {
      await navigator.clipboard.writeText(body);
      setCopied(true);
      void api.sendEvent({ type: "answer_copied", resource_type: "question", resource_id: q.id, properties: { claims: q.claims.length } });
      toast("Answer copied.");
    } catch {
      toast("Couldn't copy: the browser blocked the clipboard.", "error");
    }
  }

  return (
    <section className="clay card answer rise" aria-live="polite">
      <div className="faint" style={{ fontWeight: 800, fontSize: 13 }}>
        <MessageCircleQuestion size={14} style={{ verticalAlign: "-2px" }} /> {q.question}
      </div>

      {working(q) && <Loading label="Searching your meetings and checking every statement" />}

      {q.status === "failed" && (
        <div className="alert" role="alert">
          <ShieldAlert size={18} /> The answer could not be produced. Try asking again in a moment.
        </div>
      )}

      {q.status === "stopped" && (
        <div className="alert alert-info" role="status">
          <ShieldAlert size={18} /> {q.error ?? "Stopped before it finished."}
        </div>
      )}

      {q.withheld && (
        <div className="alert alert-info" role="status">
          <Lock size={18} /> This answer cites a meeting you can no longer open, so it is hidden.
        </div>
      )}

      {q.status === "unknown" && !q.withheld && (
        <div className="answer-unknown">
          <HelpCircle size={20} />
          <div>
            <strong>Unknown.</strong> Nothing in the meetings you can open answers this with evidence.
          </div>
        </div>
      )}

      {q.status === "answered" && !q.withheld && (
        <>
          <ol className="claims">
            {q.claims.map((claim, i) => (
              <li key={i} className="claim">
                <div className="claim-text">
                  {claim.text}{" "}
                  {claim.citations.map((c, j) => (
                    <CitationChip key={c.segment_id} n={j + 1} citation={c} />
                  ))}
                </div>
                <div className="claim-quotes">
                  {claim.citations.map((c) => (
                    <Quote key={c.segment_id} citation={c} />
                  ))}
                </div>
                <SourcesButton segmentIds={claim.citations.map((c) => c.segment_id)} />
              </li>
            ))}
          </ol>
          <div className="row" style={{ marginTop: 12, flexWrap: "wrap" }}>
            <span className="pill pill-mint">
              <Sparkles size={13} /> Every statement checked against its sources
            </span>
            <div className="spacer" />
            <button className="btn btn-sm btn-ghost" type="button" onClick={copy}>
              <Copy size={15} /> {copied ? "Copied" : "Copy"}
            </button>
          </div>
        </>
      )}

      {!working(q) && !q.withheld && q.dropped_count > 0 && (
        <p className="faint" style={{ fontSize: 13, marginTop: 10 }}>
          {q.dropped_count} {q.dropped_count === 1 ? "statement was" : "statements were"} left out because no meeting
          line supported {q.dropped_count === 1 ? "it" : "them"}.
        </p>
      )}

      {!working(q) && !q.withheld && q.sources.length > 0 && <Sources sources={q.sources} excluded={q.excluded_sources} />}
      {!working(q) && !q.withheld && (q.excluded_conversation_ids?.length ?? 0) > 0 && (
        <p className="faint" style={{ fontSize: 13, marginTop: 8 }}>
          {q.excluded_conversation_ids!.length} meeting{q.excluded_conversation_ids!.length === 1 ? " was" : "s were"} switched
          off for this question.
        </p>
      )}
      {q.scope === "mine" && (
        <p className="faint" style={{ fontSize: 13, marginTop: 8 }}>
          Searched only your meetings: ones you recorded, spoke in, or where your action points come from.
        </p>
      )}
    </section>
  );
}

function CitationChip({ n, citation: c }: { n: number; citation: Citation }) {
  return (
    <Link
      className="cite-ref"
      to={`/conversations/${c.conversation_id}?seg=${c.segment_id}`}
      title={`${c.conversation_title} · ${formatTimestamp(c.start_ms)}`}
    >
      {n}
    </Link>
  );
}

function Quote({ citation: c }: { citation: Citation }) {
  return (
    <Link className="quote" to={`/conversations/${c.conversation_id}?seg=${c.segment_id}`}>
      <span className="mono faint">
        {c.conversation_title} · {formatTimestamp(c.start_ms)}
        {c.speaker ? ` · ${c.speaker}` : ""}
      </span>
      <span className="quote-text">“{c.text}”</span>
    </Link>
  );
}

function Sources({ sources, excluded }: { sources: AnswerSource[]; excluded: string[] }) {
  const shown = sources.filter((s) => s.kind !== "question");
  return (
    <details className="sources">
      <summary>Why: the {shown.length} sources this answer was built from</summary>
      <ul>
        {shown.map((s) => (
          <li key={`${s.ref}-${s.source_id}`}>
            <span className="pill">{s.ref}</span> {SOURCE_LABEL[s.kind] ?? s.kind}
            {s.label ? `: ${s.label}` : ""}
          </li>
        ))}
      </ul>
      {excluded.length > 0 && <p className="faint">Switched off for this question: {excluded.join(", ")}.</p>}
    </details>
  );
}

/** Which meetings a question may use (plan 14.5): all by default; each can be
 *  switched off, with when it was last processed. */
function MeetingSwitches({ off, setOff }: { off: Set<string>; setOff: (next: Set<string>) => void }) {
  const [open, setOpen] = useState(false);
  // Loaded when first opened, not with the page.
  const [list, setList] = useState<Conversation[]>();
  const [error, setError] = useState<string>();
  useEffect(() => {
    if (open && !list) api.listConversations().then(setList, (err: Error) => setError(err.message));
  }, [open, list]);
  const used = (list ?? []).filter((c) => !off.has(c.id)).length;
  const flip = (id: string) => {
    const next = new Set(off);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    setOff(next);
  };
  return (
    <div className="meeting-switches">
      <button type="button" className="btn btn-sm btn-ghost" aria-expanded={open} onClick={() => setOpen(!open)}>
        Meetings: {off.size === 0 || !list ? "all" : `${used} of ${list.length}`}
      </button>
      {open && (
        <ul className="meeting-switch-list clay-sunken" aria-label="Meetings to use">
          {error && <li className="faint">Couldn't load your meetings: {error}</li>}
          {!list && !error && <li className="faint">Loading…</li>}
          {list?.map((c) => (
            <li key={c.id}>
              <label>
                <input type="checkbox" checked={!off.has(c.id)} onChange={() => flip(c.id)} />
                <span className="meeting-switch-title">{c.title}</span>
              </label>
              <Freshness at={c.processed_at} />
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
