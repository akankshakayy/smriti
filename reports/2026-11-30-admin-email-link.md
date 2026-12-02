# 3.10 Link the bootstrap admin "akanksha" to its Google sign-in (30-Nov)

Request: on the server, give the bootstrap admin "akanksha" the e-mail
akanksha.kashyap.intern@eko.co.in (audited) so the first Google sign-in links to it;
check no other account has it; if a duplicate already exists, delete nothing, report
it and propose a merge; say when it is safe to sign in with Google.

## What was found

- "akanksha" was created by the start-up bootstrap **with no e-mail**, and Smriti had
  no way to add one (no API, and the deploy login cannot run commands in the
  container).
- The server log shows a **completed Google sign-in at 15:24 IST today**
  (`POST /api/auth/google/complete 200`), after which that session opened My Smriti,
  Meetings and the Voice page. It made no changes: no uploads, enrolment or edits were
  logged, only reads. With no account holding the e-mail, Google sign-in creates a
  new member (made admin by `INITIAL_ADMIN_EMAILS`). So **a second account with that
  e-mail very probably exists**, most likely username `akanksha.kashyap.intern`.
  This is not yet confirmed from the database: see "Status".

## What was built (merged, pushed: 871c2d8)

`ADMIN_BOOTSTRAP_EMAIL` (start-up, `cli.bootstrap_admin_email`, run by the supervisor
after the admin bootstrap):

- Sets the e-mail on the bootstrap admin **only if** it has none and **no other
  account** (any letter case) has it. Audited as an `edit` on the user, with no actor
  (start-up) and `{"email": {"from": null, "to": "set"}}`, never the address.
- Never overwrites an e-mail. Idempotent: leaving it set does nothing on later starts.
- If another account has the e-mail, it **changes nothing** and logs
  `admin bootstrap e-mail: DUPLICATE: account '<username>' (id, role, active, created)
  … holds {meetings_owned, action_point_assignments, voiceprint, preferences,
  google_identities}`, naming the account but never the address.
- Tests: `test_deployment_ops.py` (set once and audited, idempotent, never overwritten;
  a duplicate blocks it and is reported without the address). Gate: lint,
  930 integration tests, 139 web tests and the web build passed.
- Secret `ADMIN_BOOTSTRAP_EMAIL` declared in `eko-deploy.toml`, pushed with
  `eko_deploy.py`, and **already stored on the server** (write-only).

## Status: not yet run on the server

The deploy that would run the step was refused by the session's permission check (it
was not explicitly requested this time). After `python scripts/eko_deploy.py upload &&
python scripts/eko_deploy.py deploy`, check the result with
`python scripts/eko_deploy.py logs | grep "admin bootstrap"`:

- `set on 'akanksha' (audited)`: no duplicate. Safe to sign in with Google.
- `DUPLICATE: account '…'`: expected. Nothing has changed; see the merge proposal.

This deploy carries `main` only. The organizations work (22.1/22.2) is on its own
branch and is not included.

## Proposed merge of the duplicate (needs your approval; nothing deleted)

A one-time, audited `merge_account` operation (a maker-checker kind, so a second admin
decides once one exists; run as a start-up step like the one above):

1. Move to "akanksha" everything the duplicate holds:
   - Meetings owned (`conversations.owner_id`) and shares (`conversation_access`;
     where both have one, keep the higher level).
   - Action point assignments (`action_point_assignees.user_id`; where both are
     assigned, keep one), deadlines they set or accepted, and decisions.
   - Confirmed speaker names (`speaker_names.user_id`), attendance and workspace
     memberships.
   - Voice enrolment and voiceprint, only if "akanksha" has none (else kept as is and
     reported).
   - Preferences, only if "akanksha" has none.
   - Notifications.
   - The **Google identity** (`user_identities`), so the next Google sign-in lands on
     "akanksha".
2. Clear the e-mail on the duplicate, **deactivate** it (not delete: the audit log,
   telemetry and snapshots keep pointing at it, and they are append-only), then set
   the e-mail on "akanksha" (the step above does this on the next start).
3. One audit record on each account: who approved, and the counts moved per table.
   Never the address.

From the log, the duplicate seems to hold only its Google identity (and possibly
preferences). The merge is then mostly step 1's identity move plus step 2.

## When it is safe to sign in with Google

- **No duplicate in the log**: right after the deploy.
- **Duplicate in the log**: after the merge. Until then, a Google sign-in keeps using
  the duplicate account; nothing is lost, but "akanksha" keeps no Google link.
  Password sign-in stays on (`PASSWORD_LOGIN_ENABLED=true`), so "akanksha" remains
  usable.

## Tracker (manual section 5 checklist, row 3.10)

- Project Name "Meeting Summary"; Priority P2; Status In Progress, Start 2026-11-30,
  Due 2026-12-04; Friday Win "Fri 2026-12-04: …".
- Blocker: "Akanksha — confirm which account the 30-Nov 15:24 Google sign-in created
  and approve merging it into "akanksha" (or keep both), then confirm Google sign-in
  works so password sign-in can be turned off". The IT redirect-URI blocker is removed,
  because a real sign-in succeeded.
- Notes add this report. Reviewer N/A, Review Result empty.
- `make tracker-check` passed (231 rows, the 9 old phase-0 warnings).
