/** First load (14.21). The session is resumed as soon as the main script runs, before
 *  React's first render (one shared request). When a meeting page was opened directly,
 *  its meeting record (the page's title, its largest paint) is then requested next to
 *  `/auth/me` instead of after the app has rendered, and the page takes that answer
 *  once; every later load asks the API as usual. (The Devanagari font stays preloaded
 *  with the page, App.tsx: loading it later redraws the transcript late, measured.) */
import { tokens } from "../api/client";
import * as api from "../api/endpoints";
import type { Conversation } from "../api/types";

let resume: Promise<boolean> | undefined;

/** Resume the stored session once (main.tsx starts it; AuthContext waits for it). */
export function resumeSession(): Promise<boolean> {
  resume ??= tokens.refresh().then((ok) => {
    if (ok) prefetchForPath(openedPath());
    return ok;
  });
  return resume;
}

const MAX_AGE_MS = 15_000;
let pending:
  { key: string; at: number; value: Promise<Conversation> } | undefined;

const MEETING = /^\/conversations\/([0-9a-f-]{36})\/?$/;

/** Call right after the session's tokens are valid, with the opened path (no base). */
export function prefetchForPath(path: string): void {
  const id = MEETING.exec(path)?.[1];
  if (!id) return;
  const value = api.getConversation(id);
  value.catch(() => undefined); // the page asks again and shows its own error
  pending = { key: id, at: Date.now(), value };
}

/** The prefetched meeting for `id`, once; otherwise a fresh request. */
export function takeConversation(id: string): Promise<Conversation> {
  const hit =
    pending && pending.key === id && Date.now() - pending.at < MAX_AGE_MS
      ? pending
      : undefined;
  pending = undefined;
  return hit ? hit.value : api.getConversation(id);
}

export function openedPath(): string {
  return (
    window.location.pathname.slice(
      import.meta.env.BASE_URL.replace(/\/$/, "").length,
    ) || "/"
  );
}
