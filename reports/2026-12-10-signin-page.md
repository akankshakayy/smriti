# 14.20 Sign-in page: before/after, feature accordion, parallax, Google first

Branch `feat/signin-page`. The sign-in page now shows what Smriti does with a meeting
before anyone signs in. All content is made up (design guide: never real meeting content
on the landing page) and says so.

## What changed

- **Order.** Phones: brand, headline, the sign-in card (Google first, password or the
  emergency admin sign-in below it as before), then the showpiece. Wide screens: the card
  sits beside the headline and comparison and stays in view while scrolling.
- **Logo links home** (`a[href="/"]`, labelled "Smriti home").
- **Before/after comparison** (`components/SignInShowcase.tsx`, `BeforeAfter`): six made-up
  lines of a Hinglish ops meeting (Roman and Devanagari, anonymous speakers, `S1`–`S6`)
  against what Smriti keeps: 1 summary point, 1 decision, 2 action points (one with a
  stated deadline, one "Set by Smriti – please accept", one owner unknown), each with
  citations. The divider is a native range input (mouse, finger, arrow keys, screen
  readers; 15–85 %). Each side reflows into its part so both stay readable at any position.
- **Feature accordion** (`FeatureAccordion`): 6 items (languages, speakers named only when
  sure, cited summaries, honest deadlines, questions with sources, privacy), one open at a
  time, `aria-expanded` / `aria-controls`. Each opens a small sample screen drawn with the
  app's own styles, labelled "Sample screen: …". Not bitmap screenshots: they follow light
  and dark mode and add no image bytes to the first load.
- **Subtle parallax**: the headline drifts at 0.06× and the wave at −0.15× of the scroll
  (capped at 800 px), on one `requestAnimationFrame` per scroll. With reduced motion no
  listener is attached and the CSS transform is removed.
- **Ambient wave**: one slow (24 s) loop behind the headline in the soft green token. It is
  the only loop outside the status, loading and recording indicators; `motion.test.ts`
  checks that it appears only as `.login-wave` and stops with reduced motion.
- Docs: `docs/design-guide.md` (sign-in section), `CLAUDE.md` (web app line).

## Numbers

| check | result |
|---|---|
| Sideways scroll at 360 / 768 / 1280 px, light and dark | none (scroll width = viewport width in all 6) |
| First load, sign-in page (throttled phone: CPU 4×, 1.6 Mbps, 150 ms) | 1.4 s (budget 2.5 s; was 1.2 s) |
| First load, My Smriti | 2.3 s |
| First load, meeting page | 2.4 s |
| Sign-in page transfer | 279 KB (the Devanagari font is now fetched for the sample lines; it is not the largest paint) |
| `make qa-app-check` | 0 problems |
| New web tests | 4 (Google before password, logo link, slider by keyboard, one feature open) + 1 motion test |

Gate: `make lint`, `make test-integration`, `make web-test`, `make web-build`: see the merge
commit; merged only after all four exited 0. No migration.

## Tracker

Plan row 14.20: Done, started 2026-12-09, completed 2026-12-10. `make tracker` and
`make tracker-check` pass. Manual section 5 checklist on the row: project "Meeting
Summary", P0, Done with both dates, blocker "None", Friday Win "Fri 2026-12-11: The
sign-in page shows what Smriti does at a glance", Reviewer N/A, Review Result empty, Notes
point here. Passed.

## Note for 14.21

The meeting page's first load (2.4 s) is close to the 2.5 s budget, so a single
measurement could fail a deploy by chance. 14.21 measures each page more than once and
uses the median.
