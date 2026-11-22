# Status check

**Date:** 2026-11-22 · **Repo state checked:** `main` at `c4460ee`, branch `feat/qa-agent` at `c67c163`

## How this was checked

- **The plan isn't in the repo:** there is no `docs/` folder and no `Smriti_Build_Plan.md` anywhere in git history. The copy used here is `~/Downloads/Smriti_Build_Plan.md` ("Status as of Wednesday 4 November 2026").
- **Task IDs:** the plan gives explicit IDs only for phases 0, 3, 4, 6, 9, 10 and 12, plus 2.3.1, 7.6 and 7.7. Phases 1, 2, 5, 8, 11 and 13–21 list their work without IDs (those IDs are in the *Project Plan* sheet, which isn't available here). Those phases get one row each below, labelled `P<n>`; phases 8 and 11 get one row per listed item.
- **Sources read:** all three reports in `reports/`, the git log of `main` (56 commits, 2026-10-28 → 2026-11-04), every branch, and the 18 migrations.
- **Checking against code:** every claim was checked in the code (modules, migrations, tests, endpoints) and, where it matters, in the dev database.
- **Phase 0 can't be checked from the repo:** its tasks are governance work done outside it. "Not started" there means there is no evidence in the repo; some may have been done offline.

## Tasks

| ID | Task | Status | Evidence | Done |
| --- | --- | --- | --- | --- |
| 0.1 | Problem statement, goals, metrics confirmed | Not started (no repo evidence) | — | |
| 0.5 | Kickoff with Compliance and IT | Not started (no repo evidence) | — | |
| 0.6 | Second approver for maker-checker | Not started (no repo evidence) | — | |
| 0.7 | Consent for recordings used in development | Not started (no repo evidence) | — | |
| 0.8 | Data classification and retention policy | Not started (no repo evidence) | — | |
| 0.9 | DPDP review | Not started (no repo evidence) | — | |
| 0.10 | RBI applicability review | Not started (no repo evidence) | — | |
| 0.11 | GPU request | Not started (no repo evidence) | — | |
| 0.12 | Teams integration approval | Not started (no repo evidence) | — | |
| P1 | Core pipeline: scaffold, auth and audit, upload, transcription, web app, speaker labels | Done | `26d7f9f`…`dfd60ad`; tag `v0.1.0-pipeline` (`dfd60ad`); migrations 0001–0006 | 2026-10-30 |
| P2 | Pipeline reliability: job status and Retry, leases, echo removal, Hindi window fix, LLM on the rack server | Done | `960560d`, `22cd2bf`, `bddb074`, `f18d32a`, `8b8d66c`; migrations 0009–0011 | 2026-11-03 |
| 2.3.1 | Real no-headphones test call | Not started | Not in any report or test (echo removal is tested on synthetic audio only) | |
| 3.1 | SSH keys only, secrets store, secret scanning | Partly done | `scripts/llm_tunnel.py` accepts an SSH key or asks for a password; no secrets store or scanning tool configured | |
| 3.2 | Real meeting data never in git; golden data on the server | Done | `d483a64`; `.gitignore`; `scripts/tests/test_golden_data_ignored.py`; `make eval-sync`. Real snippets in old commits `5e1bf14`, `2937206` and `f18d32a` remain on GitHub, as decided | 2026-11-04 |
| 3.3 | Dependency pinning, SBOM, vulnerability scanning | Partly done | Lock files `uv.lock` and `web/package-lock.json`; no SBOM, no `pip-audit` / `npm audit` step | |
| 3.4 | Threat model (prompt injection, impersonation) | Not started | — | |
| 3.5 | Least privilege, break-glass | Not started | The opposite is built today: admins view and edit every conversation (`9d38205`, `91c307b`, `access/query.py`); no break-glass code | |
| 3.6 | Tamper-evident audit log (hash chain) | Not started | `audit_log` is append-only (DB trigger, migration 0003) but has no hash chain | |
| 3.7 | Recording chain of custody | Partly done | One sha256 per uploaded track (`recordings/models.py:38`, `recordings/router.py:80`); no per-chunk hashes at capture, not re-verified on read | |
| 3.8 / 3.9 / 3.10 | TLS, encryption at rest, SSO with MFA | Not started | Only the provider interface exists (`auth/providers/base.py`, `local.py`); no OIDC provider, no TLS, no encryption | |
| 4.1 | Transcription eval harness | Done | `2937206`, `81eee35`; `eval/src/smriti_eval/asr_eval.py`, `eval/tests/` | 2026-11-03 |
| 4.2 | Golden set: 2 corrected references plus 3–8 more recordings | Partly done | 2 samples in `eval/golden/asr/` (`e2e-launch-sync`, `website-seo-ai-agents`), both still `draft`; no others | |
| 4.3 | WER target per language and meeting type | Not started | — | |
| 4.4 | Tuning experiments | Not started | Only the 10 s window fix (`f18d32a`); no experiment results in `eval/results/asr/` beyond two runs | |
| 4.5 | Speed on the server's 40 cores | Not started | RTF measured on the dev laptop only | |
| 4.6 | Store per-word confidence | Partly done | Word probabilities are kept in the raw ASR JSON in Storage (`worker/src/smriti_worker/asr.py:49,137`); not in `transcript_segments`, not shown in the UI | |
| 4.7 | Default config and eval gate | Not started | `make eval` scores but doesn't gate; no verified samples | |
| P5 | Harness: gateway, snapshots, prompt registry, telemetry, traces, tool registry, approvals, admin API | Done | `b3432f8` (11-01), `9b2d83a`, `a91e618`, `a460a66`; migrations 0008, 0012, 0013, 0016; `reports/2026-11-03-harness-foundations.md` | 2026-11-03 |
| 6.1 | Written agent scope and boundaries | Not started | — | |
| 6.2 | Spoken PII redaction | Not started | No redaction code | |
| 6.3 | Prompt-injection defences, adversarial tests | Not started | Context is put in XML tags and tool calls are schema-validated, but there is no injection detector or adversarial test | |
| 6.4 | Output validators | Not started | (Summaries and Q&A already check citations, but there is no general validator layer) | |
| 6.5 | Agent limits (steps, time, tokens, rate) | Not started | The Q&A agent has a fixed number of steps by design; no general caps in `AgentSession` | |
| 6.6 | Global AI kill switch | Not started | Only per-tool kill switches (`PATCH /admin/tools/{name}`) | |
| P7 | Context engine core (layers, budgets, hierarchy, manifest, switches) | Done | `729d457`, `5e1bf14`; migrations 0014, 0015; `reports/2026-11-03-context-engine.md` | 2026-11-03 |
| 7.6 | Eko glossary and people list | Partly done | Dev DB: 4 glossary terms, 0 people; the report says the wording still needs checking by the team | |
| 7.7 | Pre-build long-meeting summaries in the worker | Not started | `HierarchyBuilder` isn't used anywhere in `worker/`; summaries are built on first use; `context_summaries` is empty | |
| P8 | Search: index stage, bge-m3, keyword cross-script, hybrid RRF, permissions in SQL, API and agent tool | Done | `de56dba`; migration 0017; `backend/tests/integration/test_search.py`; `GET /search`; `search_transcripts` tool; `reports/2026-11-04-golden-data-safety-and-search.md` (it calls this "phase 7"; the plan says phase 8) | 2026-11-04 |
| P8 | Golden set of 30 questions | Partly done | 5 questions in `eval/golden/qa/`, all `draft` | |
| 9.1 | Summary golden set (10 meetings) | Not started | `eval/golden/` has only `asr/` and `qa/` | |
| 9.2 | Separate evaluator step for summaries | Not started | `worker/src/smriti_worker/summarize.py` has no evaluator (the Q&A verifier on the unmerged branch is separate) | |
| 9.3 | summary.extract v3 that beats v2 | Partly done | `llm/prompts/summary.extract/v3.toml` exists (the context-engine version), never evaluated; v2 is still the default | |
| 9.4 | Context engine on for summaries | Partly done | Flag `CONTEXT_ENGINE_FOR_SUMMARIES` exists (`worker/src/smriti_worker/summary_context.py`), off by default | |
| 10.1–10.10 | Action point tracking (rule, model, extraction, names, deadlines, follow-up, overdue, dependencies, golden set, board) | Not started | No action-point model or migration. Summaries extract `action_item` items with citations and nullable owner/due (`37881d4`), but there is no tracking across meetings | |
| P11 | Agent loop on `AgentSession` and the tool registry | Partly done (unmerged) | `feat/qa-agent` `c67c163`: `backend/src/smriti_backend/qa/agent.py`, migration 0018 | |
| P11 | Read-only tools over meetings, transcript windows, decisions, action points | Partly done (unmerged) | Agent uses only `search_transcripts`; `get_summary` exists but the agent doesn't call it; no transcript-window or action-point tools | |
| P11 | Citations and an insufficient-evidence path | Done on branch, not merged | `qa/claims.py`, `qa.answer@1`, `qa.verify@1`, status `unknown`; `backend/tests/integration/test_qa.py` (15 tests) | (2026-11-22, branch) |
| P11 | Relative dates in IST | Not started | Planner uses the server's `date.today()`, not an explicit IST timezone | |
| P11 | Related context added to summaries | Not started | — | |
| P11 | Evaluation on a golden question set | Partly done (unmerged) | `eval/src/smriti_eval/answer_eval.py` (`answers` suite, `eval/tests/test_answer_eval.py`); no verified questions | |
| P11 | Config switch for a fixed retrieve-then-answer flow | Not started | The agent is already a fixed plan → search → answer → verify flow; there is no switch | |
| 12.1–12.7 | Desktop recorder (Tauri, loopback + mic, in-room, indicator, chunks, upload queue, sync test and installer) | Not started | No `desktop/` directory | |
| P13 | Maker-checker and admin governance | Not started | — | |
| P14 | Trust UI (confidence highlights, Why panel, inline editing, deadlines, toggles, approvals screen) | Not started | Only on the unmerged branch: the Ask page's "Why" sources list and context toggles for questions | |
| P15 | Smriti Assistant | Not started | — | |
| P16 | Operator console | Partly done | Backend read API only (`admin/console.py`: events, telemetry stats, snapshots, tools, agent runs, approvals; `9b2d83a`, 11-03); no console UI | |
| P17 | Internal pilot deployment | Not started | — | |
| P18 | Zero UI (Teams, detection, digests) | Not started | — | |
| P19 | Learning loop | Not started | — | |
| P20 | Document indexer | Not started | No `indexer/` directory; only the `context.documents.DocumentSource` hook | |
| P21 | Production readiness and compliance sign-off | Not started | — | |

## The last thing worked on

**The Q&A agent (phase 11), on `feat/qa-agent`, commit `c67c163` (2026-11-22).**

- **Lint:** passed (`make lint`).
- **Tests:** the full Python suite passed (`make test-integration`, 417 tests), as did `make web-test` (35 tests) and `make web-build`. All ran this session, before the commit. The only change after those runs was documentation in `CLAUDE.md`.
- **Migration 0018:** checked up and down against the dev database.
- **Merged:** no. `main` doesn't have it.
- **Pushed:** no. The branch exists only locally.
- **Task report:** not written yet (`reports/2026-11-22-qa-agent.md` doesn't exist).
- **Real-LLM smoke run (finished after this check was first written):** `python -m smriti_eval answers --include-drafts` ran the agent with the real qwen2.5:7b on the 5 draft questions (drafts aren't scored for real):
  - 2 answered, and both cited the expected segments (citation precision 0.25 and 0.33);
  - 3 came back "unknown";
  - no claims were dropped.

  With nothing dropped, the 3 unknowns mean either the context had nothing citable or the model returned no claims. That hasn't been looked into yet. Results: `eval/results/answers/20261122T132319Z-c67c163f.json`.
- **Left running from this session:** the LLM tunnel (`make llm-tunnel`) and the Postgres container (`make up`).

## Built but not in the plan

- **Web Search page** (`web/src/pages/SearchPage.tsx`). The plan's phase 8 lists only the API and the agent tool.
- **On the unmerged branch:**
  - the web **Ask page** (`web/src/pages/AskPage.tsx`) with citations, sources and toggles, plus an "Ask about this meeting" link;
  - the `answers` eval suite and an `answerable: false` flag in the golden question format;
  - deletion of an answer when a meeting it cites is deleted (DB trigger, migration 0018);
  - `answer_copied` telemetry from the web.
- **Workspaces API** (`/workspaces`: notes and pins) and admin glossary / people APIs (`context/admin_router.py`). These are part of the context engine, but the plan doesn't list them as tasks.
- **Dev tooling:**
  - `make dev` (`scripts/devrun.py`);
  - `make llm-tunnel` (`scripts/llm_tunnel.py`);
  - `make eval-sync` (`scripts/eval_sync.py`);
  - `make eval-draft`;
  - the `retranscribe` and `backfill-*` worker commands.
- **Admins view and edit all conversations** (`9d38205`, `91c307b`). This conflicts with plan task 3.5.

## Problems found

- **Failing tests:** none known. Everything passed at `c67c163`; nothing was re-run for this check.
- **Unmerged branch:** `feat/qa-agent` (1 commit, `c67c163`).
- **Uncommitted changes:** none, apart from this report, which is new and not committed.
- **Pending job in the dev database:**
  - one `summarize` job is still `pending`; the worker isn't running;
  - one `transcribe` job is `failed` (an old one; already noted in the 11-04 report).
- **Plan location:** the build plan isn't in the repo.
- **Phase numbering:** the search report calls search "phase 7"; the plan has it as phase 8.

## main vs origin/main

They match. After `git fetch`, both are at `c4460ee` ("Merge docs/report-search", 2026-11-04).
