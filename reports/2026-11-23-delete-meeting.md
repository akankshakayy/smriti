# Deleting a meeting (13.2.5 / 21.6)

**Date:** 2026-11-23 · **Branch:** `feat/delete-meeting` · Checks: lint, 632 Python tests, 93 web tests and the web build passed (stop-on-failure check script).

## What was built

- **Who can delete:** only the meeting's owner (`owner_id`). Someone it was shared with at owner level cannot (403, audited as a denied `delete`). Others get 404 as usual.
- **Where:** a "Delete meeting" card on the meeting page, shown to the owner only. The owner must type the meeting's title; the button stays disabled until it matches (surrounding spaces ignored). After deletion the page returns to the meeting list with "“<title>” was deleted."
- **API** (`conversations/deletion_api.py`):
  - `POST /conversations/{id}/delete` with `confirm_title`: 200 deleted, 202 waiting for approval, 403 not the owner, 409 while a pipeline stage is running on it, 422 wrong title.
  - `GET /conversations/{id}/deletion`: whether a deletion request is waiting (`pending_approval` / `none`).
- **Maker-checker (optional):** with `MEETING_DELETION_REQUIRES_APPROVAL=true` (default false, in `.env.example`) the request becomes a `meeting_deletion` approval request that a different person (an admin) decides at `/admin/approval-requests`. The owner can't approve their own. On approval the deletion runs as the owner, provided they still own the meeting and are active; the audit entry records the approver and the request id. Filing twice reuses the pending request.
- **What is removed** (`conversations/deletion.py`, `delete_meeting`, one transaction):
  - Through the FK cascade: tracks, chunks, every transcript version, segments, words, PII spans, summaries, action points that came from it, search chunks and embeddings, context summaries, and the snapshots, telemetry and notifications tagged with it.
  - Explicitly, because those rows only mention the meeting's ids inside JSON or through other rows:
    - questions that cite it, plus their agent runs and those runs' snapshots;
    - snapshots whose context names its segments, chunks or action points;
    - tool approvals, notifications, telemetry and queued jobs that mention it;
    - other meetings' follow-up records about it;
    - dependencies that rest on its lines;
    - workspace pins of it.
  - Afterwards, action points elsewhere that depended on one of its action points have their status recalculated.
- **Concurrency:** the meeting row and its pending/running jobs are locked (`FOR UPDATE`). If a stage is running, deletion is refused (409) and nothing changes. Locked pending jobs are skipped by the worker, then deleted.
- **Files:** `Storage.delete_prefix` (new, on the interface and `LocalFileStorage`) removes `conversations/<id>/` **after** the commit, so a rolled-back deletion keeps its audio. A `purge_files` job is queued in the same transaction as a fallback; it is idempotent and only accepts `conversations/<id>/` prefixes.
- **Audit:** one `delete` entry recording the actor and meeting id (plus the approver and request id under maker-checker). It never holds the title or any text.
- **Telemetry writer:** events about a meeting deleted while they sat in the buffer are now dropped. Before this change, the FK error would have failed that whole batch on every retry.

## Tests

- Integration (`test_meeting_deletion.py`, synthetic meetings):
  - only the owner can delete, and only with the right title; denials are audited;
  - after deletion nothing about the meeting is found:
    - every conversation endpoint returns 404, and the meeting is gone from search, questions, action points and notifications;
    - the admin console (with a break-glass grant taken beforehand) shows nothing about it;
    - no row in any table holds its text;
    - its id remains only in `audit_log` and the queued purge job;
    - its files are gone, and other meetings' files are untouched;
  - a running stage gives a 409 with nothing deleted or purged;
  - maker-checker: 202, then an admin approves and the meeting is deleted; the owner cannot approve their own request;
  - **every FK to `conversations` is `ON DELETE CASCADE`**, so a future table keyed to a meeting that doesn't cascade fails this test.
- Unit (`test_storage.py`): `delete_prefix` removes one folder only (`conversations/a/` leaves `conversations/ab/` alone), is safe to repeat, and refuses unsafe prefixes.
- Web (`DeleteMeetingPanel.test.tsx`): the button stays disabled until the title matches; deleting navigates back with the notice; the pending-approval state.

## Not done / notes

- Deletion is permanent. There is no trash or grace period.
- Under maker-checker, the meeting stays fully usable while the request waits, and the owner can't withdraw the request from the page.
