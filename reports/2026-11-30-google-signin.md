# 3.10 Google sign-in for all Eko staff (30-Nov)

Task 3.10 was re-scoped from Microsoft Entra ID to Google. Branch
`feat/google-signin-3.10`, merged with `--no-ff`.

## What was built

**Sign in with Google** (`backend/src/smriti_backend/auth/providers/google.py`,
`auth/router.py`): OpenID Connect authorization code flow with PKCE (S256), state and
nonce.

1. `GET /api/auth/google/start` stores a new attempt (`oidc_login_attempts`: state
   hashed, nonce, PKCE verifier, 10 minutes, used once), sets an HttpOnly cookie that
   binds the attempt to this browser, and sends the browser to Google (with `hd=eko.co.in`
   as a hint for the account picker only).
2. `GET /api/auth/google/callback` uses the attempt up (a replay, an unknown or expired
   state, or a callback in another browser is refused), trades the code at Google's
   token endpoint with the client secret and PKCE verifier, and validates the ID token:
   signature with Google's published keys, issuer, audience = our client id, expiry,
   nonce. Only then, **from the validated token**: `hd` must be `eko.co.in` and
   `email_verified` must be `true`.
3. A good sign-in goes on to `<app>/signin/google#handoff=…`, a one-time code (2 min,
   hashed) that the web app trades for Smriti's own tokens at
   `POST /api/auth/google/complete`. No token ever travels in a URL.

Refusals go back to the login page with a clear message and are audited as denied
(reason and `hd`, never the e-mail):

| Case | Message |
|---|---|
| Personal Gmail (no `hd`) | Personal Google accounts can't sign in. Use your Eko Google account (…@eko.co.in). |
| Another Workspace | Only Eko Google accounts (…@eko.co.in) can sign in to Smriti. |
| E-mail not verified | This Google account's e-mail address is not verified. |
| Replayed / expired / other browser | That sign-in attempt expired or was already used. Please try again. |
| Bad token (signature, audience, issuer, nonce) | Google's answer could not be verified. Please try again. |
| Disabled in Smriti | Your Smriti account is disabled. Ask an admin to turn it back on. |
| Cancelled at Google | Google sign-in was cancelled. |

