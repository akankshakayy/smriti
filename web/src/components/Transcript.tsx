import { Check, Copy, Mic, MonitorSpeaker, UserRound } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import type { Segment, TrackSource } from "../api/types";
import { formatTimestamp } from "../lib/format";
import { SOURCE_LABEL } from "../lib/status";
import { InlineEdit } from "./InlineEdit";
import { toast } from "../lib/toast";

interface Props {
  segments: Segment[];
  activeId: string | undefined;
  focusId: string | null;
  onPlay: (segment: Segment) => void;
  /** Words below this recognition confidence are highlighted (from the server's config). */
  lowConfidenceThreshold?: number;
  /** Owners and editors may correct lines (plan 14.3). */
  canEdit?: boolean;
  /** The line's unredacted text, to correct. */
  loadEditable?: (segment: Segment) => Promise<string>;
  onCorrect?: (segment: Segment, text: string) => Promise<void>;
  /** Names people confirmed for speaker labels (speaker editor, 10.14). */
  speakerNames?: Record<string, string | undefined>;
  /** Editors may move a line to another speaker of its track (10.14). */
  speakerChoices?: { label: string; source: TrackSource | null }[];
  onMoveSpeaker?: (segment: Segment, to: string | null) => Promise<void>;
}

/** Mic lines on the left, system-audio lines on the right. A track is not a person;
 *  speakers come from diarization as anonymous labels ("Speaker 1"); a name is shown
 *  only where a person confirmed it in the speaker editor, never guessed. */
export function Transcript({
  segments, activeId, focusId, onPlay, lowConfidenceThreshold, canEdit = false, loadEditable, onCorrect,
  speakerNames = {}, speakerChoices, onMoveSpeaker,
}: Props) {
  const focusRef = useRef<HTMLDivElement>(null);
  const [showHeard, setShowHeard] = useState(false);
  const unclearCount = segments.filter((s) => s.unclear).length;

  useEffect(() => {
    focusRef.current?.scrollIntoView({ behavior: "smooth", block: "center" });
  }, [focusId, segments.length]);

  const sources = new Set(segments.map((s) => s.source));
  const speakers = new Set(segments.flatMap((s) => (s.speaker_label ? [s.speaker_label] : [])));
  return (
    <div className="transcript">
      <div className="legend">
        {[...sources].map((source) => (
          <span key={source ?? "unknown"} className={`pill ${source === "system" ? "pill-sky" : "pill-coral"}`}>
            {source === "system" ? <MonitorSpeaker size={13} /> : <Mic size={13} />}
            {source ? SOURCE_LABEL[source] : "Unknown track"}
          </span>
        ))}
        {speakers.size > 0 ? (
          <span className="pill pill-violet" title="Names appear only where a person confirmed them">
            <UserRound size={13} />
            {speakers.size === 1 ? "1 speaker" : `${speakers.size} speakers`} ·{" "}
            {[...speakers].filter((l) => speakerNames[l]).length === 0
              ? "unnamed"
              : `${[...speakers].filter((l) => speakerNames[l]).length} named`}
          </span>
        ) : (
          <span className="pill">Speakers not identified yet</span>
        )}
        {segments.some((s) => s.confidence_known) && (
          <span className="pill" title="From the speech recognizer's own word confidence">
            <span className="low-conf">underlined words</span>: the recognizer was less than{" "}
            {Math.round((lowConfidenceThreshold ?? 0.5) * 100)}% sure; check them against the audio
          </span>
        )}
        {unclearCount > 0 && (
          <label className="pill unclear-toggle" title="Lines the recognizer was unsure of, or too quiet to trust, show [unclear]. They are never used as evidence for summaries or action points.">
            <input type="checkbox" checked={showHeard} onChange={(e) => setShowHeard(e.target.checked)} />
            Show what the model heard ({unclearCount} unclear line{unclearCount === 1 ? "" : "s"})
          </label>
        )}
      </div>
      {segments.map((segment) => (
        <SegmentBubble
          showHeard={showHeard}
          key={segment.id}
          segment={segment}
          active={segment.id === activeId}
          focused={segment.id === focusId}
          innerRef={segment.id === focusId ? focusRef : undefined}
          onPlay={() => onPlay(segment)}
          canEdit={canEdit && !!onCorrect}
          load={loadEditable ? () => loadEditable(segment) : undefined}
          onCorrect={(text) => onCorrect?.(segment, text) ?? Promise.resolve()}
          name={segment.speaker_label ? speakerNames[segment.speaker_label] : undefined}
          choices={segment.speaker_label === "Me" ? undefined
            : speakerChoices?.filter((c) => c.source === segment.source && c.label !== segment.speaker_label)}
          onMove={onMoveSpeaker ? (to) => onMoveSpeaker(segment, to) : undefined}
        />
      ))}
    </div>
  );
}

