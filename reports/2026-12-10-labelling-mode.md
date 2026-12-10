# Labelling and correction mode (plans 10.54–10.57), and pyannote in the comparison (10.50)

Date: 2026-12-10 · Branch: `feat/labelling-mode` · Plan rows 10.54–10.57 (new, P0)

## Why

Meeting 2/12/26 needs a trustworthy answer key before speaker separation and voice
matching can be measured and fixed. The speaker editor works per speaker; labelling needs
to work per line, with any number of people, and must never force a name ("unknown is
better than wrong").

## What is live

### Labelling page (10.54)
`/conversations/<id>/label`. To open it, go to the meeting → **Speakers** tab → **Label speakers line by line**.

- **Who can use it:** the owner, and anyone the owner shared the meeting with as
  **editor**. Admins get no meeting content by role (CLAUDE.md access rule; break-glass
  is read-only), so an admin labels a meeting only once the owner shares it with them as editor.
- **Any number of speakers.** Each line's speaker is one of:
  - a **person**: any active user of the organization, marked "Voice enrolled" or "No voiceprint";
  - a **guest**: "Guest 1, 2, 3…", for this meeting only, never linked to a user or a voice;
  - **Overlap**: two or more people talking at once;
  - **Unsure**: left out of scoring;
  - **Not labelled**.
- **Person picker:** search box; people in the meeting first, then guests with **Add guest N**, then Overlap / Unsure / Not labelled, then everyone else (40 shown; type to find more). On phones it slides up from the bottom.
- **Draft:** built from the current lines and carries only names people already decided: confirmed names, "Me" as the owner, and Not enrolled speakers as guests. It never carries a suggestion. Each line shows "Smriti heard this as Speaker N" as a hint only.
- **Editing:**
  - change a line's speaker;
  - change start and end by dragging the handles on the waveform or typing a time (1:23.4);
  - edit the text;
  - add a line after another or at the end; delete a line (asks first, can be undone);
  - split before a word you tap; merge with the next line on the same track;
  - play a line, or play one minute from a line; the line being heard is highlighted;
  - undo and redo (buttons, Ctrl+Z, Ctrl+Shift+Z).
- **Speed:** the meeting is shown in 5-minute stretches. The speakers already used in the stretch become one-tap buttons. On a laptop: J/K move, Space plays, 1–9 set that speaker and move to the next line, Enter opens the picker. "Only not labelled" hides finished lines.
- **Autosave** 1.5 s after each change. The badge reads "Saved vN", "Saving…" or "Not saved". If someone else saved meanwhile, nothing is overwritten: you choose **Load theirs** or **Keep mine as newest** (theirs stays in the history).

### Answer key versions, stretches and file import (10.55)
- **Versions:** every save is a new, append-only version (`answer_key_versions`: number, who, when, lines, fully labelled stretches). A database trigger rejects changes to a saved version. **Versions** lists them all.
- **Fully labelled:** "This stretch is fully labelled" marks the 5-minute stretch. If lines still have no speaker, it asks first. Only fully labelled stretches are scored and learned from.
- **Import a file:** CSV or TSV rows of `start, end, person[, mic|system]`. Times can be 83.5, 1:23.5 or 0:01:23.5. Names are matched like this:
  - a user's name or e-mail is that person;
  - "Guest 2" is guest 2;
  - any other name becomes a guest, never reusing a number the file itself uses;
  - "overlap" and "unsure" as they are.

  The file's whole span is marked fully labelled and saved as a new version.
- **Audit:** every read and save is audited with counts only, never text. Every audio clip played is audited. The keys are deleted with the meeting (cascade).

### Learning from labelled speech (10.56)
**Learn voices** queues `learn_from_key`:
- **What it learns from:** clean, single-speaker speech of enrolled people. Time shared with another key line on the same track, and Overlap or Unsure lines, are left out. Loudness and clipping checks apply.
- **Held-out check:** the labelled time is cut into 5-minute blocks; even blocks teach, odd blocks are held out. Wrong names on the held-out speech are measured before and after, at the lower attendee threshold, where a wrong name shows first.
- **Keep rule:** the update is applied only if wrong names do not rise. If they rise, it is tried person by person, and anyone whose update still raises them is not updated.
- **Versioning:** applied updates are voiceprint versions, so the person can roll back on My voice. A key teaches only once.
- **Never learns:** guests and people with no voiceprint never get one.

### Scoring on the labelled stretch (10.57)
**Score now** queues `key_eval`. Results show under **Scores** in words, stored as numbers only (`answer_key_scores`, `KEY EVAL …` log). Overlap, Unsure and not-labelled time is left out of both sides and reported in seconds.
- **Speaker separation:** missed and false speech, confusion, speaker-count error, speakers holding two or more people, people split across speakers.
- **Voice matching:** run as production does it, against every enrolled person. Reports correct names, **WRONG names**, wrong names given to guests, "could be A or B", and unknown.

### pyannote added to the speaker-separation comparison (10.50)
- **Token:** the comparison runs on the **R730** (40 cores, 125 GB of RAM; the laptop has 7.5 GB and no GPU). `HF_TOKEN` is in the R730's `~/conversational_intelligence/indic-worker/.env` and is the same token as the laptop's `.env` (fingerprints compared; the value was never printed).
- **Access:** all four model pages give access; nothing more needs accepting.

| Model | Licence | Outside Eko |
|---|---|---|
| pyannote.audio 4.2.0 (code) | MIT | allowed |
| speaker-diarization-3.1 (pinned `84fd259124`) | MIT | allowed |
| segmentation-3.0 | MIT | allowed |
| speaker-diarization-community-1 (pinned `3533c8cf8e`) | CC-BY-4.0 | allowed, with credit |
| wespeaker-voxceleb-resnet34-LM | CC-BY-4.0 | allowed, with credit (already used) |

Each Hugging Face page is gated: you accept once, and nothing restricts commercial use.

- **Setup:** a separate environment on the R730, `~/conversational_intelligence/diar-candidates` (not the app's). The runner is `scripts/diar_candidates/pyannote_run.py`, which prints numbers only. Models take 63 MB.
- **Fully offline: passed.** Started with `HF_HUB_OFFLINE=1` and no token (the script refuses otherwise), with every network connection blocked inside the process. Both pipelines load from disk in 2–4 s and give the same result as online on a 20 s golden phone call: 2 speakers, 13 turns, about 2.6 GB peak memory.
- **Not measured yet:** CPU per audio hour on a 20 s clip is mostly warm-up, and the shared host varied about 4× between runs. The real figure and accuracy come from the full 2/12/26 audio, scored against your labelled stretches.

## Not done yet / next
- **Your labelling:** you label 2/12/26 and mark stretches fully labelled. Then I run Score now, compare sherpa-onnx variants and pyannote 3.1 / community-1 on the labelled stretches, and apply only changes that do not raise wrong names. This is 10.50–10.53 and the U5 tuning.
- **pyannote on 2/12/26:** needs the meeting's audio on the R730 as a trial job, in the same way the Indic worker gets audio.
- **Earlier speaker-separation numbers:** the server's log tool returns only the last 2,000 lines, so the earlier `DIAR EVAL` numbers from r0046 were not visible. This release's start-up queues the measurement again.

## Checks
- **New tests:**
  - backend: 8 integration tests in `test_answer_key.py` (draft, 25 speakers, conflict, append-only, refusals, permissions, import, clips and peaks, jobs, deletion);
  - worker: 7 unit tests in `test_key_eval_units.py` and 4 integration tests in `test_key_eval_flow.py` (learns, never a guest voiceprint, rollback, held-out refusal, once per key, separation, matching);
  - web: 6 tests in `labelling.test.ts` (30 speakers, split and merge, add, time edits, undo and redo, stretches) and 5 in `LabellingPage.test.tsx`.
- **Migration 0056:** up → down → up checked on the scratch database `smriti_mig_scratch` (then dropped).
- **Merge gate** (stop-on-failure script, exit 0, "ALL CHECKS PASSED"): `make lint`; `make test-integration` 1286 passed, 8 skipped; `make web-test` 262 passed; `make web-build`; `make notices-check`; `make tracker-check` (294 rows, 36 date warnings, all on earlier rows).
- **Tracker:** rows 10.54–10.57 added and marked Done on 2026-12-10; `make tracker-check` passes. Manual section 5 checklist: Project Name, Priority P0, Status, dates by status, Friday Win, Dependency "None", Reviewer N/A, Review Result empty. Passed.
