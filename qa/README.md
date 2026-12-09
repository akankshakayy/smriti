# QA checks in a real browser

Checks that need a real browser (image decoding, canvas, file pickers) and so cannot run
in jsdom. They complement the unit tests (`make test`, `make web-test`), which cover the
same paths with the browser parts replaced.

## Profile photo (plan 14.16)

1. `make qa-photos` writes five synthetic test photos to `qa/out/photos/`
   (no real photos are ever kept here):
   - `phone.jpg`: 4032×3024, about 4 MB, EXIF orientation 6 (as a phone camera writes it)
   - `screenshot.png`: a large PNG screenshot, about 9 MB
   - `iphone.heic`: an iPhone-style HEIC, about 2 MB
   - `photo.webp`
   - `tiny.png`: 64×64
2. `QA_USERNAME=… QA_PASSWORD=… make qa-photo-check QA_BASE_URL=<app url>` signs in as
   that member and, at 390 px and 1440 px, picks each photo in Settings > Profile, saves
   the default crop and records what the person sees, the upload request and response
   (method, status, error body, bytes sent), console errors and whether the new photo
   shows at once in the header (phones), the sidebar and Settings; then *Remove photo*.
   Report and screenshots in `qa/out/check/`; exit code 0 only when everything passed.

Use a test member account, never a real person's. The browser is Playwright's Chromium
(`uv run --no-project --with playwright playwright install chromium` once).

## App check: every page, as member and admin (plans 14.18, 14.21)

`make qa-app-check` (needs `make up` and, once per machine, `make db-scratch-setup`):

1. Recreates the scratch database `smriti_qa_scratch` as the scratch role (which cannot
   reach the development database) and migrates it; storage goes to a temporary folder.
2. Seeds **made-up** people and meetings (`qa/app_check/seed.py`: "Meera Sample",
   "Weekly ops sync" with English, Hindi and Hinglish lines, a summary with citations,
   action points with a stated, a Smriti-set and a manual deadline, a meeting with no
   transcript yet). Never real meeting content.
3. Serves the API and the web build together (`smriti_backend.serve`), as deployed,
   with on-prem providers only.
4. `qa/app_check/crawl.py` signs in through the login page as the member and as the
   admin, opens every route plus every internal link found, and records: the tab title,
   console errors, API calls answering 4xx/5xx, buttons and links that do nothing,
   e-mail addresses and phone numbers without a `mailto:`/`tel:` link, placeholder text
   (lorem, TODO, FIXME), images that are not WebP/AVIF/SVG or not lazy below the fold,
   and sideways scrolling at 360 and 390 px; then robots.txt, the noindex meta and the
   sign-in link preview. Full-page screenshots of every page at 360, 390, 768, 1024 and
   1440 px in light and dark.
5. **First-load budget** (14.19): a cold load of the sign-in page, My Smriti and a
   meeting page on a throttled phone (CPU 4×, 1.6 Mbps, 150 ms round trip); the largest
   contentful paint must be under 2.5 s. The report gives each time, the late element
   and every file's download window.

Report: `qa/out/app/report.md` and `report.json`, screenshots in `qa/out/app/shots/`
(`<role>-<page>-<width>-<light|dark>.png`). Exit code 0 only when nothing was found.
`QA_APP_ARGS="--no-shots"` crawls without screenshots; `--keep` leaves the server
running to look around.
