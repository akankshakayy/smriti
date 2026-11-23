import {
  AlertTriangle,
  CalendarClock,
  CheckCircle2,
  Handshake,
  ListTodo,
  Loader2,
  Quote,
  ShieldCheck,
  Sparkles,
  UserRound,
} from "lucide-react";
import type { ReactNode } from "react";

import type { Segment, SourceLine, Summary, SummaryItem, SummaryItemKind } from "../api/types";
import { formatTimestamp } from "../lib/format";
import { InlineEdit } from "./InlineEdit";
import { SourcesButton } from "./SourcesButton";
import { Empty } from "./ui";

interface Props {
  summary: Summary | null | undefined;
  /** The transcript lines currently shown, to label and jump to cited lines. */
  segments: Segment[];
  /** The worker hasn't written it yet. */
  pending: boolean;
  /** Writing it failed (the error and a Retry button are shown above). */
  failed?: boolean;
  onCite: (segmentId: string) => void;
  /** Play a cited line in this meeting's player (the Sources control). */
  onJump?: (line: SourceLine) => void;
  conversationId?: string;
  /** Owners and editors may correct an item's wording (plan 14.3). */
  onEditItem?: (item: SummaryItem, text: string) => Promise<void>;
}

const SECTIONS: { kind: SummaryItemKind; title: string; icon: ReactNode; none: string }[] = [
  { kind: "decision", title: "Decisions", icon: <CheckCircle2 size={17} />, none: "No decisions recorded." },
  { kind: "commitment", title: "Commitments", icon: <Handshake size={17} />, none: "No commitments recorded." },
  { kind: "action_item", title: "Action items", icon: <ListTodo size={17} />, none: "No action items recorded." },
];

/** What the meeting covered, decided and promised. Every item links to the transcript
 *  lines it rests on; an owner or deadline the transcript doesn't state shows as "unknown". */
export function SummaryPanel({
  summary, segments, pending, failed = false, onCite, onJump, conversationId, onEditItem,
}: Props) {
  if (!summary) {
    return (
      <section className="clay card rise">
        <h2 className="card-title">
          <Sparkles size={20} /> Summary
        </h2>
        {failed ? (
          <p className="faint" style={{ margin: 0, fontSize: 13, fontWeight: 700 }}>
            No summary: writing it failed. The error is shown above.
          </p>
        ) : pending ? (
          <p className="faint" style={{ margin: 0, fontSize: 13, fontWeight: 700 }}>
            <Loader2 size={13} className="spin" style={{ verticalAlign: "-2px" }} /> Writing the summary, decisions and
            action items. They appear here when that's done.
          </p>
        ) : (
          <p className="faint" style={{ margin: 0, fontSize: 13, fontWeight: 700 }}>
            The summary is written once speakers have been found.
          </p>
        )}
      </section>
    );
  }

  const byId = new Map(segments.map((s) => [s.id, s]));
  const of = (kind: SummaryItemKind) => summary.items.filter((i) => i.kind === kind);
  const points = of("point");

  return (
    <section className="clay card rise" aria-label="Summary">
      <h2 className="card-title">
        <Sparkles size={20} /> Summary
        <span className="spacer" />
        <span className="faint" style={{ fontSize: 12, fontWeight: 750 }} title={`Prompt ${summary.prompt_version}`}>
          AI-generated · {summary.model}
        </span>
      </h2>
      {summary.items.length === 0 ? (
        <Empty icon={<Sparkles size={30} />} title="Nothing to summarize">
          No speech was found in this recording.
        </Empty>
      ) : (
        <>
          {points.length > 0 ? (
            <ul className="summary-list">
              {points.map((item) => (
                <ItemRow key={item.id} item={item} byId={byId} onCite={onCite} onJump={onJump} conversationId={conversationId} onEdit={onEditItem} />
              ))}
            </ul>
          ) : (
            <p className="faint summary-none">No summary points.</p>
          )}
          <EvaluationNote summary={summary} />
          {SECTIONS.map(({ kind, title, icon, none }) => {
            const items = of(kind);
            return (
              <div key={kind} className="summary-section">
                <h3 className="summary-heading">
                  {icon} {title}
                  {items.length > 0 && <span className="pill">{items.length}</span>}
                </h3>
                {items.length > 0 ? (
                  <ul className="summary-list">
                    {items.map((item) => (
                      <ItemRow key={item.id} item={item} byId={byId} onCite={onCite} onJump={onJump} conversationId={conversationId} onEdit={onEditItem} />
                    ))}
                  </ul>
                ) : (
                  <p className="faint summary-none">{none}</p>
                )}
              </div>
            );
          })}
          <p className="faint" style={{ margin: "14px 0 0", fontSize: 12, fontWeight: 700 }}>
            Check each point against the lines it cites: the model can misread a transcript.
          </p>
        </>
      )}
    </section>
  );
}

