# 18.6 (part 1): daily e-mail of approved meetings — 2026-12-21

## What it does

- After a meeting's summary has been checked by the evaluator, its **owner** is asked
  once (Inbox notification and a *Meeting e-mails* card in the Inbox; also a *Daily
  e-mail* card on the meeting's Summary tab) whether it may be e-mailed, and to whom.
- Recipients come from the owner's own list (Settings > Notifications): add, rename,
  switch off, remove. Addresses must be in `MEETING_EMAIL_DOMAINS`, else the
  organization's sign-in domain (eko.co.in on the server).
- **Nothing is sent without the owner's yes for that meeting.** With two or more
  approved meetings waiting, nothing is sent until the owner says how to group them
  (all in one e-mail, one per meeting, or their own groups); approving another meeting
  asks again. Grouping decided after the sending time sends at once.
- The worker queues one `meeting_email` job a day after `MEETING_EMAIL_TIME` (21:00
  IST). Each recipient gets their own e-mail with only the meetings chosen for them:
  summary items shown to employees (unsupported ones never; partial ones marked "check
  this"), decisions, commitments and cited action points (assignee or "unknown",
  deadline with its source), read with the owner's permissions at sending time, through
  `for_channel` (every claim cited, PII scrubbed), with links to the cited lines.
- A failed send keeps the meetings approved (tried again next evening) and tells the
  owner; no mail server set = e-mails wait and the owner is told.
- Privacy: `meeting_emails` rows hold ids and states and cascade with the meeting;
  `meeting_email_sends` and the audit log (`export`) hold counts, ids and an error type,
  never addresses or text. Only `meeting_email/mailer.py` talks to the mail server.

## Files

Backend `meeting_email/` (models, service, router, mailer, testing), migration
`0062_meeting_email` (checked up, down, up on a scratch database), settings
`MEETING_EMAIL_*` and `SMTP_*` (`.env.example`), worker stage `meeting_email` and the
ask after `evaluate_summary`; web `components/MeetingEmails.tsx` wired into the Inbox,
the meeting page (Summary tab, owner only) and Settings > Notifications; notification
texts in `InboxPage.notificationText`; CLAUDE.md section.

## Tests

`backend/tests/integration/test_meeting_email.py` (6): recipient list rules (domain,
duplicates, only my own); the owner is asked once, only when enabled; only the owner
decides (403 audited), one meeting sent to two recipients, cited, unsupported item
left out, phone number scrubbed, audit without addresses, never sent twice; several
meetings wait for grouping and each recipient gets only theirs; declined meetings and
mail failures send nothing; the evening job is queued once after 21:00 IST.
Gate: `make lint`, `make test-integration`, `make web-test`, `make web-build` all green
before merge.

## To go live

1. A sending account: for Google Workspace `SMTP_HOST=smtp.gmail.com`, `SMTP_PORT=587`,
   `SMTP_USERNAME=<sending address>`, `SMTP_PASSWORD=<Google app password>` (a secret,
   `eko_deploy.py secrets`, never in code).
2. `MEETING_EMAIL_ENABLED=true` in `eko-deploy.toml`, deploy.

## Not done (rest of 18.6)

Weekly digests, per-user frequency, Teams delivery (18.2).

## Checklist (manual section 5)

Row 18.6 checked: status In Progress (rest of the task remains), start and due dates
set, blocker names who and what (the mail account), Friday Win present, reviewer N/A,
`make tracker-check` passed.
