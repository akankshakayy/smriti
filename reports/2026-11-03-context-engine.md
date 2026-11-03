# Context engine

**Date:** 2026-11-03
**Branches (each merged and pushed):**
- `feat/context-layers` (`51d852c`)
- `feat/context-assembler` (`437472e`)
- `feat/worker-telemetry` (`3e753a2`)

**Checks at the last merge:** lint ✅ · 359 Python tests ✅ · 29 web tests ✅ · web build ✅. Migrations 0014–0016 go up and down cleanly, and `alembic check` finds no drift.

## Summary

The context engine from CLAUDE.md is built: three layers and one assembler. It is wired into the gateway, which stores the manifest with every snapshot, and into the prompt registry: three new hierarchy prompts, plus `summary.extract@3`, which is unused by default. Summarization is unchanged unless `CONTEXT_ENGINE_FOR_SUMMARIES` is switched on. The worker now records pipeline telemetry.

## 1. Global layer

- **`glossary_terms`:** term, aliases in any script, expansion, notes.
- **`people`:** name, aliases, role, team. A person is never matched to an anonymous speaker label (rule 3).
- **Admin endpoints:** `/admin/glossary` and `/admin/people` (list, create, edit, delete). Every change is audited, and a duplicate term returns 409.
- **Seeded** (migration 0014) with Devanagari and Roman aliases:
  - **AEPS:** Aadhaar Enabled Payment System
  - **CSP:** Customer Service Point
  - **DMT:** Domestic Money Transfer
  - **RM:** Relationship Manager
  - Each carries the note "check the wording with the team".

## 2. Workspace layer

- **Tables:** `workspaces`, `workspace_members` (member or lead), `pinned_notes`, `pinned_items` (a meeting, or a document id).
- **Admins** create workspaces and manage members (`/admin/workspaces`). **Members** use `/workspaces`: see the team's notes and pins, write notes, pin items. Non-members get 404. Everything is audited.
- **Pinning grants nothing:** you can only pin a meeting you can open, and a pinned meeting is shown only to members who can open it themselves.
- **Documents hook:** `context.documents.DocumentSource` (`chunks`, `resolve`) is where the document indexer plugs in. `NoDocuments` returns nothing until then, and every layer already calls it.

## 3. Session layer

`SessionInput` holds:
- the **question**;
- the **meeting**: its current transcript version, loaded through the access check;
- **retrieved items**, passed as references only (type, id, score). The assembler loads their text itself through the access checks, so a caller cannot slip in text the user may not see.
- **Verbatim lines** for summarization. These are never condensed or cut; if they don't fit, it's an error.

## 4. Assembler

One entry point: `Assembler.assemble(db, user, SessionInput, Switches)`.

### Token budgets

- **Per layer**, from config: `CONTEXT_GLOBAL_TOKENS=600`, `CONTEXT_WORKSPACE_TOKENS=1000`, `CONTEXT_SESSION_TOKENS=10000`. Each is checked by counting the layer's actual rendered text, not by adding up estimates.
- **Exact counts with the model's tokenizer:** Qwen2.5's `tokenizer.json`, pinned to a Hugging Face commit and checksummed (`make llm-tokenizer`, `LLM_TOKENIZER_PATH`). A chat request adds 5 tokens per message plus 3, which matches Ollama's own counts exactly.
- **Without the tokenizer, a conservative estimate:** 1.5 tokens per non-ASCII character and 0.4 per ASCII character.
- **Gap against the real counts stored in `llm_snapshots`** (`python -m smriti_backend.cli token-gap`):

| Counter | Snapshots | Mean error | Range | Undercounts |
|---|---|---|---|---|
| Qwen2.5 tokenizer | 2 | +0.0% | +0.0% … +0.0% | 0 |
| estimate | 2 | +43.2% | +31.9% … +54.5% | 0 |

- **My first estimate was unsafe:** it undercounted the real Hindi prompt by 3.8%, so a budget based on it could have been exceeded. Measured on our transcripts, Devanagari costs up to 1.37 Qwen tokens per character. The estimate now sits above that with a margin. It wastes about a third of each budget, but never exceeds one.

### Relevance

- **Only glossary terms and people the session mentions** go in: the question, all the meeting's lines, and the retrieved items. Never the whole table.
- **Matching works across scripts:** a name or alias matches if its words appear in order, compared both in the original script and after romanizing (Devanagari ↔ Roman spellings share a key). The normalization moved from `eval/` into the backend (`smriti_backend.textnorm`), so one implementation serves both.
- **Short names (under 3 characters)** match within their own script only. "RM" must not match राम.

### Rank, deduplicate, trim

- **Ranking:**
  - glossary and people: by number of mentions, then first mention;
  - notes: by word overlap with the session, then most recent;
  - retrieved items: by the caller's score.
- **Duplicates are removed** by id and by normalized text. A retrieved transcript line that's already in the prompt isn't repeated.
- **Retrieved items** may use at most 25% of the session budget.

### Hierarchical summaries

- **When they're built:** a meeting longer than the session budget is condensed into chunks of `CONTEXT_CHUNK_TOKENS`, then sections of `CONTEXT_SECTION_CHUNKS` chunks, then the whole meeting.
- **How:** through the gateway with registry prompts `context.chunk_summary@1`, `context.section_summary@1` and `context.meeting_summary@1`.
- **Citations:**
  - Chunk points cite their own lines.
  - Section and meeting points cite the points below them and inherit their segments.
  - A point with no valid citation is dropped.
