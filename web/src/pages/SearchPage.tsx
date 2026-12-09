import { Info, MessageSquareQuote, Mic, MonitorSpeaker, Search, Users } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import * as api from "../api/endpoints";
import type { SearchHit, SearchResponse } from "../api/types";
import { Empty, ErrorAlert, Loading } from "../components/ui";
import { formatDate, formatTimestamp } from "../lib/format";
import { splitMarked, splitMatches } from "../lib/highlight";
import { usePageTitle } from "../lib/title";

const MIN_QUERY = 2;

export function SearchPage() {
  usePageTitle("Search");
  const [params, setParams] = useSearchParams();
  const [query, setQuery] = useState(params.get("q") ?? "");
  const [response, setResponse] = useState<SearchResponse>();
  const [error, setError] = useState<Error>();
  const [searching, setSearching] = useState(false);

  // Debounced search; stale requests are cancelled.
  useEffect(() => {
    const q = query.trim();
    setParams(q ? { q } : {}, { replace: true });
    if (q.length < MIN_QUERY) {
      setResponse(undefined);
      return;
    }
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      setSearching(true);
      api
        .searchMeetings(q, controller.signal)
        .then((found) => {
          setResponse(found);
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

  const results = response?.results;
  // Grouped by meeting, in the order of each meeting's best hit.
  const groups = useMemo(() => {
    const map = new Map<string, SearchHit[]>();
    (results ?? []).forEach((h) => map.set(h.conversation_id, [...(map.get(h.conversation_id) ?? []), h]));
    return [...map.values()];
  }, [results]);

  return (
    <>
      <header className="page-head">
        <div>
          <h1 className="page-title">Search every meeting</h1>
          <p className="page-sub">
            Find the moment something was said, by its words in Hindi or English script, or by what it meant.
          </p>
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
      {response?.note && (
        <div className="alert alert-info" role="status" style={{ marginBottom: 14 }}>
          <Info size={18} /> Meaning-based search is unavailable right now, so these are keyword matches only.
        </div>
      )}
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
        {groups.map((hits, i) => (
          <ResultGroup key={hits[0].conversation_id} hits={hits} query={query} index={i} />
        ))}
      </div>
    </>
  );
}

function ResultGroup({ hits, query, index }: { hits: SearchHit[]; query: string; index: number }) {
  const { conversation_id: id, conversation_title: title, meeting_date: date } = hits[0];
  return (
    <section className="result-group clay rise" style={{ "--i": index } as React.CSSProperties}>
      <div className="row" style={{ marginBottom: 8 }}>
        <Link to={`/conversations/${id}`} style={{ fontWeight: 850, fontSize: 17, textDecoration: "none" }}>
          {title}
        </Link>
        <span className="faint search-date" style={{ fontWeight: 750, fontSize: 13 }}>{formatDate(date)}</span>
        <div className="spacer" />
        <span className="pill pill-violet">
          {hits.length} {hits.length === 1 ? "match" : "matches"}
        </span>
      </div>
      {hits.map((hit) => (
        <Link key={hit.chunk_id} to={`/conversations/${id}?seg=${hit.segment_ids[0]}`} className="hit">
          <div className={`orb ${hit.source === "system" ? "orb-sky" : "orb-coral"}`} style={{ width: 32, height: 32, borderRadius: 11 }}>
            {hit.source === "system" ? <MonitorSpeaker size={15} /> : <Mic size={15} />}
          </div>
          <div style={{ minWidth: 0 }}>
            <div className="mono faint">
              {formatTimestamp(hit.start_ms)}
              {hit.speakers.length > 0 && (
                <>
                  {" · "}
                  <Users size={12} style={{ verticalAlign: "-1px" }} /> {hit.speakers.join(", ")}
                </>
              )}
            </div>
            <div style={{ fontWeight: 650, overflowWrap: "anywhere" }}>
              {(hit.highlight ? splitMarked(hit.highlight) : splitMatches(hit.text, query)).map((part, i) =>
                part.match ? <mark key={i}>{part.text}</mark> : <span key={i}>{part.text}</span>,
              )}
            </div>
          </div>
        </Link>
      ))}
    </section>
  );
}
