# Golden data safety, and search (phase 7)

**Date:** 2026-11-04
**Branches (each merged and pushed):** `fix/golden-data-safety` (`eae84fa`), `feat/search` (`e9f43e4`)
**Checks at the last merge:** lint ✅ · 391 Python tests ✅ · 32 web tests ✅ · web build ✅. Migration 0017 goes up and down cleanly, and `alembic check` finds no drift.

## 1. Golden data safety

### `.gitignore`

- Everything under `eval/golden/` is ignored except `README.md` files and `*.schema.json` format files.
- The runner code (`eval/src`) stays tracked.
- A regression test (`scripts/tests/test_golden_data_ignored.py`) fails if the rule is ever loosened: sample audio, transcripts, turns, `meta.json` and question files must be ignored, and the README and schemas tracked.

### History scan (nothing rewritten)

Scanned 50 commits on every ref: `main`, `origin/main`, tag `v0.1.0-pipeline`, and the working branch.

- **Audio:** none ever committed (`.wav`, `.webm`, `.mp3`, `.m4a`, `.ogg`, `.flac`, `.opus`, `.aac`).
- **Golden data and local data:** no file under `eval/golden/` or `data/` ever committed.
- **Large files:** the only blobs over 200 KB are versions of `uv.lock`.
- **Transcript text:** every segment of the two real recordings (all versions), plus every 4-word sequence from them, was searched for in every commit. These real-meeting snippets **were committed and are on GitHub**:

| First commit | File | What |
|---|---|---|
| `5e1bf14` (context assembler) | `backend/tests/test_context_units.py` | **Verbatim real lines:** one English line from "E2E launch sync", and two Devanagari lines from "Website SEO and AI agents", used as token-count samples |
| `2937206` (transcription golden set) | `eval/tests/test_asr_eval.py`, `eval/tests/test_drafts.py` | short phrases paraphrased from the SEO meeting, and its title as sample metadata |
| `f18d32a` (Hindi cut-off fix) | `worker/tests/test_asr.py` | a sentence based on the SEO meeting, and a comment naming it |

- **Coincidental matches, not real text:** "Priya will send the deck by Friday" in three test files. These are synthetic sentences written for summarization tests before the recordings existed; the recording says "budget", not "deck".
- **What I changed:** the real snippets are replaced with synthetic sentences in the current files, keeping every test's word counts and expectations. They remain in the old commits (`5e1bf14`, `2937206`, `f18d32a`) on GitHub. Removing them from history would mean rewriting it and force-pushing; that's your call.
- **Going forward:** CLAUDE.md now says never to copy real meeting text into tests, docs or reports.

### `make eval-sync`

- **Where:** `scripts/eval_sync.py` copies `eval/golden/` to and from `~/conversational_intelligence/eval-data` on the server. It uses the same SSH login as `make llm-tunnel`; a password reaches ssh only through askpass.
- **Commands:**
  - `make eval-sync` pushes, then pulls;
  - `make eval-sync-push` and `make eval-sync-pull` go one way.
- **Safety:** only newer files are copied (`rsync --update`) and nothing is ever deleted. The server folder is mode 700, and synced files are user-only on both sides.
- **Verified:** the two samples and the five draft questions are on the server, and all three audio files match their SHA-256.
- **Documented** in `README.md`, `eval/README.md`, `eval/golden/README.md` and CLAUDE.md, with `eval/golden/asr/meta.schema.json` for the sample format.

## 2. Search

### Index stage

- **Trigger:** runs after `diarize`, queued in the same transaction. A re-transcription is re-indexed automatically through diarize.
- **Chunks:** the current transcript version is cut into speaker turns, meaning one speaker on one track, at most `SEARCH_CHUNK_MAX_SECONDS` (60) and not cut below `SEARCH_CHUNK_MIN_SECONDS` (30). Each chunk keeps its segment ids, speaker display names and anonymous labels, track, conversation and meeting date.
- **Speaker names:** a new `speaker_names` table, set by an editor with `PUT /conversations/{id}/speakers/{label}`. It's audited and triggers a re-index. A person naming the speaker is the evidence rule 3 asks for.
- **Corrections:** there's no transcript-correction feature yet. `search.reindex.request_reindex` is the hook it will call. It queues an index job unless one is already waiting.
- **Atomic replace:** the stage swaps out all of a meeting's chunks in one transaction. If a newer transcript version appeared meanwhile, it writes nothing, because that version's own job will.
- **Pipeline status:** "Search index" is now the fourth stage. `python -m smriti_worker backfill-index` indexes older meetings.
- **Workspace link:** meetings belong to workspaces only through pins, which change on their own. So the workspace filter joins the live pins at query time, rather than copying a workspace id onto each chunk, which would go stale.

### Embeddings on the server

- **Model:** `bge-m3` (1.2 GB) is pulled in the server's Ollama. The laptop's Ollama is stopped, and the tunnel now runs on the real port 11434.
- **Through the gateway:** an embeddings client in `llm/client.py`, plus `llm.embeddings.EmbeddingGateway`. Every batch is a snapshot: the input texts, model, endpoint, dimensions, token count and latency.
- **Config:** `EMBEDDING_BASE_URL` (empty means `LLM_BASE_URL`), `EMBEDDING_MODEL`, `EMBEDDING_DIMENSIONS=1024`, timeout and batch size.
- **Measured:** 1024 dimensions. The two real meetings indexed in 1.9 s and 0.4 s. "डीएमटी का टारगेट" vs "DMT target" scores 0.85 cosine similarity, against 0.33 for an unrelated sentence.
- **Storage:** pgvector column `vector(1024)` with an HNSW cosine index (migration 0017).