function SegmentBubble({
  segment,
  showHeard,
  active,
  focused,
  innerRef,
  onPlay,
  canEdit,
  load,
  onCorrect,
  name,
  choices,
  onMove,
}: {
  segment: Segment;
  showHeard: boolean;
  active: boolean;
  focused: boolean;
  innerRef?: React.Ref<HTMLDivElement>;
  onPlay: () => void;
  canEdit: boolean;
  load?: () => Promise<string>;
  onCorrect: (text: string) => Promise<void>;
  name?: string;
  choices?: { label: string }[];
  onMove?: (to: string | null) => Promise<void>;
}) {
  const [copied, setCopied] = useState(false);
  const source: TrackSource = segment.source ?? "mic";

  async function copyCitation(event: React.MouseEvent) {
    event.stopPropagation();
    try {
      await navigator.clipboard.writeText(`[seg:${segment.id}]`);
      setCopied(true);
      toast("Citation copied.");
      window.setTimeout(() => setCopied(false), 1400);
    } catch {
      toast("Couldn't copy: the browser blocked the clipboard.", "error");
    }
  }

  return (
    <div
      ref={innerRef}
      id={`seg-${segment.id}`}
      className={`seg ${source} ${active ? "playing" : ""} ${focused ? "flash" : ""}`}
    >
      <div className={`orb seg-icon ${source === "system" ? "orb-sky" : "orb-coral"}`} aria-hidden="true">
        {source === "system" ? <MonitorSpeaker size={16} /> : <Mic size={16} />}
      </div>
      <div
        className="seg-bubble"
        role="button"
        tabIndex={0}
        onClick={onPlay}
        onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && (e.preventDefault(), onPlay())}
        aria-label={`Play from ${formatTimestamp(segment.start_ms)}`}
      >
        <div className="seg-head">
          <span className="mono">{formatTimestamp(segment.start_ms)}</span>
          {segment.speaker_label && (
            <span className="seg-speaker">
              {segment.speaker_label}
              {name && <> · {name}</>}
            </span>
          )}
          {segment.speaker_moved && (
            <span className="pill" style={{ padding: "0 8px" }} title="A person moved this line to this speaker">moved</span>
          )}
          {choices && onMove && (
            <select className="select select-sm seg-move" aria-label={`Move line at ${formatTimestamp(segment.start_ms)} to speaker`}
                    value="" onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()}
                    onChange={(e) => { const v = e.target.value; if (v) void onMove(v === "__new" ? null : v); }}>
              <option value="">Move to…</option>
              {choices.map((c) => <option key={c.label} value={c.label}>{c.label}</option>)}
              <option value="__new">A new speaker</option>
            </select>
          )}
          {segment.language && <span className="pill" style={{ padding: "0 8px" }}>{segment.language}</span>}
          {segment.edited && <span className="pill pill-mint" style={{ padding: "0 8px" }} title="A person corrected this line; the original recognition is kept">corrected</span>}
          {segment.low_audio && (
            <span className="pill pill-sun" style={{ padding: "0 8px" }} title={`The speech here was very quiet (${segment.level_dbfs} dBFS): words may be missing or wrong`}>
              low audio, please check
            </span>
          )}
          <div className="spacer" />
          <button
            className="btn btn-icon btn-sm btn-ghost seg-tools"
            onClick={copyCitation}
            aria-label="Copy citation"
            title="Copy citation ID"
          >
            {copied ? <Check size={14} /> : <Copy size={14} />}
          </button>
        </div>
        <div className="seg-text">
          <InlineEdit label={`transcript line at ${formatTimestamp(segment.start_ms)}`} initial={segment.text}
                      load={load} onSave={onCorrect} canEdit={canEdit}>
            {segment.unclear && !showHeard ? (
              <span className="faint unclear-line" title={segment.unclear_reason === "low_audio"
                ? "Too quiet to trust: switch on “Show what the model heard” to see its guess"
                : "The recognizer was unsure: switch on “Show what the model heard” to see its guess"}>
                [unclear]
              </span>
            ) : (
              <>
                {segment.unclear && <span className="pill pill-sun unclear-mark">model heard</span>}{" "}
                <HighlightedText text={segment.text} spans={segment.low_confidence ?? []} />
              </>
            )}
          </InlineEdit>
        </div>
      </div>
    </div>
  );
}

/** The text with low-confidence words marked (spans come from the server). */
export function HighlightedText({ text, spans }: { text: string; spans: [number, number, number][] }) {
  if (spans.length === 0) return <>{text}</>;
  const parts: React.ReactNode[] = [];
  let cursor = 0;
  [...spans].sort((a, b) => a[0] - b[0]).forEach(([start, end, confidence], i) => {
    if (start < cursor || end > text.length) return;
    parts.push(text.slice(cursor, start));
    parts.push(
      <span key={i} className="low-conf" title={`Recognizer confidence ${Math.round(confidence * 100)}%`}>
        {text.slice(start, end)}
      </span>,
    );
    cursor = end;
  });
  parts.push(text.slice(cursor));
  return <>{parts}</>;
}
