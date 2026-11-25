// Formatting for the metrics views. "–" means not known (never 0 in disguise).
export const DASH = "–";

export function duration(ms: number | null | undefined): string {
  if (ms == null) return DASH;
  if (ms < 1000) return `${Math.round(ms)} ms`;
  const s = ms / 1000;
  if (s < 60) return `${s.toFixed(s < 10 ? 1 : 0)} s`;
  const m = s / 60;
  if (m < 60) return `${Math.floor(m)} min ${Math.round(s % 60)} s`;
  return `${Math.floor(m / 60)} h ${Math.round(m % 60)} min`;
}

export function inr(v: number | null | undefined): string {
  if (v == null) return DASH;
  if (v === 0) return "₹0";
  const digits = Number.isInteger(Math.round(v * 100) / 100) ? 0 : 2;
  return `₹${v.toLocaleString("en-IN", { minimumFractionDigits: digits, maximumFractionDigits: 2 })}`;
}

// Claude CLI runs on a subscription: its reported cost is only a comparison figure.
export const CLAUDE_ESTIMATE_LABEL = "API-equivalent estimate (subscription — not actually charged)";

/** On-prem compute: rupees when ONPREM_INR_PER_COMPUTE_HOUR is set, else the time. */
export function onprem(inrValue: number | null | undefined, seconds: number): string {
  return inrValue == null ? `${duration(seconds * 1000)} compute` : `${inr(inrValue)} (${duration(seconds * 1000)} compute)`;
}

export function pct(v: number | null | undefined): string {
  return v == null ? DASH : `${(v * 100).toFixed(1)}%`;
}

export function num(v: number | null | undefined, digits = 0): string {
  return v == null ? DASH : v.toLocaleString(undefined, { maximumFractionDigits: digits });
}

export function hours(v: number | null | undefined): string {
  return v == null ? DASH : `${v.toFixed(v < 10 ? 2 : 1)} h`;
}

export function bytes(v: number | null | undefined): string {
  if (v == null) return DASH;
  if (v < 1024 ** 2) return `${(v / 1024).toFixed(0)} KB`;
  if (v < 1024 ** 3) return `${(v / 1024 ** 2).toFixed(1)} MB`;
  return `${(v / 1024 ** 3).toFixed(2)} GB`;
}

export function rtf(v: number | null | undefined): string {
  return v == null ? DASH : `${v.toFixed(2)}×`;
}

export const CAPTURE_LABEL: Record<string, string> = {
  recorder: "Desktop recorder",
  web: "Web recorder",
  upload: "File upload",
  unknown: "Unknown",
};

export const STEP_LABEL: Record<string, string> = {
  summary: "Summary",
  evaluator: "Evaluator",
  action_extraction: "Action extraction",
  verification: "Verification",
  follow_up: "Follow-up",
  qa: "Q&A",
  context_summaries: "Long-meeting summaries",
  embeddings: "Search embeddings",
  other: "Other",
};
