# Admin access: no meeting content by default, break-glass with a reason

**Date:** 2026-11-22 · **Branch:** `fix/admin-break-glass` · **Plan tasks:** 3.5.1, 3.5.2

## 3.5.1: admins cannot read meeting content by default

- **The rule:** being an admin no longer opens any conversation. `access/query.py` used to let admins view and edit every conversation; now an admin sees only:
  - meetings they own or that were shared with them, like anyone else;
  - meetings for which they hold an active break-glass grant (below).
- **What admin rights still cover:** users, roles, tools, settings (glossary, people, workspaces) and the admin API.
- **One place to change:** every read of meeting data already goes through `restrict_to_accessible`. So the rule holds everywhere, with no endpoint-by-endpoint filtering:
  - the meeting, transcript, summary, tracks and audio, and pipeline status;
  - search, both keyword and vector;
  - the agent's tools, Q&A answers and context assembly;
  - telemetry access checks.
- **What an admin without access sees:**
  - 404, exactly as a stranger would (the denial is audited);
  - empty search results;
  - "unknown" from Q&A;
  - no listing of the meeting;
  - `my_access` no longer reports `editor` for admins.

## 3.5.2: break-glass access with reason and audit

- **Request:** `POST /admin/break-glass` with `{conversation_id, reason}`.
  - The reason must be 20 to 2000 characters.
  - Admins only (403 otherwise); 404 for an unknown conversation; 409 if the admin already has an active grant for it.
  - Access starts immediately and lasts `BREAK_GLASS_MINUTES` (default 120, configurable, documented in `.env.example`).
- **What it allows:** one admin, one conversation, **read-only**. Edits, uploads and sharing stay 403. Another admin gets nothing from it.
- **Expiry:** `accessible_conversation_ids` checks the grant against the database's own clock. An expired grant, a revoked grant, or a grant held by someone who is no longer an admin stops working on the next request, with no job. Q&A answers that cite the meeting are then withheld.
- **Review and revoke:**
  - `GET /admin/break-glass` lists every admin's grants, newest first (`?active_only=true` for current ones), for the weekly review;
  - `POST /admin/break-glass/{id}/revoke`: any admin can end any grant.
- **Audit:**
  - granting is an audit entry holding the reason, the conversation, the duration and the expiry;
  - revoking and listing are audited too;
  - **every read through a grant** adds a `break_glass_read` entry holding the grant id, how it was read and the path.
- **Where reads are audited:** `access.break_glass.audit_reads` is called from:
  - the conversation routes (in `require_conversation_access`, in its own transaction, so the read is on record even if the request fails afterwards);
  - the conversation list;
  - `GET /search`;
  - the agent's `search_transcripts` tool;
  - `POST /questions` about a meeting;
  - `GET /questions/{id}`.
- **Data:** migration `0019_break_glass_grants`, checked up and down. A grant is deleted with its conversation.

## Tests

**New file: `backend/tests/integration/test_break_glass.py`**

- **No grant:** an admin gets 404 on the meeting, its transcript and its summary. Search returns nothing, the meeting isn't listed, asking about it is 404, and a general question gets "unknown". The denials are audited.
- **With a grant:**
  - the admin can read the meeting, transcript and summary, find it in search, and ask about it (an answer with citations);
  - `my_access` reads `viewer`;
  - renaming a speaker and sharing are 403, and another admin still gets 404.
- **After expiry:** everything is 404 again, search is empty, the Q&A answer is withheld, the grant lists as inactive, and a new grant can be requested.
- **Audit:** the grant entry holds the reason. `break_glass_read` entries cover the meeting routes, search, the list, the question, the agent's search and reading the answer, all with the grant id. The owner's own reads are never logged as break-glass.
- **Revoke and demotion:** revoking (by another admin, audited) or demoting the admin ends access at once.
- **Request rules:** non-admin 403, short reason 422, unknown meeting 404, duplicate 409. The duration setting is honoured.

**Existing tests updated to the new rule:**

- access control: admins can't read, list or search; their denial is audited; the query helper returns nothing for an admin at every level; an admin sharing gets 404;
- search, summaries, tracks, pipeline status and shares: an admin now gets 404 or nothing;
- `my_access`: 404 without a grant, `viewer` with one.

**Checks:**

- `make lint`: passed.
- `make test-integration`: 423 passed.
- `make web-test`: 35 passed.
- `make web-build`: passed.

## Not done, and open points

- **The admin API still shows meeting content.** Admin API access was kept as asked, but some console endpoints carry meeting text:
  - `/admin/snapshots/{id}` (full LLM prompts, which include transcripts and answers);
  - `/admin/events` (transcript edits with before/after text);
  - `/admin/agent-runs` (questions asked);
  - `/admin/approvals` (tool arguments and results).

  The same applies to deciding another user's tool approval (`POST /approvals/{id}/decision`), which returns the tool's result. These need a decision: redact, or put them behind break-glass too.
- **No second person approves a grant.** Grants are granted immediately. The plan's sheet ties 3.5.2 to maker-checker and a weekly review, but no second approver is named yet (risk R5). The list endpoint supports the review; nothing schedules it or notifies the meeting owner.
- **No web screen for break-glass:** it is API only. In the web app, admins now see only their own and shared meetings.
- **3.5.3** (developers get no access to production data): not in scope, not touched.
