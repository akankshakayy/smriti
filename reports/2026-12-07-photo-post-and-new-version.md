# 14.17 Old open apps upload photos too and know when a new version is out (2026-12-07)

## Why the photo still gave 405 after r0036

r0036 fixed the app, but an app **loaded before r0036 keeps its old code until the page
is reloaded**. That happens with a tab left open across the deploy, or a page the browser
restores with Back. The old code still sends `POST /me/photo`, which r0036 refused with
405.

## Changes

1. **POST /me/photo = PUT** (`account/router.py`): one handler for both methods, so the
   checks are the same: content sniffing, 256 KB limit, plain messages.
   - The "too large" message now says to reload, because an old app sends the original
     file without resizing it: "Photo too large: at most 256 KB. Reload Smriti and choose
     the photo again; it will be resized for you."
   - Tests: each file type is checked with both PUT and POST (12 cases).
2. **Caching** (`serve.py`):
   - The page (`index.html` and every client route) is now **`no-store`** (was
     `no-cache`), so neither the HTTP cache nor the back/forward cache keeps an old page.
   - Hashed `assets/*` stay `public, max-age=31536000, immutable`.
   - Other files (favicon, `version.json`) are `no-cache`.
   - **No service worker exists**: none in the bundle; `/sw.js` only returns the app page
     as a fallback. So nothing needed to update.
3. **New-version notice:**
   - The web build writes its version, a hash of its content-hashed file names, into
     `<meta name="smriti-build">` and `version.json`. A deploy that doesn't change the
     web app keeps the same id and shows no notice.
   - `GET /about` now returns `web_build`.
   - The open app (`lib/useNewVersion.ts`) compares the two at start, every 3 minutes,
     and when the window regains focus or becomes visible. It shows "A new version is
     available" with a **Reload** button above the page.
   - In development (no build id) it does nothing.
   - Tests: `NewVersion.test.tsx` (quiet when the builds match, notice after a change,
     nothing when the server doesn't know its build); `test_serve.py` (headers,
     `version.json` read).

## Live headers before this change (r0036, `curl -D -`)

| URL | Cache-Control |
|---|---|
| `/smriti/`, `/smriti/settings/profile`, `/smriti/index.html` | `no-cache` (ETag + Last-Modified) |
| `/smriti/favicon.svg` | `no-cache` |
| `/smriti/assets/index-*.js`, `index-*.css` | `public, max-age=31536000, immutable` |

## Live after deploying: release **r0037**

Deployed 568bfad as **r0037** (`DEPLOY_OK_VERIFIED`, snapshot sha256 bb922172f8b9,
rollback target r0036). Checked with curl, not signed in:

| Check | Result |
|---|---|
| `POST /smriti/api/me/photo` | **401** `{"detail":"not authenticated"}` (was 405) |
| `PUT /smriti/api/me/photo` | **401** `{"detail":"not authenticated"}` |
| `/smriti/`, `/smriti/settings/profile` | `cache-control: no-store` |
| `/smriti/version.json` | `cache-control: no-cache`, `{"build":"fd9dc319eed73742"}` |
| `/smriti/assets/index-*.js` | `cache-control: public, max-age=31536000, immutable` |
| Page's `<meta name="smriti-build">` | `fd9dc319eed73742`, the same as version.json |

`/about` needs a signed-in user, so its `web_build` was checked by the tests, not with
curl. An app still running pre-r0036 code has no version check, so it won't show the
notice. Its photo upload works now through POST (small photos; a large one gets "Photo
too large … Reload Smriti"). Apps loaded from r0037 on will show the notice at the next
deploy that changes the web app.

## Checklist (manual section 5)

- Row 14.17: added under phase 14, depends on 14.16, status Done, start and completed
  2026-12-07, blocker None, Friday Win, report path.
- `make tracker` and `make tracker-check` pass.
- Merge gate: lint, integration tests, web tests and web build.
