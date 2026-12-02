// Why Google sign-in was refused (the server redirects to /?signin_error=<reason>).
// The wording matches the server's (auth/providers/google.py MESSAGES).

const MESSAGES: Record<string, string> = {
  not_configured: "Google sign-in is not set up yet. Ask an admin.",
  cancelled: "Google sign-in was cancelled.",
  expired: "That sign-in attempt expired or was already used. Please try again.",
  google_error: "Google could not confirm the sign-in. Please try again.",
  invalid_token: "Google's answer could not be verified. Please try again.",
  missing_domain: "Personal Google accounts can't sign in. Use your Eko Google account (…@{domain}).",
  wrong_domain: "Only Eko Google accounts (…@{domain}) can sign in to Smriti.",
  unverified_email: "This Google account's e-mail address is not verified.",
  disabled: "Your Smriti account is disabled. Ask an admin to turn it back on.",
  account_conflict:
    "This e-mail already belongs to another Smriti account (another Google account or another organization). Ask an admin.",
};

export function signinErrorMessage(reason: string, domain?: string): string {
  const message = MESSAGES[reason] ?? MESSAGES.google_error;
  return domain ? message.replace("{domain}", domain) : message.replace(" (…@{domain})", "");
}

/** Read and remove ?signin_error=… from the address bar (so a reload doesn't repeat it). */
export function takeSigninError(): string | undefined {
  const url = new URL(window.location.href);
  const reason = url.searchParams.get("signin_error");
  if (!reason) return undefined;
  url.searchParams.delete("signin_error");
  window.history.replaceState(null, "", url.pathname + url.search + url.hash);
  return reason;
}

/** Read and remove #handoff=… (the one-time code from Google's redirect). */
export function takeHandoff(): string | undefined {
  const match = /(?:^#|&)handoff=([^&]+)/.exec(window.location.hash);
  if (!match) return undefined;
  window.history.replaceState(null, "", window.location.pathname + window.location.search);
  return decodeURIComponent(match[1]);
}