### Keyword search

- **Full-text:** Postgres `simple` configuration (Devanagari words tokenize whole), over `search_text` = the normalized words plus their `textnorm` romanized keys. GIN index.
- **Typos:** `pg_trgm` word similarity (enabled in migration 0017), with a GIN trigram index. Compared on the query as written: "shiftng" vs "shifting" scores 0.625, above the 0.6 threshold.
- **Cross-script:** the query is expanded with every spelling of a glossary term or person it mentions, as phrases where multi-word. So "डीएमटी" finds "DMT" and back, "meeting" finds "मीटिंग", and "Priya" finds "प्रिया".
- **Highlights:** `ts_headline` marks matched words with `[[…]]`.

### Hybrid

- **Fusion:** keyword and vector rankings (50 candidates each) are fused with reciprocal rank fusion (k = 60).
- **Minimum vector similarity:** vector search always returns its nearest neighbours, related or not, so `SEARCH_VECTOR_MIN_SIMILARITY` (0.5) drops the unrelated ones. Measured on bge-m3: related about 0.68, unrelated 0.35–0.45.
- **If embeddings are unreachable,** hybrid falls back to keyword and says so in the response. `mode=vector` returns 503.
- **Filters:** date range, speaker (display name or label), person (people directory: mentioned or speaking), workspace (pinned there, and you're a member), conversation.
- **Permissions and filters are SQL conditions in both paths,** before ranking. Nothing is filtered afterwards.

### API

- **`GET /search`:** `q`, `mode`, `from`, `to`, `speaker`, `person_id`, `workspace_id`, `conversation_id`, `limit`. Returns chunks with meeting title and date, track, start and end times, speakers, segment ids, text, highlight, score and both ranks. Audited.
- **Web search page:** groups results by meeting, shows speakers and server highlights, links to the first segment, and shows a notice when only keyword matches are available.
- **Agent tool:** `search_transcripts` uses the same search, with optional filters, and returns segment ids to cite.
- **The old segment keyword search is removed;** the access-control tests now run against the new one.

### Search golden set

- **Format:** `eval/golden/qa/<id>.json`, described by `question.schema.json`. Each question names the user it runs as and its expected segments, with meeting, time and text kept so the lines can be found again after a re-transcription.
- **Runner:** `python -m smriti_eval qa` reports recall@5, recall@10 and MRR, through the real search and permissions. Results go to `eval/results/qa/<time>-<commit>.json`.
- **`make eval`** now runs every suite. A suite with no verified samples is skipped, not failed.
- **Five drafts** from the two real recordings, for you to check (git-ignored, and synced to the server):
  - `eval/golden/qa/e2e-launch-delay.json`
  - `eval/golden/qa/e2e-budget-owner.json`
  - `eval/golden/qa/seo-google-javascript.json`
  - `eval/golden/qa/seo-single-page-app.json`
  - `eval/golden/qa/seo-chatgpt-suggestion.json`
- **First run, drafts included, real bge-m3:** recall@5 1.00, recall@10 1.00, MRR 0.90. One question's answer came second. The set is far too easy: the SEO meeting is only 5 chunks.

### Tests asked for

- **Never another user's chunks, either path:** keyword, vector and hybrid, run with a vector similarity threshold of 0, so every nearest neighbour comes back:
  - three queries that match the other user's meeting;
  - also through a workspace where that meeting is pinned;
  - the owner and an admin do see it.
- **Re-indexing replaces old chunks:**
  - renaming a speaker twice queues one index job, and the rebuilt chunks have new ids, the same count, and the new name, which is then searchable as a speaker;
  - a new transcript version replaces all chunks with that version's.
- **Cross-script matching:** DMT ↔ डीएमटी both ways, "meeting" → मीटिंग, "Priya" → प्रिया, plus a typo test.
- **Filters:** date from and to, conversation, workspace (and an unknown workspace returns nothing), speaker, person.
- **Also tested:**
  - the API's results, highlights and audit;
  - embedding snapshots;
  - fallback when embeddings are down;
  - the chunker, fusion and query quoting;
  - the golden-set runner, including permissions through `as_user`;
  - the web search page.
- **A guard** in `conftest.py` makes any test that calls the real embedding endpoint fail.

## Caught along the way

- **The vector path returned unrelated chunks:** nearest neighbours always exist. Fixed with a measured minimum similarity.
- **Fuzzy matching on the expanded query diluted the trigram score** (0.625 → 0.5). It now uses the query as written.
- **The search service imported `llm.client` directly;** the gateway-boundary test caught it.
- **The agent tests were silently calling the real server for embeddings** once the tunnel was up. Fixed by the conftest guard and a fake embedder.
- **The QA runner's config key was overwritten by a setting with the same name** (the same bug as in the transcription runner).

## Not done

- **Whether to scrub history:** the real-meeting snippets in commits `5e1bf14`, `2937206` and `f18d32a` are still on GitHub, as asked.
- **The search golden set needs checking and growing:** five drafts on two short meetings can't tell good ranking from bad. The vector threshold (0.5) and the chunk lengths should be tuned with it.
- **There's no transcript-correction feature** to call the reindex hook yet.
- **The workspace filter needs membership,** even for admins, so admins can't filter by a workspace they aren't in.
- **Embedding dimensions are fixed at 1024** by the migration; a model with another size needs a new one.
- **A summarize job for the re-transcribed SEO meeting** is still waiting. The worker wasn't started, and nothing here needed it.