function ItemRow({
  item,
  byId,
  onCite,
  onJump,
  conversationId,
  onEdit,
}: {
  item: SummaryItem;
  byId: Map<string, Segment>;
  onCite: (segmentId: string) => void;
  onJump?: (line: SourceLine) => void;
  conversationId?: string;
  onEdit?: (item: SummaryItem, text: string) => Promise<void>;
}) {
  const assignable = item.kind === "commitment" || item.kind === "action_item";
  return (
    <li className="summary-item">
      <div>
        <InlineEdit label={`summary item “${item.text.slice(0, 40)}”`} initial={item.text} canEdit={!!onEdit}
                    onSave={(text) => onEdit?.(item, text) ?? Promise.resolve()}>
          {item.text}
        </InlineEdit>
        {item.edited && <span className="pill pill-mint" style={{ marginLeft: 6, padding: "0 8px" }} title="A person corrected the wording">corrected</span>}
      </div>
      <div className="summary-meta">
        {item.verdict === "partial" && (
          <span className="pill pill-sun" title={item.verdict_reason ?? "Only partly supported by its lines"}>
            <AlertTriangle size={12} /> check this
          </span>
        )}
        {assignable && (
          <>
            <span className={`pill ${item.owner ? "pill-violet" : ""}`} title="Who is responsible, as said in the meeting">
              <UserRound size={12} /> {item.owner ?? "unknown"}
            </span>
            <span className={`pill ${item.due ? "pill-sun" : ""}`} title="Deadline, as said in the meeting">
              <CalendarClock size={12} /> {item.due ?? "unknown"}
            </span>
          </>
        )}
        {item.citations.map((id) => {
          const segment = byId.get(id);
          return (
            <button
              key={id}
              type="button"
              className="cite"
              onClick={() => onCite(id)}
              disabled={!segment}
              title={segment ? segment.text : "This line isn't in the transcript shown"}
              aria-label={segment ? `Show the line at ${formatTimestamp(segment.start_ms)}` : "Cited line not shown"}
            >
              <Quote size={11} />
              {segment ? formatTimestamp(segment.start_ms) : "line"}
            </button>
          );
        })}
      </div>
      <SourcesButton segmentIds={item.citations} onJump={onJump} conversationId={conversationId} />
    </li>
  );
}

/** What the separate evaluator found (plan 9.2): checked or not, and what it hid. */
function EvaluationNote({ summary }: { summary: Summary }) {
  if (!summary.evaluated_at) {
    return (
      <p className="faint" style={{ margin: "10px 0 0", fontSize: 12, fontWeight: 700 }}>
        Not yet checked against the transcript.
      </p>
    );
  }
  const hidden = summary.hidden_count ?? 0;
  return (
    <p className="faint" style={{ margin: "10px 0 0", fontSize: 12, fontWeight: 700 }} role="status">
      <ShieldCheck size={12} style={{ verticalAlign: "-2px" }} /> Checked against the lines each point cites
      {hidden > 0 ? ` · ${hidden} point${hidden === 1 ? "" : "s"} hidden for lack of support` : ""}.
    </p>
  );
}