**Accounts:** the first Google sign-in finds the account through `user_identities`
(provider + Google's stable `sub`). If none exists yet, it links the existing account
with the same verified e-mail (case ignored), or creates a **member** with the name and
e-mail from the token. `INITIAL_ADMIN_EMAILS` (a server secret) become admins when
first created or linked, audited with `source: INITIAL_ADMIN_EMAILS`. A later demotion
sticks: the list is not re-applied at every sign-in.

**Roles** (`admin/router.py`, `auth/admin_grant.py`): admins change roles on the People
page as before.
- Every role change is audited as `{"from", "to"}`.
- Nobody can change their own role (403, audited as denied). A member can't reach the
  endpoint at all.
- With `ADMIN_GRANT_REQUIRES_APPROVAL=true`, making someone an admin files an
  `admin_grant` maker-checker request (202). A different admin approves it under
  Approval requests. The maker can't approve it, and neither can the person it is
  about. The default is false until a second approver is named.

**Sessions:**
- A sign-in lasts `SESSION_MAX_HOURS` (default 8), whatever the provider.
- `refresh_tokens.session_expires_at` is set at sign-in and carried over on every
  refresh, and access tokens never outlive it. After that the person signs in again.
- A deactivated user is out at once: every request reloads the user, and deactivation
  revokes their refresh tokens.

**Password sign-in:**
- `PASSWORD_LOGIN_ENABLED` turns it on or off. Left empty, it is on only while Google
  sign-in isn't configured.
- When it is off, only the active admin whose e-mail is `BREAK_GLASS_ADMIN_EMAIL` may
  still use a password. Everyone else gets 403 "Password sign-in is turned off. Use
  Sign in with Google." (audited).
- Each emergency use is audited with `emergency_admin: true` and listed on the
  **Status** page, in a new *Sign-in* card covering the last 30 days.

**Web:**
- The login page shows *Sign in with Google* when it is configured. With password
  sign-in off, the password form moves behind "Emergency admin sign-in".
- `/signin/google` finishes the sign-in.
- The People page shows "Google" next to linked accounts, explains a grant that waits
  for approval, and disables the role picker on your own row.

**Secrets:** `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` and `INITIAL_ADMIN_EMAILS` are
eko-deploy secrets, pushed from the git-ignored `.env` by `eko_deploy.py secrets`. None
of them is in code, logs, audit entries, tests or this report. The tests use a fake
client id.

## Redirect URI for IT

```
https://indev.eko.in/smriti/api/auth/google/callback
```

The OAuth client should be of type *Web application* and set to *Internal* (Workspace
users only). No JavaScript origin is needed. Smriti relies on Google for the second
factor, so 2-step verification must stay enforced for eko.co.in in the Workspace admin
console.

## Tests

`backend/tests/integration/test_google_signin.py` (29 tests) runs the whole flow
against a mocked Google that signs real RS256 ID tokens:
- wrong domain, missing `hd`, an unverified e-mail (`false`, and the string `"true"`)
- a replayed state, a state from another browser, an unknown or expired state
- a wrong audience, nonce or issuer, and a token signed with another key
- a cancelled sign-in, a hand-off code used twice, Google not configured
- a new member, the same account on a second sign-in, linking by e-mail (the password
  still works)
- an admin from config, a demoted admin not promoted again
- a disabled user (logged out at once, refused at Google sign-in)
- the 8-hour session limit, an access token never outliving the session
- password sign-in off except for the emergency admin (who must be an admin; the use
  is listed on the Status page)
- self role change refused (admin and member), role audit as from/to, maker-checker
  grant (maker and target can't approve, a second admin can)

Mutation check: disabling the `hd` check, or the nonce check, makes the matching tests
fail.

Web tests: the login page (Google and password, password off, Google not set up, the
refusal message), the hand-off page (code traded once and removed from the address
bar, expired code), People (grant waiting for approval, own role locked) and Status
(the sign-in card).

Migration `0040_google_signin` went up, down and up cleanly on a scratch database.

**Gate:** `make lint`, `make test-integration` (928 passed, 2 skipped: the torch-only
eval tests), `make web-test` (139 passed) and `make web-build` all passed. The first
gate run failed on one worker test, `test_job_processes.py::test_isolated_job_succeeds_and_reports_errors`:
the spawned job hit the test's 2-second limit while the dev stack was busy. It is not
related to this change, and nothing was merged. In the meantime a gap was closed: if
Google is unreachable or replies with something unexpected, the person now gets the
friendly error instead of a server error (audited with the error type only). The
re-run was fully green.

## Deployment

**r0012 is live** at https://indev.eko.in/smriti/ (`DEPLOY_OK_VERIFIED`). Migration 0040
ran on start. The secrets `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` and
`INITIAL_ADMIN_EMAILS` were pushed from `.env` (write-only, never printed). The same two
server items as before remain for IT: SSH is reachable from the project network, and no
image scanner is configured.

Checked on the live site:
- `GET /api/auth/providers` says Google is on and password sign-in is still on.
- `/api/auth/google/start` sends the browser to `accounts.google.com` with
  `redirect_uri=https://indev.eko.in/smriti/api/auth/google/callback`, PKCE S256,
  `hd=eko.co.in`, scope `openid email profile`, and no secret in the URL. The binding
  cookie is HttpOnly, Secure, SameSite=Lax, and lasts 10 minutes.
- Google opened its account sign-in page, not an error. The client is valid and the
  redirect URI was accepted, so it looks registered already.
- The login page was checked in light and dark, at 1440 and 390 px: the Google button,
  the refusal message (removed from the address bar after it is read), no sideways
  scroll, no console errors. The button text was underlined because it is a link. That
  is fixed in `.btn`, which also fixes the other link-styled buttons, and shipped in the
  next release.

Not tested from here: a full real Google sign-in, which needs a person's Eko Google
account.

Known small point: the browser-binding cookie is set with `Path=/` on indev.eko.in, so
for its 10 minutes it is also sent to other apps on that host. Its value is useless
without the state and code, which never leave this flow. Narrowing the path needs the
public path prefix and is left for when password sign-in is turned off.

## Tracker (manual section 5 checklist, row 3.10)

- Project Name "Meeting Summary", Priority P2 (an original plan task, re-scoped).
- Status In Progress, with Start 2026-11-30 and Due 2026-12-04.
- Friday Win "Fri 2026-12-04: …".
- Blocker names who and what: IT registers the redirect URI; Akanksha confirms Google
  sign-in works, then password sign-in is turned off.
- Reviewer N/A, Review Result empty.
- `make tracker-check` passed (231 rows; the 9 warnings are the old phase-0 dates).
- The plan row, tracker text and tracker were committed with the code.

## What is left

- **IT:** register the redirect URI above on the OAuth client, and keep 2-step
  verification enforced.
- **Akanksha:** confirm Google sign-in works. Then password sign-in can be turned off:
  give the emergency admin account an e-mail, set `BREAK_GLASS_ADMIN_EMAIL`, remove
  `PASSWORD_LOGIN_ENABLED` from `eko-deploy.toml`, and deploy.
- The bootstrap admin `akanksha` has no e-mail on the server (it was created by
  username). The first Google sign-in with akanksha.kashyap.intern@eko.co.in therefore
  creates a **new** admin account rather than linking that one. The old account keeps
  working with its password while password sign-in is on.
- With password sign-in off, invited colleagues (17.8) sign in with Google: their
  accounts link by e-mail, and the set-password links are no longer needed.
