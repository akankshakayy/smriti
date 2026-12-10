# 14.21 Page checks before every deploy

Branch `feat/page-checks`. The app check from 14.18 now covers the full list of page
checks and runs automatically before every deploy; any problem stops the deploy.

## The gate

`python scripts/eko_deploy.py deploy` (and the new `make deploy` = upload + deploy):

1. Refuses if the checkout has uncommitted changes.
2. Refuses unless this checkout's HEAD is the commit uploaded to the server
   (`DEPLOYED_COMMIT`), so the checked code is exactly the deployed code. This also turns
   the old "upload first" lesson into a rule the script enforces.
3. Reuses a passing full run for the same commit (`qa/out/app/passed.json`, written only
   by a run with screenshots on a clean checkout); otherwise runs `make qa-app-check` now.
4. Any failure prints `deploy gate: …` and returns 1; eko-deploy is never called.

Tests: `scripts/tests/test_eko_deploy_gate.py` (7: runs and deploys; failing checks stop it;
uncommitted changes stop it; wrong or missing upload stops it (2 cases); a pass for the
same commit is reused; a pass for another commit is not).

## The checks (every page as member and admin, made-up data)

| check | how |
|---|---|
| Broken links | every internal link found is opened; one that shows "Page not found" is reported with the page that linked it; addresses with `undefined`/`null`, empty `mailto:`/`tel:` |
| Titles | every page has its own tab title (not just "Smriti") |
| noindex | robots meta `noindex`, robots.txt disallows all, description and link-preview image present |
| 404 | `/no-such-page` shows "Page not found" with a link to My Smriti |
| Footer year | sign-in page and Settings > Help show © this year (IST) |
| Logo link | the logo (built-in or the organization's) links home on every page, at every check width, and on the sign-in page |
| Image sizes | WebP/AVIF/SVG, lazy below the fold, width/height set, at most 2.5× wider than shown, at most 300 KB |
| Sideways scroll | at 360, 390, 768 and 1280 px on every page and the sign-in page |
| Screenshots | 360/390/768/1024/1440 px, light and dark; each checked for the crash page |
| First-load budget | median of 3 cold loads per page on a throttled phone (CPU 4×, 1.6 Mbps, 150 ms), largest paint ≤ 2.5 s; a failure on a busy machine (load ≥ 0.5 per CPU) says so and still fails |

The rules live in `qa/app_check/rules.py`, apart from the browser code, with a unit test
each (`qa/tests/test_page_rules.py`, 21 tests, now in the Python test suite).

**Live check that it blocks:** a temporary broken link and a wrong footer year on
Settings > Help (reverted) made the run exit non-zero with 4 problems (both faults, for
member and admin), the broken link named with the page that linked it.

## First load

The meeting page sat close to the budget (single runs up to 2.69 s), which would make the
gate fail by chance. Two changes:
- The session is resumed as soon as the main script runs (before React's first render),
  one shared request (`lib/prefetch.ts`, `main.tsx`, `AuthContext`).
- When a meeting page is opened directly, its meeting record (the title, its largest
  paint) is fetched next to `/auth/me`, not after the app has rendered; the page takes
  that answer once (tests: `lib/prefetch.test.ts`, 2).
- Tried and reverted: loading the Devanagari font after the meeting record. The
  transcript was then redrawn when the font arrived and the largest paint moved to 3.4 s.

Final full run (laptop load 0.45 per CPU, another session's tests had just finished):

| page | runs (ms) | median |
|---|---|---|
| Sign-in | 1704, 1948, 1988 | 1.9 s |
| My Smriti | 1864, 2120, 2732 | 2.1 s |
| Meeting page | 2448, 2484, 2788 | 2.5 s (2484 ms) |

49 pages, 490 screenshots, 0 problems, 369 s. The meeting page still has little margin on
this laptop. If the gate starts failing there, the next step is a lighter main script, not
a higher budget.

## Merge gate

`make lint`, `make test-integration`, `make web-test`, `make web-build`: merged only after
all four exited 0. No migration.

## Tracker

Plan row 14.21: Done, started and completed 2026-12-10. `make tracker` and
`make tracker-check` pass. Manual section 5 checklist on the row: project "Meeting
Summary", P0, Done with both dates, blocker "None", Friday Win in the row, Reviewer N/A,
Review Result empty, Notes point here. Passed.
