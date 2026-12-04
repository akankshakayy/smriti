# 14.9–14.15 App polish: meeting tabs, phones, flat look, counts, settings, standard features (03–04 Dec)

Requirements added 03-Dec (plan rows 14.9–14.15). No meeting content in this report.

| Task | Branch | Merged |
|---|---|---|
| 14.9 Meeting page: transcript first, with tabs | `feat/meeting-tabs` | 04-Dec |
| 14.11 Calm flat layout, sidebar that scrolls on its own | `feat/flat-layout` | 04-Dec (in `feat/app-basics`) |
| 14.10 Phones | `feat/mobile` | 04-Dec (in `feat/app-basics`) |
| 14.12 Live sidebar counts | `feat/sidebar-counts` | 04-Dec (in `feat/app-basics`) |
| 14.13 Settings area | `feat/settings` | 04-Dec (in `feat/app-basics`) |
| 14.14 Standard app features | `feat/app-basics` | 04-Dec |
| 14.15 Visual check of every page | see below | |

14.10–14.14 were built one on top of the other on 03-Dec, against the "one branch per
feature" rule. They went to `main` as one merge of `feat/app-basics`, which holds each
task as its own commit. Migration 0050 (14.13) needs 0049 (10.29), so `feat/app-basics`
was merged only after `feat/meeting-tabs` and had `main` merged into it first.

## 14.9 Meeting page

- The transcript is the main view. A tab list (`?tab=`, arrow keys) gives Summary,
  Decisions and Commitments (one `SummaryPanel kind` each), Action points (tracked ones,
  else the summary's action items), Speakers (speaker editor and attendees) and Metrics
  (owner only), each with a count.
- A citation sets `seg` and goes back to the transcript at that line.
- Pipeline steps, provider, freshness and *Stop processing* sit under a collapsed
  *Details* control.

## 14.11 Flat layout

- No gradients, glows, blurs, drifting blobs or bouncy hover lifts. The `--clay*` tokens
  now mean a hairline border plus at most a faint drop shadow.
- The sidebar stays fixed and scrolls on its own. The main content scrolls separately.
- The contrast test (WCAG AA on every surface, light and dark) still passes.

## 14.10 Phones (up to 900 px)

- A top bar with the menu button, and the sidebar as a drawer that closes on navigation
  and on Escape.
- A bottom bar: Home, Meetings, Ask, Actions, More.
- Tap targets are at least 44 px, and no page scrolls sideways at 390 px.

## 14.12 Live sidebar counts

- Inbox (pending approvals, proposals, unread notifications), Action points (overdue,
  deadlines waiting for my acceptance) and My Smriti (to confirm).
- Refreshed after a change, when the window gets focus, and every minute.

## 14.13 Settings area (`/settings/:section`, backend `account/`, migration 0050)

- **Profile:** name, photo (PNG/JPEG/WebP up to 256 KB, in Storage), summary language,
  time zone (display only), start page, theme.
- **Notifications:** mute kinds. Safety notices (break-glass, deletion requests) are
  always on.
- **Voice.**
- **Privacy and data:** download my data (`GET /me/export`: redacted transcripts, shown
  summary items and my action points, audited as an export) and who my meetings are
  shared with.
- **Sessions:** each signed-in device, sign out one session or all of them. A signed-out
  session is refused at once (`sid` in the access token).
- **Admin:** links, glossary, people, providers (read-only, from env, rule 7) and service
  tokens.
- **Help:** guide, shortcuts, version (`GET /about`) and feedback (`POST /feedback`, which
  notifies the organization's admins).

## 14.14 Standard app features

- **Global search:** `/`, Ctrl/⌘+K, the sidebar box or the phone top bar. It finds meetings
  and action points by title and people by name, and links to a full transcript search.
  It shows recent meetings before anything is typed and works with the arrow keys, Enter
  and Escape. Everything comes from APIs that already apply the person's permissions
  (rule 4).
- **Toasts:** short confirmations such as "Sharing stopped.", announced to screen readers.
- **First-run tour:** four steps, shown once per person on a browser; Settings > Help
  shows it again.
- **Loading skeletons** replace the spinner. The label stays for screen readers.
- **Confirm before destructive actions:** every `window.confirm` is gone. Removing an
  attendee or a share, deleting the voiceprint, removing the organization logo and the
  admin user actions now ask in an in-app dialog (`useConfirm`).
- **Tests:** `GlobalSearch.test.tsx` (search groups, keyboard, Escape, toasts, tour, confirm
  runs only after the person confirms). The existing tests now click through the dialog.

## Checks

- `make lint`, `make test-integration`, `make web-test` and `make web-build` passed through
  the stop-on-first-failure gate before each merge.
- Migrations 0049 and 0050 go up, down to 0048 and up again on a scratch database.
- Tracker rows 14.9–14.14 pass the manual's section 5 checklist (status Done, both dates,
  Friday Win, blocker "None", reviewer N/A until one is named), and `make tracker-check`
  passes.
