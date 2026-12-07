# 14.16 Profile photo upload works with any phone photo (2026-12-07)

## What was live and why it failed

- **Live release before the fix: r0035** (deployed 2026-12-04). Its photo code is the same
  as `main` before this branch.
- **The earlier photo fix was never merged or deployed:** no branch, stash or commit holds
  one; the feature only exists as first shipped in 14.13 (a361d77).
- **Causes found:**
  1. The web app uploaded with **POST**, but the route is **PUT /me/photo**, so *every*
     photo got `405 {"detail":"Method Not Allowed"}`. Live confirms it without signing in:
     `POST /smriti/api/me/photo` → 405, `PUT` → 401.
  2. Nothing was resized: the server allows 256 KB, so even with PUT a phone JPEG, a
     screenshot PNG, a HEIC and a WebP were refused (413 "at most 256 KB"); only a tiny
     PNG fitted.
  3. The picker accepted only `image/png,image/jpeg,image/webp`: no camera and no HEIC
     on phones.
  4. The sidebar refetched the photo only when `has_photo` changed, and the photo was
     cached for 5 minutes, so a new photo did not show at once.

## Reproduced (before the fix)

Live was **not** tested signed in: there was no test member on live, and the user chose
"skip live, test locally". The reproduction ran on a local copy of the same release
(production build served by `smriti_backend.serve`, a test member), in Chromium with
Playwright (`qa/photo_check.py`).

| File | Size | 390 px and 1440 px: what the user sees | Request → response | Console |
|---|---|---|---|---|
| phone.jpg (4032×3024, EXIF rotated) | 4.0 MB | "Method Not Allowed" | POST /me/photo → 405 `{"detail":"Method Not Allowed"}` | 405 resource error |
| screenshot.png | 8.5 MB | same | same | same |
| iphone.heic | 2.0 MB | same | same | same |
| photo.webp | 556 KB | same | same | same |
| tiny.png (64×64) | 0.3 KB | same | same | same |

"Remove photo" could not be checked because no photo could be saved. A direct PUT gave
413 for the first four files and 200 for tiny.png.

## Fix

- **Browser** (`web/src/lib/photo.ts`, `components/PhotoCropper.tsx`):
  - The photo is read with its EXIF orientation applied.
  - The person crops a square (drag, zoom slider or buttons, arrow keys and +/-).
  - It is saved as a **512×512 JPEG under 240 KB**: quality steps down from 0.9 until the
    file fits. Nothing is uploaded before *Save photo*.
  - Transparent images get a white background.
- **HEIC:**
  - Safari decodes it natively. Other browsers convert it with **heic-to 1.6.7**
    (LGPL-3.0, pinned). It is loaded only when a HEIC photo is picked, as its own
    replaceable file.
  - The licence note is in THIRD_PARTY_NOTICES (new `[npm_note]` in
    `licenses/models.toml`).
  - If conversion fails, the message says how to choose a JPEG instead.
  - The CSP gained `'wasm-unsafe-eval'` and `worker-src 'self' blob:`: heic-to runs
    WebAssembly in a blob worker. `'unsafe-eval'` and `'unsafe-inline'` are still refused.
- **Picker:** `accept="image/*,.heic,.heif"`, so phones offer camera and gallery.
- **Upload:** sent as **PUT**. `upload()` now takes the method.
- **Server:**
  - The type is still checked by content.
  - Plain messages: 413 "Photo too large: …", 415 "Unsupported format: …", and a HEIC
    sent unconverted gets 415 explaining that HEIC is converted before upload.
  - The UI shows the server's message; the crop dialog stays open so the person can try
    again.
- **No stale photo:**
  - `photo_version` (from the storage key) is in `/auth/me` and the photo reply.
  - Every reader fetches `/me/photo?v=<version>` through `useMyPhoto`.
  - On phones the top bar has the avatar too.
  - Header, sidebar and Settings switch at once. "Remove photo" clears all three.

## Tests

- Backend (`test_settings_area.py`):
  - each file type: JPEG, WebP and tiny PNG accepted; a 4 MB phone JPEG → 413 "Photo
    too large"; HEIC → 415 with the HEIC message; PDF → 415 "Unsupported format"; the
    browser's declared type is ignored;
  - a new photo gets a new version.
- CSP assertions updated (`test_security_headers.py`).
- Web:
  - `lib/photo.test.ts`: HEIC detection by type, name or bytes; crop kept inside the
    photo; non-images refused; HEIC converted, or the plain message when it can't be.
  - `ProfilePhoto.test.tsx`: picker accept, crop then PUT, "Photo saved.", the new
    version in header, sidebar and Settings; 413 shown; HEIC error shown; Remove photo.
- **QA suite** (`qa/`, `make qa-photos`, `make qa-photo-check`, `qa/README.md`): the five
  synthetic files above, checked in a real browser at 390 and 1440 px.

### After the fix (local copy of this branch)

| File | 390 px | 1440 px | Sent (whole form) |
|---|---|---|---|
| phone.jpg | "Photo saved.", PUT 200, header + Settings updated | "Photo saved.", PUT 200, sidebar + Settings updated | 44 KB |
| screenshot.png | same | same | 44 KB |
| iphone.heic | same (converted in the browser) | same | 35 KB |
| photo.webp | same | same | 58 KB |
| tiny.png | same | same | 7 KB |

- No console errors.
- "Remove photo" works at both widths.
- The phone JPEG shows upright: its EXIF rotation was applied.

## Checklist (manual section 5)

- Row 14.16 updated: status Done, start and completed 2026-12-07, depends on 14.13,
  blocker None, Friday Win, report path.
- `make tracker` and `make tracker-check` pass.
- Merge gate: lint, integration tests, web tests and web build.

## Live after deploying: release **r0036**

- Deployed 3744e74 as **r0036** (live, `DEPLOY_OK_VERIFIED`; snapshot sha256 2b1dd00225ca;
  rollback target r0035).
- Checked on https://indev.eko.in/smriti/ **without signing in**: at the user's choice no
  test member was used on live, so the signed-in steps above were run on a local copy of
  the same code, not on live.

| Check | Before (r0035) | After (r0036) |
|---|---|---|
| `PUT /api/me/photo`, not signed in | 401 | 401 (the route the app now uses) |
| What the app sends | POST, which got 405 | PUT (seen in the live bundle) |
| Picker accepts | `image/png,image/jpeg,image/webp` | `image/*,.heic,.heif` |
| HEIC converter file `assets/heic-to-*.js` | none | served (200, 3.2 MB, loaded only for HEIC) |
| CSP | `script-src 'self' <hash>` | adds `'wasm-unsafe-eval'` and `worker-src 'self' blob:` |

`POST /api/me/photo` still returns 405; the app no longer sends POST.

**Still to do:** a signed-in pass on live with a test member account:

```
QA_USERNAME=… QA_PASSWORD=… make qa-photo-check QA_BASE_URL=https://indev.eko.in/smriti
```
