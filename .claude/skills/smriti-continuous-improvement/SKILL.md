---
name: smriti-continuous-improvement
description: How Smriti (Meeting Summary) keeps learning and improving safely. Use this skill after finishing ANY task, at every Friday review, whenever an eval run, the performance dashboard or a report shows a problem, whenever the user shares new knowledge (documents, specs, decisions, lessons), and whenever the user asks about improvements, new models, better approaches, open-source alternatives, research, "what else is out there", or making Smriti production-grade. Also use it before adding any new dependency, model or external service.
---

# Smriti continuous improvement

Smriti must get better every week, but in a bank-grade way: every improvement is
**proposed with evidence, measured, and approved by a person**. Nothing changes
itself in production.

There are three loops. Run the ones that apply to the situation.

| Loop | When | Output |
| --- | --- | --- |
| 1. Lessons and knowledge | After every task; whenever the user shares new knowledge | `docs/knowledge/lessons.md`, `docs/knowledge/sources/` |
| 2. Product learning (the app improves from use) | Every Friday review; when an eval or dashboard metric drops | `reports/YYYY-MM-DD-improvement.md` with proposals |
| 3. Open-source radar | Monthly; when the user asks; before adding any dependency | `docs/knowledge/open-source-radar.md` |

## Hard boundaries (never break these)

1. **No self-modification in production.** Prompts, models, glossary, thresholds, guardrails
   and tools change only through a proposal that a second person approves (maker-checker).
   You may prepare the change on a branch; you may not activate it.
2. **No improvement without measurement.** A change ships only if the relevant golden-set
   eval does not get worse (CLAUDE.md eval gate). If no golden set exists for that area,
   say so and record the change as an exception in Decisions.
3. **Never relax a safeguard to improve a metric.** Guardrails, PII redaction, permissions,
   the cloud allow-list, audit and the kill switch are not trade-offs.
4. **No new data flows.** Never send meeting data to a new service, cloud or API as part of
   an experiment. Experiments with real data run on-prem only. Public datasets are fine anywhere.
5. **No new dependency without the radar check** (Loop 3) and an entry in Decisions.
6. **Never store credentials** in knowledge files, reports, memory or logs.

## Loop 1: Lessons and knowledge (after every task)

### Lessons learned
At the end of every task, ask: did anything go wrong, surprise you, or cost time?
If yes, append one entry to `docs/knowledge/lessons.md`:

```
## YYYY-MM-DD — <short title>
- What happened:
- Root cause:
- How it was fixed:
- How to prevent it next time:
- Promote to rule? yes/no (if yes, propose the CLAUDE.md wording)
```

Before adding, check for an existing entry on the same problem; update it instead of
duplicating. When the same lesson appears twice, propose promoting it to a CLAUDE.md rule
(the user approves rule changes).

### New knowledge from the user
When the user shares a document, spec, decision, regulation, meeting outcome or lesson:
1. Save a short summary in `docs/knowledge/sources/YYYY-MM-DD-<topic>.md` with: source,
   date, what it says, what it changes for Smriti, open questions.
2. If it changes a plan task, rule or design, list the exact changes and ask before applying.
3. Add a one-line pointer in `docs/knowledge/README.md` so future sessions find it.
4. Never copy meeting content, personal data or credentials into knowledge files.

## Loop 2: Product learning (the app improves from use)

Run at every Friday review, and whenever an eval or a dashboard metric gets worse.

### Gather evidence (numbers only, never meeting text)
From the performance dashboard, `make eval` results, telemetry and agent traces:
- transcription: WER/CER/missed speech per provider and language, fallbacks, real-time factor;
- AI steps: evaluator pass rate, verifier drop reasons, retries, failures, agent limit stops;
- action points: proposals confirmed vs rejected, deadlines changed vs accepted, extraction precision/recall;
- human corrections: which kinds of words or items get corrected most (edit distance hotspots);
- cost per meeting and per audio hour; Sarvam credit usage;
- pipeline: slowest and most failing stages.

### Turn evidence into proposals
Typical proposals (each one is a branch plus a report, never a live change):

