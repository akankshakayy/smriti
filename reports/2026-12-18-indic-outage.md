# 10.61 – Indic worker outage: cause, timeline, fix (2026-12-18)

## What happened

The app said the Indic worker was down, and meetings were transcribed with Whisper.

**Cause:** the R730's own nginx was not running. It is the shared reverse proxy for
`indev.eko.in`, outside Smriti. Every service on the host that calls the app was
refused: the Indic worker and the on-prem LLM relay. Anyone reaching the app through
`indev.eko.in` was refused too.

The Indic worker process itself never stopped; it has been running since 15-Dec 15:00.

**Not the cause:**

- r0051 and the voice host install (both after the recovery, see the timeline);
- tokens, secrets or `.env` (every claim since recovery is accepted);
- CPU, memory or disk: 67 GB of memory free, disk 65 % used.

**Why nginx stopped is not known:** our login cannot read the system journal (no `adm`
group), and nginx is managed outside Smriti. Its start time is 18-Dec 10:18:08 with
`NRestarts=0`, so it was started by hand or by another tool. The host's owner should
check this.

## Timeline (IST, from the worker's journal)

| When | What |
|---|---|
| 17-Dec 20:34:30 | First refused connection. The live transcription job `dc16d6a9` fails (`ConnectError` while reading live chunks). |
| 17-Dec 20:34 to 18-Dec 10:18 | 13 h 44 min. 4,938 claim attempts by the Indic worker, every one `Connection refused`. The LLM relay was refused too. |
| 18-Dec 10:18:08 | nginx starts. |
| 18-Dec 10:18:30 | First accepted claim. |
| 18-Dec 10:18:30 to 14:47 | 1,558 claims, all accepted (`204`). |
| 18-Dec 12:45 | r0051 deployed (10.60). |
| 18-Dec 13:02 | Voice host installed. |

The meetings transcribed by another model are listed by the release's `ASR FALLBACKS`
start-up log (filled in below after the deploy). There is no database access from the
laptop, and the runtime log of r0050 is gone.

## Fix

### 1. No silent fallback (`ASR_FALLBACK_MODE=wait`, the new default)

- A meeting whose Indic worker is down still gets its `transcribe_indic` job and waits.
- Neither a stale job nor a failure reported by the worker is handed to Whisper on its
  own. `auto` keeps the old behaviour.
- The meeting page says *Transcription: waiting for Indic-Transcribe*, with the
  worker's down-since time. It offers:
  - **Wait for Indic-Transcribe** (the default), or
  - **Use another model now**: only models that can run now are selectable; the
    others show why not, e.g. "This meeting is not approved for cloud transcription".
  - Choosing asks for confirmation. It then cancels the waiting job and queues one
    transcription with that model, audited.
- Every meeting page names the model of the current transcript in its header:
  "Transcript: Indic-Transcribe (on premises)", marked "(fallback)" when it was one.
  The fallback banner is no longer hidden behind *Details*.

### 2. Alerts

- The app's worker checks every minute.
- The first check that finds the organization's worker silent for 2 minutes opens an
  outage and sends each admin an `indic_worker_down` notification.
- When the worker is back, admins get `indic_worker_back`, with the minutes down and
  the number of meetings transcribed by another model meanwhile.
- Both alerts are sent once per outage, cannot be muted, are audited and are logged.
- While the worker is down, every page of the app shows a banner: "Indic-Transcribe is
  down since …".

### 3. Indic worker before the voice host on the R730

Applied live (no restart) and in the install scripts:

| | Indic worker | Voice host |
|---|---|---|
| CPU weight | 1000 | 20 |
| I/O weight | 1000 | 20 |
| CPU cap | 8 cores (unchanged) | 8 cores (was unlimited) |
| Memory | 8 GB reserved, 16 GB cap | 24 GB cap (was 40 GB), no swap |
| Nice | 0 (at the next restart) | 19 |

The voice host also uses 8 threads instead of 16. The host has 40 cores. The voice
run's peak so far is 820 MB.

### 4. Re-running the affected meetings

**Not done automatically.** A new transcript version today does two things:

- it hides the previous version's line corrections and speaker edits from view;
- it adds a second set of action points beside the tracked ones.

So the affected meetings are listed, with edit counts, and re-run through *Run again*
(10.62–10.63). That keeps edits and turns new or changed action points into proposals.

## Tests

- `test_indic_worker.py`:
  - waiting is the default: delegation while down, no hand-over, the status says so;
  - available models with reasons, and choosing one;
  - a worker failure is not handed over;
  - an outage alerts once and reports when the worker is back;
  - the start-up list holds ids and counts only;
  - the older hand-over tests run with `auto`.
- `IndicWaiting.test.tsx`:
  - waits by default;
  - unavailable models are disabled with their reason;
  - choosing asks first;
  - viewers are not offered the choice.
- `test_plan_insert.py`: plan rows inserted with every reference moved.

## Plan and tracker

New rows:

- 10.61 (this task)
- 10.62–10.63: Run again, with model choice and versions
- 10.64–10.66: the best possible speaker identification
  - 10.64 is blocked on labelled speech of 2/12/26.

## Checklist (manual section 5)

Filled in at the end.
