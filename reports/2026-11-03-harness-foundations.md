# Harness foundations: telemetry, agent traces, tool registry, admin API

**Date:** 2026-11-03
**Branches:** `feat/telemetry` (merged `0231e3c`), `feat/agent-harness` (merged `b82726c`)
**Checks at merge:** lint ✅ · 314 Python tests ✅ · 29 web tests ✅ · web build ✅ · migrations 0012 and 0013 go up and down cleanly, `alembic check` finds no drift

## Summary

The four harness pieces from CLAUDE.md ("Harness engineering") are built, tested and merged. The work went on two short branches (CLAUDE.md asks for one per feature): telemetry, then the agent harness (traces, tool registry, approvals, kill switches), whose pieces depend on each other.

## 1. Telemetry

- **Storage:** a `telemetry_events` table (migration 0012) holds `transcript_edited`, `summary_item_edited`, `answer_copied`, `summary_accepted`, `question_asked` and `approval_decided`.
  - Edits store the before and after text plus the character edit distance.
  - Texts over 20,000 characters are cut and flagged.
  - Events about a meeting are deleted with it, since they can hold its text.
- **Writing never touches the request path:** recording an event (`emit()`) only adds it to an in-memory buffer and returns. A background thread does everything that takes time:
  - computes edit distances;
  - drops events about meetings the user can't see (rule 4);
  - writes events to the database in batches.
- **Failure handling:**
  - If the buffer fills, events are dropped and counted, never waited for.
  - A failed write keeps its events for the next attempt.
  - Shutdown writes whatever is still buffered.
- **Endpoint:** `POST /telemetry/events` (logged in) answers 202 immediately. Server code calls `get_telemetry().emit(...)`.
- **New dependency:** `rapidfuzz`, a fast C++ edit-distance library (MIT). Two 11,700-character texts take 3.5 ms. A pure-Python version would hold Python's global interpreter lock and slow requests even from a background thread.
- **Settings:** `TELEMETRY_FLUSH_SECONDS`, `TELEMETRY_BATCH_SIZE`, `TELEMETRY_MAX_BUFFER`.

## 2. Agent traces

- **Tables:** `agent_runs` and `agent_steps` (migration 0013). Each step records the tool, arguments, result size, duration, status and error.
- **Every step links to an `llm_snapshots` row.**
  - An LLM step links to its own call's snapshot.
  - A tool step links to the snapshot of the LLM call that chose it.
  - Failed LLM calls link too: the gateway now passes the failed call's snapshot id along with its error.
- **How an agent uses it:** `AgentSession` is the only way an agent may call the LLM or a tool (`start`, `complete`, `call_tool(..., decided_by=<completion>)`, `finish`). Every step is written in its own transaction, like snapshots, so a trace survives a failure.
- **No agent yet.** These are foundations, so the next feature (the Q&A agent) can't skip tracing.

## 3. Tool registry

- **Each tool has** a name, a description, a JSON schema for its arguments, a risk level (`read`, `write` or `external`) and an on/off flag.
  - The schema comes from a pydantic model. It is shown to the LLM and validates every call.
- **Built-in tools:** `search_transcripts` and `get_summary` (read), `rename_conversation` (write).
- **Permissions inside every tool:** a tool gets only the acting user. It must check that user's permissions in its own query (`restrict_to_accessible`) and write the audit log.
- **Per-tool kill switch:** `tool_settings.enabled` is checked on every call.
  - `PATCH /admin/tools/{name}` is admin-only, audited, and takes effect at the next call in every process.
  - Approvals already waiting are covered too.
- **Write and external tools never run directly.** They create a `tool_approvals` row, the step is recorded as `awaiting_approval`, and the run pauses.
- **Deciding an approval:** `POST /approvals/{id}/decision` approves, rejects, or approves with edited `arguments`.
  - Only the person the agent acts for, or an admin, can decide.
  - The tool then runs with that person's permissions, and only if still switched on.
  - A new step is added, the decision is audited, and `approval_decided` telemetry is recorded.
  - `GET /approvals` lists your own pending approvals.

## 4. Admin API (admin only, every read audited)

| Endpoint | What |
|---|---|
| `GET /admin/events`, `/admin/events/{id}` | telemetry events, filtered by type, conversation or user |
| `GET /admin/telemetry/stats` | the background writer's counters (pending, written, dropped, failed writes) |
| `GET /admin/snapshots`, `/admin/snapshots/{id}` | LLM snapshots: a light list, then the full prompt and reply |
| `GET /admin/agent-runs`, `/admin/agent-runs/{id}` | agent runs, then one run with its steps in order |
| `GET /admin/approvals` | every tool approval, by status |
| `GET /admin/tools`, `PATCH /admin/tools/{name}` | the registry (risk, schema, enabled) and the kill switch |

## Tests asked for

- **Telemetry never blocks requests:** with the database write hung, 20 requests each answered in under 0.5 s, and all events were stored once the database recovered. Also tested:
  - a full buffer drops events instead of waiting;
  - a failed write is retried;
  - shutdown writes what is buffered.
- **A disabled tool cannot run:** the call is refused and the tool's code never executes, since no search audit entry is written. It works again at the next call once switched back on. Approving a call after its tool was switched off returns a 409 and changes nothing.
- **A write tool pauses for approval:**
  - Nothing changes until approval, and the run is `paused`.
  - Another user can't decide (404).
  - An approval with edited arguments runs those arguments.
  - A second decision is refused (409).
  - A rejected call never runs.
  - External tools pause too.
- **A tool never returns data outside the user's permissions:** search and summary never reach another user's meetings, and don't reveal that they exist. An approved rename of someone else's meeting fails, and the title is unchanged.
- **Trace steps link to their snapshots:** checked against real snapshot rows, through the database and the admin API, including the error snapshot of a failed LLM call.

## Not built yet

- **The Q&A agent itself** (its loop and prompt) doesn't exist yet. Nothing creates agent runs except tests, so there are no real traces or approvals until it's built.
- **The web app sends no telemetry yet** and has no screen for approvals. Both endpoints are ready.
- **The worker can't record events yet.** The telemetry writer runs in the API process, and `/admin/telemetry/stats` counts per process.
- **Other harness principles not touched:** the separate evaluator step, the context assembler, and the prompt-change gate on golden scores.
