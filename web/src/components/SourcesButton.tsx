import { ChevronDown, ChevronUp, Play } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";

import * as api from "../api/endpoints";
import type { SourceLine } from "../api/types";
import { formatTimestamp } from "../lib/format";

interface Props {
  segmentIds: string[];
  /** On the meeting page: play the line there. Elsewhere each line links to its moment. */
  onJump?: (line: SourceLine) => void;
  /** Lines of this meeting use onJump; others still link. */
  conversationId?: string;
}

/** The "why" control (plan 14.2): the cited lines, with speaker and time, each
 *  jumping to that moment in the recording. Loaded when opened; lines the reader
 *  may not open are left out by the server. */
export function SourcesButton({ segmentIds, onJump, conversationId }: Props) {
  const [open, setOpen] = useState(false);
  const [lines, setLines] = useState<SourceLine[]>();
  const [error, setError] = useState<string>();
  const ids = [...new Set(segmentIds)];
  if (ids.length === 0) return null;

  async function toggle() {
    const next = !open;
    setOpen(next);
    if (next && !lines) {
      try {
        setLines(await api.getSources(ids));
      } catch (err) {
        setError((err as Error).message);
      }
    }
  }

  return (
    <div className="sources-control">
      <button type="button" className="btn btn-sm btn-ghost sources-toggle" aria-expanded={open} onClick={toggle}>
        Sources ({ids.length}) {open ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
      </button>
      {open && (
        <ul className="sources-lines clay-sunken" aria-label="Sources">
          {error && <li className="faint">Couldn't load the sources: {error}</li>}
          {!error && !lines && <li className="faint">Loading…</li>}
          {lines?.length === 0 && <li className="faint">None of the cited lines can be opened by you.</li>}
          {lines?.map((line) => {
            const label = `${line.speaker ?? "Unknown speaker"} · ${formatTimestamp(line.start_ms)}`;
            const body = (
              <>
                <span className="source-head">
                  <Play size={11} /> {label}
                  {conversationId !== line.conversation_id && <span className="faint"> · {line.conversation_title}</span>}
                </span>
                <span className="source-text">{line.text}</span>
              </>
            );
            return (
              <li key={line.segment_id}>
                {onJump && conversationId === line.conversation_id ? (
                  <button type="button" className="source-line" onClick={() => onJump(line)} aria-label={`Play ${label}`}>
                    {body}
                  </button>
                ) : (
                  <Link className="source-line" to={`/conversations/${line.conversation_id}?seg=${line.segment_id}&play=1`}
                        aria-label={`Open ${label}`}>
                    {body}
                  </Link>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
