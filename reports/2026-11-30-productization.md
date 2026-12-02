# 22.1–22.4 Productization groundwork (30-Nov)

> **Status (updated 02-Dec): code complete, not merged, not deployed.** The code is on
> branch `feat/organizations-18.1-18.2` (22.1, 22.2) and `feat/third-party-notices`
> (22.3). The 2 failing re-transcribe tests were fixed on 02-Dec (they expected the old
> refusal wording) and a re-transcribe organization test was added; both branches pass
> the full gate (organizations: 951 passed, web tests and build OK). Remaining: your
> confirmation to deploy, then merge. 22.4 waits for the productization document.
> 10.16 (voice enrollment visibility, `reports/2026-12-02-voice-enrollment-visibility.md`)
> is built on top of the organizations branch and ships with it.

Request: "Productization groundwork (Smriti will be offered outside Eko in future). Do
only this." Four items; item 1 is not deployed until confirmed.

These are new plan tasks: **Phase 22 "Productization (offering Smriti outside Eko)"**,
22.1 multi-tenancy, 22.2 per-organization settings, 22.3 third-party notices, 22.4 the
productization checklist. (Plan 18.1/18.2 are the Teams tasks; the code's first draft
referred to them by mistake and now says 22.1/22.2.)

## 22.1 Multi-tenancy foundation

- **`organizations`** table (migration 0041) with one row, **"Eko"**, marked
  `is_operator` (the organization that runs this install).
- **`organization_id` on every tenant-owned table (58)**: users, meetings, tracks,
  transcripts and segments, summaries, action points, glossary, people, workspaces,
  search chunks, questions, notifications, approvals, voiceprints, audit, telemetry,
  snapshots, jobs … All existing rows are backfilled to Eko. The column is added with
  Eko's id as a constant default, which Postgres applies without rewriting rows or
  firing the append-only triggers (audit log, snapshots, corrections); the default is
  then dropped.
- Install-wide tables without it: `app_settings`, `tool_settings`, `eval_runs`,
  `provider_usage_days`, `oidc_login_attempts`. `audit_log`, `jobs`, `llm_snapshots`,
  `telemetry_events` and `agent_runs` allow no organization for install-level rows
  (a failed sign-in, a job about no meeting).
- **Database guard** `smriti_fill_org()` (BEFORE INSERT/UPDATE trigger): fills the
  organization from the row's parent, refuses a row whose parents (meeting, users,
  people, workspaces, action points …) belong to different organizations, and refuses
  any change of a row's organization. So a share, grant, assignment or dependency
  across organizations cannot even be stored.
