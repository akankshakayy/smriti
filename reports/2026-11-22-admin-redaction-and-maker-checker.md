# Admin API redaction, and maker-checker for break-glass

**Date:** 2026-11-22 · **Branch:** `fix/admin-redaction` · **Plan tasks:** 3.5.1 (follow-up), 13.1 (first use)

## 1. Admin API redaction (3.5.1 follow-up)

By default, the admin console returns metadata only (`admin/redaction.py`, used by `admin/console.py`).

| Endpoint | Kept | Redacted (`"[redacted]"`) |
| --- | --- | --- |
| `/admin/snapshots/{id}` (the list never had text) | ids, purpose, model, endpoint, params, template and version, token counts, latency, status, finish reason, context manifest (ids, refs, scores, no text), `messages_chars`, `output_chars`, error **type** | `messages`, `output`, the error message |
| `/admin/events`, `/admin/events/{id}` | ids, type, times, user, conversation, edit distance, `before_chars`, `after_chars`, metadata properties (stage, outcome, attempt, duration, error kind, tool, risk, decision, …) | `before_text`, `after_text`, any other property (free text a client sent) |
| `/admin/agent-runs`, `/admin/agent-runs/{id}` | ids, purpose, status, timings, `goal_chars`, error type; steps: kind, tool, snapshot id, result size, duration, status, error type | `goal` (the question), step `arguments` |
| `/admin/approvals` | ids, tool, risk, status, decider, times, error type | `arguments`, `approved_arguments`, `result` |

- **Full content needs a grant:** a row is shown in full only when the admin holds an active break-glass grant on its conversation.
  - Snapshots, events and runs carry their own conversation; an approval uses its run's.
  - Each full read is audited as `break_glass_read`, with the grant id and `via` (`admin snapshot`, `admin events`, …).
  - When the grant expires, the rows are redacted again.
- **Rows with no conversation stay redacted:** for example a Q&A prompt that holds text from several meetings.
- **Deciding someone else's approval:** an admin who decides another user's approval (`POST /approvals/{id}/decision`) gets the status, decider and times. The arguments, approved arguments and result come back redacted, and the error is reduced to its type. The user the call acts for still sees their own call in full (`GET /approvals`).
- **Grant only, not ownership:** "full content" means an active break-glass grant, as specified. An admin who owns the meeting still sees its console rows redacted; they can read the meeting itself through the normal API.

## 2. Maker-checker for break-glass (13.1, first use)

- **Generic workflow** (`governance/`):
  - `file_request(db, kind, payload, maker)` creates a pending `approval_requests` row;
  - `decide(db, id, checker, approve=…)` applies the kind's registered handler (`register(kind, apply)`) in the same transaction, and stores the result.
- **The maker can never be the checker:** `decide` refuses with `SelfApprovalError`. The API returns 403 and audits the attempt as denied, and a database CHECK constraint (`maker_is_not_checker`) backs this up.
- **Decision API:**
  - `GET /admin/approval-requests` (optional `?status=`);
  - `POST /admin/approval-requests/{id}/decision` with `{decision, comment}`;
  - admins only, audited.
- **`BREAK_GLASS_REQUIRES_APPROVAL`** (default `false` until a second approver is named, plan 0.6):
  - When true, `POST /admin/break-glass` returns **202** `{status: "pending_approval", request_id, …}` and access does not start.
  - A different admin approves, and the grant starts then, lasting the minutes that were requested.
  - Rejecting grants nothing. A second request for the same meeting while one is pending is 409.
  - Approval re-checks that the requester is still an active admin and doesn't already hold a grant.
  - The grant's audit entry records `approved_by` and the request id.
- **Owner notification** (whatever the setting): whenever a grant starts, the meeting's owner gets an in-app `notifications` record (`break_glass_started`) with the grant, the admin, the reason, the expiry and the approver if any.
  - `GET /notifications` and `POST /notifications/{id}/read`: only your own, audited.
  - Delivery outside the app (e.g. Teams) is for later.
- **Data:** migration `0020_approval_requests_notifications`, checked up and down.

## Tests

- **`test_admin_redaction.py` (new):**
  - by default no response from the six console endpoints contains the meeting text, and the metadata is all there (model, version, tokens, lengths, edit distance, error type, result size);
  - with a grant, all six show the text, the reads are audited with the grant id, and a snapshot with no conversation stays redacted;
  - after expiry, everything is redacted again;
  - an admin deciding Alice's approval gets a redacted result, while Alice sees hers in full.
- **`test_break_glass.py` (added to):**
  - the owner is notified (only the owner, and can mark it read);
  - with approval on:
    - the request is pending, with no access and no notice yet;
    - a duplicate request is 409;
    - the requester can't approve or reject their own request (403, both audited as denied), and a member can't decide at all;
    - a different admin approves, then access starts, the checker gets no access, and the owner is notified with `approved_by`;
    - a second decision is 409, and the audit trail is complete;
  - a rejected request never grants access;
  - the database refuses an update where the maker is the checker.
- **Updated:** the console test now expects redacted messages and redacted free-text properties.
- **Checks:**
  - `make lint`: passed.
  - `make test-integration`: 430 passed.
  - `make web-test`: 35 passed.
  - `make web-build`: passed.

## Not done

- **No web screens** for notifications, approval requests or break-glass: API only.
- **Only break-glass uses maker-checker so far.** Glossary, prompts, tools, access grants and retention (13.2.x) don't use it yet.
- **Approval is off by default:** `BREAK_GLASS_REQUIRES_APPROVAL` stays `false` until a second approver exists. Turning it on is a config change.
- **Telemetry properties use an allowlist:** a new property a feature emits will show as redacted in the console until it is added to `METADATA_PROPERTIES`.
