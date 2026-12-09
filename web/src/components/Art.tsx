/** Small original illustrations (14.19) for empty states, the 404 page, the first-run
 *  tour and My voice. Flat line drawings in the palette's tokens, so they follow light
 *  and dark mode; decoration only (aria-hidden), the words beside them carry the meaning.
 *  Vermillion appears only as the small "live" dot, as the design guide allows. */
import type { ReactNode } from "react";

const INK = "var(--accent-text)";
const SOFT = "var(--violet-soft)";
const PAPER = "var(--surface-raised)";
const RULE = "var(--text-muted)";
const LIVE = "var(--vermillion)";

function Frame({ children, label }: { children: ReactNode; label: string }) {
  return (
    <svg className="art" data-art={label} width="160" height="120" viewBox="0 0 160 120" fill="none"
         strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
      <ellipse cx="80" cy="108" rx="56" ry="6" fill={SOFT} />
      {children}
    </svg>
  );
}  // prettier-ignore

/** A table with people talking: meetings. */
export function MeetingsArt() {
  return (
    <Frame label="meetings">
      <rect x="34" y="70" width="92" height="22" rx="11" fill={PAPER} stroke={INK} strokeWidth="2.5" />
      <circle cx="52" cy="58" r="9" fill={SOFT} stroke={INK} strokeWidth="2.5" />
      <circle cx="80" cy="54" r="9" fill={SOFT} stroke={INK} strokeWidth="2.5" />
      <circle cx="108" cy="58" r="9" fill={SOFT} stroke={INK} strokeWidth="2.5" />
      <path d="M58 18h44a8 8 0 0 1 8 8v8a8 8 0 0 1-8 8H86l-6 6-6-6H58a8 8 0 0 1-8-8v-8a8 8 0 0 1 8-8Z" fill={PAPER} stroke={INK} strokeWidth="2.5" />
      <path d="M62 30c3-6 6-6 9 0s6 6 9 0 5-5 7-2" stroke={INK} strokeWidth="2.5" />
      <circle cx="98" cy="30" r="3" fill={LIVE} />
    </Frame>
  );
}  // prettier-ignore

/** A microphone with a live dot: recording. */
export function RecordArt() {
  return (
    <Frame label="record">
      <rect x="66" y="14" width="28" height="50" rx="14" fill={SOFT} stroke={INK} strokeWidth="2.5" />
      <path d="M54 50a26 26 0 0 0 52 0M80 76v18M66 94h28" stroke={INK} strokeWidth="2.5" />
      <path d="M40 40c-4 6-4 14 0 20M120 40c4 6 4 14 0 20M30 34c-7 10-7 22 0 32M130 34c7 10 7 22 0 32" stroke={RULE} strokeWidth="2" opacity="0.6" />
      <circle cx="112" cy="20" r="5" fill={LIVE} />
    </Frame>
  );
}  // prettier-ignore

/** Transcript lines, one cited: the transcript and its sources. */
export function TranscriptArt() {
  return (
    <Frame label="transcript">
      <rect x="36" y="12" width="88" height="86" rx="12" fill={PAPER} stroke={INK} strokeWidth="2.5" />
      <path d="M50 30h44M50 42h56M50 54h36M50 78h50" stroke={RULE} strokeWidth="3" opacity="0.55" />
      <rect x="46" y="61" width="66" height="12" rx="6" fill={SOFT} />
      <path d="M50 67h52" stroke={INK} strokeWidth="3" />
      <path d="M118 50l14-8M118 67h16" stroke={INK} strokeWidth="2.5" />
    </Frame>
  );
}  // prettier-ignore

/** A checklist: action points. */
export function ActionsArt() {
  return (
    <Frame label="actions">
      <rect x="44" y="12" width="72" height="88" rx="12" fill={PAPER} stroke={INK} strokeWidth="2.5" />
      {[32, 54, 76].map((y, i) => (
        <g key={y}>
          <rect x="56" y={y - 7} width="14" height="14" rx="4" fill={i < 2 ? SOFT : PAPER} stroke={INK} strokeWidth="2.5" />
          {i < 2 && <path d={`M59 ${y}l3 3 6-6`} stroke={INK} strokeWidth="2.5" />}
          <path d={`M78 ${y}h${i === 1 ? 20 : 26}`} stroke={RULE} strokeWidth="3" opacity="0.55" />
        </g>
      ))}
    </Frame>
  );
}  // prettier-ignore

