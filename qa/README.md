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