| Signal | Proposal |
| --- | --- |
| The same word or name corrected repeatedly | Add it to the glossary or the transliteration dictionary |
| A recurring transcription error pattern | A hotword/initial-prompt change, or a provider/config change, measured on the golden set |
| Items the evaluator rejects for the same reason | A new prompt version, measured against the current one |
| Heavily edited summaries or action points | Add them (corrected) to the golden set as new test cases |
| Proposals often rejected | Tighten the follow-up matching rules; report examples by id |
| A slow or failing stage | Root-cause it and propose a fix with before/after numbers |
| Rising cost | Silence trimming, provider choice, caching, model size |

Each proposal in `reports/YYYY-MM-DD-improvement.md` must state: the evidence (numbers),
the change, how it was measured (before/after on the golden set), risks, and what it needs
(second approver, compliance, IT). Add each accepted proposal as a task in the plan sheet
and run `make tracker`.

### Fine-tuning (later)
Fine-tuning models on Eko's corrected data is allowed only after: compliance confirms
participants were told their audio may be used to improve models (DPDP purpose limitation),
the licence of the base model permits it, there are enough verified hours, and a held-out
test set exists. Until then, only propose it.

## Loop 3: Open-source radar

Eko prefers open source and self-hosting with no compromise on quality. The radar keeps a
living list of open-source projects relevant to Smriti that are **citizen-scale** (proven at
population or national scale) and **bank-grade** (secure, maintained, self-hostable).

### When to run it
Monthly; whenever the user asks; before adding any dependency, model or service; and when
an area keeps failing its evals.

### Areas to cover
Speech recognition for Indian languages and code-mixed speech; speaker diarization and
speaker identification; open LLMs and LLM serving; embeddings and search; PII detection and
redaction; guardrails and prompt-injection defence; observability and LLM tracing; security
tooling (scanning, SBOM, secrets, static analysis); identity and SSO; tamper-evident audit;
self-hosted meeting and calendar platforms; India's digital public infrastructure and
language programmes; evaluation datasets for Indian languages.

### How to research
Search the web for current information; never rely on memory for versions, licences or
maintenance status. For each candidate, check its own repository or model card.

### Criteria (record each one, with sources)
- **Fit:** what Smriti problem it solves; what it would replace or add.
- **Licence:** exact licence; commercial self-hosting allowed?; attribution, share-alike or
  service-hosting conditions (flag anything that needs Legal).
- **Self-hostable:** runs fully on Eko's servers, offline/air-gapped? GPU or CPU needs?
- **Citizen-scale evidence:** used by government, banks or at national scale (with a source link).
- **Maintenance:** recent releases, active maintainers, issue response.
- **Security:** CVE history and handling, signed releases, SBOM, dependency footprint.
- **Data handling:** does it phone home, collect telemetry, or need a cloud account?
- **Quality evidence:** published benchmarks (note who published them) and, if tested, our
  own golden-set results.

### Recording it
Keep `docs/knowledge/open-source-radar.md` as a table plus one section per project:

```
| Project | Area | Licence | Self-hostable | Scale evidence | Status | Last checked |
```

Status is one of:
- **Adopt** — in use, proven on our evals;
- **Trial** — being evaluated on our golden set (link the task);
- **Assess** — worth a closer look; no trial yet;
- **Hold** — not suitable now (say why: licence, maintenance, security, quality, hardware).

Moving anything to Trial means creating a plan task with clear eval criteria. Moving to
Adopt needs eval results, a security check, the licence check, a Decisions entry and the
second approver. Re-check Adopt and Trial entries every quarter (licence changes,
abandonment, security advisories).

## Making Smriti production-grade over time
At each Friday review, also list the gaps between today's Smriti and production grade in
these areas, and propose the next one or two to close: reliability (backups, recovery,
monitoring, alerts), security (secrets store, SSO, encryption, scanning, penetration test),
compliance (DPDP and RBI evidence, retention, consent), quality (golden-set coverage per
area), scale (GPU, queueing, cost), and zero UI (delivery where people work). Keep the
list in `docs/knowledge/production-readiness.md`.

## At the end of every task (checklist)
- [ ] Lesson recorded or updated (Loop 1), if anything went wrong or surprised you
- [ ] Any new knowledge from the user saved with its source
- [ ] Plan sheet and task tracker updated (`make tracker`, `make tracker-check`)
- [ ] No credential, meeting text or personal data written to any knowledge file
- [ ] Any improvement idea written as a proposal, not applied