/** A magnifier over lines: search and questions. */
export function SearchArt() {
  return (
    <Frame label="search">
      <rect x="30" y="20" width="76" height="70" rx="12" fill={PAPER} stroke={INK} strokeWidth="2.5" />
      <path d="M42 38h40M42 50h52M42 62h30" stroke={RULE} strokeWidth="3" opacity="0.55" />
      <circle cx="104" cy="66" r="18" fill={SOFT} stroke={INK} strokeWidth="2.5" />
      <path d="M117 79l14 14" stroke={INK} strokeWidth="5" />
    </Frame>
  );
}  // prettier-ignore

/** An empty tray: nothing waiting. */
export function InboxArt() {
  return (
    <Frame label="inbox">
      <path d="M36 60l12-34h64l12 34v26a8 8 0 0 1-8 8H44a8 8 0 0 1-8-8Z" fill={PAPER} stroke={INK} strokeWidth="2.5" />
      <path d="M36 60h28l4 10h24l4-10h28" fill={SOFT} stroke={INK} strokeWidth="2.5" />
      <path d="M68 40l8 8 16-16" stroke={INK} strokeWidth="3" />
    </Frame>
  );
}  // prettier-ignore

/** A signpost on a winding path: page not found. */
export function LostArt() {
  return (
    <Frame label="lost">
      <path d="M30 100c20-12 40 4 56-10s30-4 44-14" stroke={RULE} strokeWidth="3" strokeDasharray="2 8" opacity="0.7" />
      <path d="M80 98V20" stroke={INK} strokeWidth="3" />
      <path d="M80 26h34l8 8-8 8H80Z" fill={SOFT} stroke={INK} strokeWidth="2.5" />
      <path d="M80 50H48l-8 8 8 8h32Z" fill={PAPER} stroke={INK} strokeWidth="2.5" />
      <path d="M92 34h16M54 58h16" stroke={INK} strokeWidth="2.5" />
    </Frame>
  );
}  // prettier-ignore

/** A head with sound waves: My voice. */
export function VoiceArt() {
  return (
    <Frame label="voice">
      <path d="M44 98V84a28 28 0 0 1-6-18c0-18 12-32 30-32 16 0 26 12 26 26 0 4 6 10 6 12s-4 2-6 2v8c0 4-4 6-8 6h-8v12" fill={SOFT} stroke={INK} strokeWidth="2.5" />
      <path d="M110 52c4 5 4 13 0 18M120 44c8 9 8 25 0 34M130 36c12 13 12 37 0 50" stroke={INK} strokeWidth="2.5" />
      <circle cx="68" cy="56" r="3" fill={INK} />
    </Frame>
  );
}  // prettier-ignore

/** A flat line between two quiet marks: no speech, or waiting for audio. */
export function QuietArt() {
  return (
    <Frame label="quiet">
      <rect x="28" y="34" width="104" height="44" rx="12" fill={PAPER} stroke={INK} strokeWidth="2.5" />
      <path d="M40 56h14l4-6 4 12 4-6h54" stroke={INK} strokeWidth="2.5" />
      <path d="M122 22l4-4M130 30l6-2M114 18l0-6" stroke={RULE} strokeWidth="2" opacity="0.6" />
    </Frame>
  );
}  // prettier-ignore

/** Sparkle lines on a card: a summary. */
export function SummaryArt() {
  return (
    <Frame label="summary">
      <rect x="38" y="18" width="84" height="76" rx="12" fill={PAPER} stroke={INK} strokeWidth="2.5" />
      <path d="M52 40h40M52 54h56M52 68h30" stroke={RULE} strokeWidth="3" opacity="0.55" />
      <path d="M112 30v12M106 36h12M122 60v8M118 64h8" stroke={INK} strokeWidth="2.5" />
    </Frame>
  );
}  // prettier-ignore
