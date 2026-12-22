# 10.66 Speaker identification v2, part 1: joint naming of a whole meeting — 2026-12-22

Branch `feat/speaker-id-v2`. Plan rows 10.66 (joint assignment) and 10.51 (enrolled voices during separation); new requirement of 18-Dec, built 22-Dec.

## What it does

Until now each voice was matched on its own, which has two problems:
- Two voices could both "be" the same person.
- A voice close to two people stayed "could be A or B" even when one of them clearly
  belonged to another voice.

Speakers are now named for the **whole meeting at once** (`speaker_id.joint`):

1. **Enrolled voices fix the speaker separation.**
   - **Split.** A voice whose confident pieces (clearly one enrolled person) belong to
     two different people, each with at least 20 s and a quarter of the voice, is two
     people that the diarizer put together. Its turns are cut where the person changes.
   - **Merge.** Two voices that both clearly match the same person and never talk at
     the same time are one person that the diarizer split.
2. **One person per voice, "unknown" always allowed.** Names go to voices with the
   highest total score, where a person counts only at or above their threshold
   (Hungarian assignment over voices × people, plus one "unknown" per voice).
3. **Sureness.**
   - Only people not given to another voice count as competitors.
   - **Sure:** well above the threshold, far ahead, and the voice's own best match.
   - **Likely:** above the threshold.
   - **Could be A or B:** a free competitor is within the margin.
   - **Unknown:** with its reason. The new reason is "its closest person fits another
     voice better".

Nothing is ever forced, and nothing is overwritten:
- Every diarizer's speaker version gets a **joint companion**: a new `speaker_versions`
  row with its own turns file (method `joint`).
- The meeting's current speakers, names and suggestions are unchanged.
- The owner gets an Inbox notice, *New speaker names are ready to check*, with counts and
  a link to `?tab=speakers&speakers=new`.
- On the Speakers tab, **New** shows it and you can switch between versions.

## Scoring and the 2% gate

- When the answer key is scored (*Score* in labelling mode, `key_eval`), every ready
  speaker version of the meeting is scored too: wrong names by named seconds and per
  voice, sure voices that were wrong, and coverage. These are `answer_key_scores` rows of
  kind `speaker_version`, numbers only.
- Joint naming becomes the **production default** only when both of these hold:
  - `SPEAKER_JOINT_DEFAULT=true` (off);
  - the newest joint score has **at most 2% wrong names** (`SPEAKER_JOINT_MAX_WRONG_RATE`).
- After that, `identify_speakers` names the current speakers together. People's own
  labels are never split or merged.
- Until both hold it stays an option on the Speakers tab. The start-up log line
  `SPEAKER JOINT DEFAULT` gives the gate's state.

## Runs

`OPS_JOINT_SPEAKER_MEETINGS="2/12/26,latest:3"` (start-up, once per meeting):
- **2/12/26:** a joint version from its ready pyannote version.
- **The 3 most recent meetings:** a pyannote version on the R730 first; its matching then
  queues the joint version.

Counts and links: see the end of this report (filled in after the run).

## Tests

- `backend/tests/test_speaker_joint.py` (13 tests):
  - the Hungarian solver against brute force;
  - "A or B" resolved jointly; unknown always allowed;
  - splits (two people in two turns; one turn holding two people); no split for a
    little of someone else;
  - merge, but never of voices talking at once;
  - sureness and "another voice"; ineligible voices keep their reason;
  - version scoring on scored lines only.
- `backend/tests/integration/test_speaker_versions.py` (3 new tests):
  - Asha and Ravi merged in one voice and Asha split into another: one split, one merge,
    both named once.
  - The base version and current speakers are untouched; the notification holds ids and
    counts only.
  - The gate: off, no score, 5% refused, 1.5% passed.
  - Targets by title and `latest:N`, with "diarizer first" when no version is ready.
- Web: `speakerVersionNotice.test.tsx` (notice text and link).
