export interface Part {
  text: string;
  match: boolean;
}

/** Split `text` around case-insensitive occurrences of `query`, for highlighting. */
export function splitMatches(text: string, query: string): Part[] {
  const needle = query.trim();
  if (!needle) return [{ text, match: false }];
  const escaped = needle.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const parts: Part[] = [];
  let last = 0;
  for (const found of text.matchAll(new RegExp(escaped, "gi"))) {
    const start = found.index ?? 0;
    if (start > last) parts.push({ text: text.slice(last, start), match: false });
    parts.push({ text: found[0], match: true });
    last = start + found[0].length;
  }
  if (last < text.length) parts.push({ text: text.slice(last), match: false });
  return parts.length ? parts : [{ text, match: false }];
}

/** Parts of a server highlight: [[matched]] words marked. */
export function splitMarked(text: string): Part[] {
  return text
    .split(/(\[\[[^\]]*\]\])/)
    .filter(Boolean)
    .map((part) =>
      part.startsWith("[[") && part.endsWith("]]") ? { text: part.slice(2, -2), match: true } : { text: part, match: false },
    );
}
