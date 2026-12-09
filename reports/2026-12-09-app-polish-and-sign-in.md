# 14.19 Polish the look: colours, motion, illustrations, waveform, first-load speed

Two branches, both merged to `main`:

- `feat/palette` (merged as `4f56075`): the new palette.
- `feat/motion-and-art`: motion, illustrations, live waveform, processing timeline and a
  first-load budget for phones.

14.20 (sign-in page) and 14.21 (page checks before every release) are separate plan tasks
and are not part of this report.

## 1. Palette: bottle green, bone and vermillion

Chosen by the user from a preview; every token and its measured contrast is in
`docs/design-guide.md`.

- All colours stay tokens in `web/src/styles/theme.css` (light and dark). Token names are
  kept from 14.11, so no component had to learn new names: `--violet*` / `--accent-text`
  are now the bottle-green primary, `--on-primary` the text on it.
- Vermillion is used only for the record button, the live dot and large icons
  (`--vermillion`), and for vermillion words and `.btn-vermillion` (`--vermillion-text`).
- Error red always comes with an icon (`.pill-danger`, `.danger-text`), so it never relies
  on colour alone.
- Buttons, icon circles, avatars, pipeline steps, the recorder, charts (`--chart-1..3`),
  the favicon and the link-preview image (`scripts/og_image.py`) all use the palette.
- `web/src/styles/contrast.test.ts` now checks every text token on every surface **and every
  filled colour with its text** at WCAG AA (4.5:1), in both themes.

## 2. Motion

- Tokens in `web/src/styles/motion.css`: `--dur-1` 150 ms, `--dur-2` 200 ms, `--dur-3`
  250 ms, `--ease-out`. Pages ease in (`.page-enter`), meeting tabs fade (`.tab-enter`),
  buttons press to 98 %.
- Everything is off with `prefers-reduced-motion`.
- `web/src/styles/motion.test.ts` fails on any one-off transition longer than 250 ms, any
  looping animation other than the status, loading and recording indicators, or a
  missing reduced-motion block.

## 3. Illustrations

- `web/src/components/Art.tsx`: original flat line drawings in the palette tokens (bottle
  green ink, soft green fills, a vermillion dot only for "live"), 160×120, `aria-hidden`.
  No stock or copied art.
- Used in empty states (`<Empty art={…}>` on Meetings, Action points, Inbox, Search), the
  404 page, the first-run tour and My voice.

## 4. Live waveform and processing timeline

- `components/LiveWaveform.tsx`: a waveform next to the level meter while recording. It is
  decoration only: hidden from screen readers and not drawn with reduced motion. Tests:
  `LiveWaveform.test.tsx`.
- `components/ProcessingTimeline.tsx`: the meeting page shows the pipeline as a timeline
  (done / running for how long / waiting, incl. "waiting for the AI usage limit to reset
  (until …)" / failed / stopped / upcoming), built only from the stage status the backend
  reports. Tests: `ProcessingTimeline.test.tsx`.

## 5. First-load budget on a phone

Budget (in `docs/design-guide.md`): largest contentful paint under 2.5 s on a mid-range
Android phone over 4G (CPU 4× slower, 1.6 Mbps, 150 ms round trip, cold cache).

What changed:
- Pages load their code when first opened (`React.lazy` in `App.tsx`). The page the
  browser opened is fetched next to the sign-in check, and a meeting page's Devanagari
  font with it.
- The web build is gzip-compressed by the server (`serve.py`, `GZipMiddleware` on the web
  mount only, at least 1 KB): the main script goes from about 560 KB to about 170 KB.
  **API answers are not compressed**: they carry tokens next to text people typed, which
  compression could leak (BREACH). `test_serve.py` checks both.

Measured with `make qa-app-check` (new step 5 in `qa/app_check/crawl.py`, which fails above
the budget and lists the late element and every file's download window):

| page | before | after |
|---|---|---|
| Sign-in | 3.6 s | 1.2 s |
| My Smriti | 4.3 s | 1.9 s |
| Meeting page | 5.0 s | 2.4 s |

## 6. Checks

Merge gate on `feat/motion-and-art`, every step stopping at the first failure:
`make lint`, `make test-integration`, `make web-test`, `make web-build`: all passed
(`ALL CHECKS PASSED`). No migration in either branch.

## 7. Tracker

Plan row 14.19: Done, started and completed 2026-12-09. `make tracker` and
`make tracker-check` pass. Manual section 5 checklist on the 14.19 row: exact project name
"Meeting Summary"; Priority P0; Status Done with start and due dates; Dependency / Blocker
"None"; Friday Win "Fri 2026-12-11: The app looks calm and polished and stays fast on
phones"; Reviewer N/A (none named yet); Review Result empty until the user reports a
decision; Notes point to this report. Passed.

## 8. Not done / next

- Not deployed by this task: deploy with eko-deploy (upload HEAD first) when wanted.
- 14.20 sign-in page and 14.21 automatic page checks remain To Be Started.
