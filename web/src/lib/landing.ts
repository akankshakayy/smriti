/** The page the app was opened on, captured once when it loads. My Smriti sends the
 *  user to their chosen start page only on that first landing, never when they
 *  click "My Smriti" later (plan 14.8). */
const base = (import.meta.env.BASE_URL ?? "/").replace(/\/$/, "");
const openedAtRoot = [base, `${base}/`, ""].includes(window.location.pathname);
let redirected = false;

export function shouldRedirectOnLanding(): boolean {
  return openedAtRoot && !redirected;
}

export function markRedirected(): void {
  redirected = true;
}

/** Tell the sidebar to refresh its counts (overdue, to confirm) after a change. */
export function refreshCounts(): void {
  window.dispatchEvent(new Event("smriti:counts"));
}