- Glossary terms and workspace names are unique **per organization**.
- **Scope in the SQL permission helpers**:
  - `access.query.accessible_conversation_ids` (used by every meeting reader: meeting
    pages, segments, summaries, search, Q&A, the agent's tools, the assembler) only
    ever returns meetings of the user's organization, whatever the grants say.
  - `orgs.scope` for everything else: `in_org`, `same_org_user` (a user id from the
    request in another organization answers 404, as if it did not exist),
    `visible_to_admin` / `admin_may_see` for admin lists.
  - Applied to: action points (visibility, assignment by name), users directory,
    sharing, attendees, accountability, glossary / people / workspaces admin, context
    assembler (glossary and people of the user's organization only), search query
    expansion, admin console (events, snapshots, agent runs, approvals, telemetry),
    maker-checker requests, tool approvals, meeting deletion approvals, break-glass,
    performance dashboard and per-meeting metrics, re-transcribe (single, bulk,
    fallback list), admin notifications (a meeting's alert goes only to its
    organization's admins; install alerts to the operator's admins).
  - **Operator-only** (`OperatorAdmin`): the AI kill switch, tool switches, the Status
    page, telemetry stats and eval imports, which affect the whole install.

## 22.2 Per-organization settings

`orgs/config.py`, admin page **Organization** (`/admin/organization`):

| Setting | Who can change it | Eko's default |
|---|---|---|
| Sign-in e-mail domain | operator admins only (a tenant admin setting a domain could take over another company's sign-ins) | `GOOGLE_ALLOWED_DOMAIN` |
| Admin e-mails | the organization's admins | `INITIAL_ADMIN_EMAILS` |
| Glossary and people directory | the organization's admins (per organization through `organization_id`) | existing entries |
| Brand name and logo | the organization's admins (PNG/JPEG/WebP ≤ 256 KB, checked by content; no SVG) | "Smriti", no logo |
| Retention (days) | the organization's admins | none (keep everything) |
| Cloud allow-list | operator admins only (rule 1 approval) | `CLOUD_ALLOWED_RECORDINGS` |

- Eko falls back to the current env values, so nothing changes for Eko. Another
  organization gets **nothing** from Eko's values (fail closed): no domain = nobody
  signs in with Google, no allow-list = no cloud processing.
- Google sign-in routes an account to the organization whose sign-in domain matches
  the token's `hd`, and uses that organization's admin e-mails.
- A cloud allow-list counts only its own organization's meetings.
- The sidebar shows the organization's name and logo; the page shows each setting's
  effective value and where it comes from. Every change is audited (e-mail addresses
  as counts only).
- **Retention is stored, not enforced**: nothing deletes by age yet (the page says
  so, `retention_enforced: false`). Enforcing it belongs with 21.6.

## 22.3 THIRD_PARTY_NOTICES

`THIRD_PARTY_NOTICES.md`, generated by `make notices` (`scripts/third_party_notices.py`
from `uv.lock`, the installed packages' metadata, `web/package-lock.json` and
`licenses/models.toml`); `--check` fails when the file is out of date; tests in
`scripts/tests/test_third_party_notices.py`.

Flagged before offering Smriti as a service:

- **RESTRICTS SERVICE: Indic-Transcribe core and flex** (Indic Open Model License):
  written approval from the licensor needed. Eval-only candidates today, not in the
  pipeline.
- **UNKNOWN: WeSpeaker ResNet34-LM weights** (used by diarization and voiceprints): the
  code is Apache-2.0, the VoxCeleb-trained weights' licence must be checked.
- Copyleft, obligations only when distributing (desktop app, on-prem install at a
  customer): PyAV's bundled FFmpeg (LGPL-2.1+), psycopg (LGPL-3.0), certifi and tqdm
  (MPL-2.0), lightningcss (MPL-2.0, build only).
- Everything else is permissive (MIT, BSD, Apache-2.0 …).

## 22.4 Productization checklist — waiting

`docs/productization.md` and one plan task per "Act on now" item need the document you
said you would paste. Nothing is written for it yet; the tracker row says so.

## Tests

- `backend/tests/integration/test_organizations.py` (20 tests), with two
  organizations ("Eko" and "Acme"), each with users, an admin, a meeting with lines,
  glossary, people and action points:
  rows inherit their organization; the database refuses cross-organization links;
  meetings, break-glass, search (service and API), Q&A, the assembler, action points,
  the admin console, approval requests, the dashboard, people/users admin, glossary
  and workspaces, install-wide switches, organization settings, logo, cloud
  allow-lists and Google sign-in by domain never cross organizations; plus a
  defence-in-depth test that inserts a cross-organization grant behind the trigger's
  back and shows the permission helpers still refuse it (checked to fail without the
  organization filter).
- `web/src/pages/AdminOrganizationPage.test.tsx` (3 tests): list parsing; a tenant
  admin changes their own settings but never the domain or cloud list; the operator
  sees the install defaults and the operator-only fields.
- Migration 0041 down and up on a copy of the dev data (985 lines, 3,550 audit
  entries, all landing in "Eko").
- Full gate (30-Nov): lint passed; integration suite **946 passed, 2 failed**:
  `test_retranscribe.py::test_who_may_and_why_not` and
  `::test_bulk_and_the_fallback_list` (re-transcribe is now limited to the admin's
  organization, and these tests still need updating to match, or the change needs a
  fix). Web tests and build not reached. **Not merged.**

## Deployment

**Not deployed**, as asked (items 1 and 2 ship together: the settings live on the
organizations table). Once this is merged, migration 0041 is on `main`, so the **next deployment
of anything** carries it: merge only when you are ready to deploy it, or deploy
nothing from `main` until you confirm.

## Tracker (manual section 5 checklist, rows 22, 22.1–22.4)

- Project Name "Meeting Summary"; Priority **P0** (new requirement, in the `p0` list).
- 22.1, 22.2: In Progress (plan "Waiting on others"), Start 2026-11-30, Due 2026-12-02;
  Blocker "Akanksha — confirmation to deploy …".
- 22.3: Done, 2026-11-30 / 2026-11-30, Blocker None.
- 22.4: To Be Started, planned start 2026-12-01, no due date yet; Blocker "Akanksha —
  paste the productization document".
- Friday Win "Fri 2026-12-04: …" in every row; Reviewer N/A; Review Result empty.
- `make tracker-check` passed (236 rows; the 9 warnings are older phase-0 dates).

## What is left

- Your confirmation to deploy 22.1/22.2.
- The productization document for 22.4.
- Retention enforcement (with 21.6). There is no API or page to create a second
  organization yet (only the database row); that comes when Smriti is actually
  offered outside Eko.