- **Cached** in `context_summaries` (migration 0015), per transcript version, prompt version and chunk size.
- **Level choice:** the assembler uses the most detailed level that fits: lines, then chunk, section, meeting, and finally the meeting level's first points if even that is too long.

### Output and manifest

- **Blocks:** XML-tagged sections (`<glossary>`, `<people>`, `<workspace_notes>`, `<pinned_meetings>`, `<documents>`, `<question>`, `<meeting_transcript>`, `<retrieved>`). All text is XML-escaped, so transcript text can't open or close tags.
- **Manifest:** one entry per block, with ref, layer, source, source id, token count, and the segments it rests on.
- **Stored with the snapshot:** `context.context_items()` goes to the gateway. The new fields are stored only when set, so other callers' snapshots are byte-for-byte unchanged.

### Context switches and permissions

- **Switches** turn off whole layers, sources (e.g. no glossary), workspaces (only mine), or single items by id. What is switched off never appears.
- **Permissions in every layer:**
  - meetings, segments and summary items through `restrict_to_accessible`;
  - notes and pins through workspace membership;
  - pinned meetings additionally need meeting access;
  - documents through the `DocumentSource` hook.

## 5. Summarization unchanged

- **The setting:** `CONTEXT_ENGINE_FOR_SUMMARIES` defaults to off.
- **With it off:**
  - the prompt sent is byte-identical to `summary.extract@2` (tested);
  - the published v2 template is pinned by its SHA-256 (tested);
  - the stage builds no context (tested).
- **With it on** (tested end to end):
  - each part is `summary.extract@3`, holding the part's lines verbatim with the same S-refs, plus the relevant glossary, people and workspace notes for the meeting's owner;
  - parts are cut by tokens to fit the session budget;
  - the summary records `summary.extract@3;summary.merge@2`.
- Turning it on waits for the summary golden set.

## 6. Worker telemetry

- **`telemetry.direct.DirectTelemetry`:** each event is written at once in its own transaction, apart from the job's. A failed write is logged and dropped.
- **The runner records `pipeline_stage_finished`** for every job (new event type, migration 0016): stage, outcome (`succeeded`, `retry`, `failed`, `lost`), attempt, duration and error type, linked to the job and its conversation.
- **Telemetry never fails a job,** tested with a broken sink and with an unreachable telemetry database.

## Tests asked for

- **Budgets never exceeded:** 5 budget sizes × 2 token counters, plus every level of the hierarchy. Each layer's rendered text is re-counted and compared.
- **Excluded sources never appear:** no glossary; session layer only; one note excluded; another workspace selected; the meeting itself excluded.
- **Permissions hold in every layer:**
  - another user's meeting asked for as the session gives no transcript;
  - their segment, another team's note, and a document passed as retrieved references are dropped;
  - another user's meeting pinned in your workspace doesn't appear;
  - verbatim lines of someone else's meeting are refused;
  - the other user sees their own content and none of yours.
- **Only relevant terms and people:**
  - AEPS and DMT are found, DMT through its Devanagari alias;
  - Priya is found through प्रिया;
  - CSP, KYC and the unmentioned person are left out.
- **The manifest matches the prompt exactly:**
  - the text equals the rendered blocks;
  - each block appears exactly once;
  - each token count equals that block's own count;
  - every ref in the prompt has a manifest entry and vice versa;
  - the gateway stored the same entries in the snapshot.
- **Hierarchical summaries cite valid segments:**
  - every point's segments are within what its node covers, and within the meeting;
  - points citing made-up refs, or nothing, are dropped;
  - the meeting level covers the whole meeting;
  - the cache is used (no new LLM calls);
  - smaller budgets give coarser levels and never more tokens.

## Caught along the way

- **The first token estimate undercounted Hindi** (see Token budgets).
- **A duplicate glossary term returned 500, not 409:** the conflict surfaced at `flush()`, before the 409 handling.
- **The gateway's new manifest fields first changed every summary snapshot,** adding three `None` keys to each entry. An existing gateway test caught it.
- **A hollow assertion in my own budget test:** operator precedence made it always true. Fixed, so it now checks real counts.
- **I nearly committed the `eval/golden/` drafts:** `git add` on all of `eval/` would have published real meeting text to GitHub. The safety check blocked the command, and the drafts are still untracked. Adding `eval/golden/asr/*/reference_*` to `.gitignore` would prevent this, if you want the drafts kept out of git.

## Not done yet

- **Nothing in production uses the assembler yet,** except summarization when the flag is on. The Q&A agent and real retrieval (search, embeddings) don't exist yet.
- **Hierarchical summaries are built on first use, during the request.** On the CPU-only server that means many LLM calls before the first answer about a long meeting. Building them in the worker after summarization would avoid the wait.
- **When trimming a very long transcript line by line,** the assembler re-counts the growing text each time, which grows quadratically. Fine at today's sizes; binary search would fix it.
- **No web screens** for workspaces, notes, pins, the glossary or people. The APIs are ready.
- **The seeded glossary wording needs checking by the team.**
- **Jobs must name an existing meeting:** since migration 0010 (`jobs.conversation_id` foreign key), `python -m smriti_worker enqueue` with a meeting id that doesn't exist now fails.
