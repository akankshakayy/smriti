import { MessageSquareQuote, Mic, MonitorSpeaker, Search } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import * as api from "../api/endpoints";
import type { Conversation, Segment } from "../api/types";
import { Empty, ErrorAlert, Loading } from "../components/ui";
import { formatDate, formatTimestamp } from "../lib/format";
import { splitMatches } from "../lib/highlight";
import { useAsync } from "../lib/useAsync";

const MIN_QUERY = 2;

export function SearchPage() {
  const [params, setParams] = useSearchParams();
  const [query, setQuery] = useState(params.get("q") ?? "");
  const [results, setResults] = useState<Segment[]>();
  const [error, setError] = useState<Error>();
  const [searching, setSearching] = useState(false);
  const conversations = useAsync(api.listConversations, []);

  // Debounced search; stale requests are cancelled.
  useEffect(() => {
    const q = query.trim();
    setParams(q ? { q } : {}, { replace: true });
    if (q.length < MIN_QUERY) {
      setResults(undefined);
      return;
    }
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      setSearching(true);
      api
        .searchSegments(q, controller.signal)
        .then((found) => {
          setResults(found);
          setError(undefined);
        })
        .catch((err: Error) => err.name !== "AbortError" && setError(err))
        .finally(() => setSearching(false));
    }, 300);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [query, setParams]);

  const byId = useMemo(
    () => new Map((conversations.data ?? []).map((c) => [c.id, c] as const)),
    [conversations.data],
  );
  const groups = useMemo(() => {
    const map = new Map<string, Segment[]>();
    (results ?? []).forEach((s) => map.set(s.conversation_id, [...(map.get(s.conversation_id) ?? []), s]));
    return [...map.entries()];
  }, [results]);

  return (
    <>
      <header className="page-head">
        <div>
          <h1 className="page-title">Search every meeting</h1>
          <p className="page-sub">Find the exact moment something was said, with a link straight to it.</p>
        </div>
      </header>

      <div className="search-hero">
        <Search size={24} />
        <input
          className="input"
          placeholder="Try “budget”, “launch date”, “vendor”…"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          aria-label="Search transcripts"
          autoFocus
        />
      </div>

      <ErrorAlert error={error} />
      {searching && !results && <Loading label="Searching" />}

      {results === undefined && !searching && (
        <div className="clay">
          <Empty icon={<MessageSquareQuote size={30} />} title="Ask your meetings">
            Search runs across every transcript you have access to, and only those.
          </Empty>
        </div>
      )}

      {results?.length === 0 && (
        <div className="clay">
          <Empty icon={<Search size={30} />} tone="orb-sun" title="No matches">
            Nothing in your meetings mentions “{query.trim()}”.
          </Empty>
        </div>
      )}

      <div className="stack" style={{ gap: 20 }}>
        {groups.map(([conversationId, hits], i) => (
          <ResultGroup key={conversationId} conversation={byId.get(conversationId)} id={conversationId} hits={hits} query={query} index={i} />
        ))}
      </div>
    </>
  );
}

function ResultGroup({
  conversation,
  id,
  hits,
  query,
  index,
}: {
  conversation: Conversation | undefined;
  id: string;
  hits: Segment[];
  query: string;
  index: number;
}) {
  return (
    <section className="result-group clay rise" style={{ "--i": index } as React.CSSProperties}>
      <div className="row" style={{ marginBottom: 8 }}>
        <Link to={`/conversations/${id}`} style={{ fontWeight: 850, fontSize: 17, textDecoration: "none" }}>
          {conversation?.title ?? "Meeting"}
        </Link>
        {conversation && <span className="faint" style={{ fontWeight: 750, fontSize: 13 }}>{formatDate(conversation.created_at)}</span>}
        <div className="spacer" />
        <span className="pill pill-violet">
          {hits.length} {hits.length === 1 ? "match" : "matches"}
        </span>
      </div>
      {hits.map((hit) => (
        <Link key={hit.id} to={`/conversations/${id}?seg=${hit.id}`} className="hit">
          <div className={`orb ${hit.source === "system" ? "orb-sky" : "orb-coral"}`} style={{ width: 32, height: 32, borderRadius: 11 }}>
            {hit.source === "system" ? <MonitorSpeaker size={15} /> : <Mic size={15} />}
          </div>
          <div style={{ minWidth: 0 }}>
            <div className="mono faint">{formatTimestamp(hit.start_ms)}</div>
            <div style={{ fontWeight: 650, overflowWrap: "anywhere" }}>
              {splitMatches(hit.text, query).map((part, i) => (part.match ? <mark key={i}>{part.text}</mark> : <span key={i}>{part.text}</span>))}
            </div>
          </div>
        </Link>
      ))}
    </section>
  );
}
