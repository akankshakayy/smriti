# 10.43–10.48 Open-set voice matching: what is live, what is not, numbers so far

Written 10-Dec, after r0045. Branch `feat/speaker-not-enrolled` (merged `510cffe`, in r0044 and
r0045). The plan rows have pointed here since 10-Dec, but this file was missing until now.

## Built and deployed (r0044, still in r0045)

| Task | What | State |
|---|---|---|
| 10.43 | **Not enrolled** in the speaker editor: a real person with no voiceprint, optional name for that meeting only, never linked to a user or a voice, not matched again, kept by merges | live |
| 10.43 | **Answer key** per meeting (enrolled / not enrolled / unknown / unlabelled per speaker), `ANSWER KEY` start-up log for `OPS_ANSWER_KEY_MEETINGS` (2/12/26) | live |
| 10.43–10.46 | **Voice eval** stage at every start (`OPS_VOICE_EVAL`): matching on the stored clusters, clustering sweeps, AS-norm calibrated to 2% wrong names, model comparison; numbers only | runs, but **crashed in r0045** (below) |
| 10.45 | AS-norm in matching behind `SPEAKER_MATCH_SCORE_NORM` | built, **off** (no numbers yet to justify turning it on) |
| 10.47 | Typed names are meeting-only; a recurring typed name offers "suggest inviting them to enroll" to admins | live, Done |

## Not done

- **10.44 speaker count, 10.45 thresholds, 10.46 stronger models: no results yet.** The sweeps
  only use fully labelled meetings, and none exists yet (below). The model comparison also
  crashed in r0045: it starts a child process from inside the job process, which
  Python forbids for daemonic processes ("daemonic processes are not allowed to have
  children"). It failed on all 3 attempts. Fixed on `feat/speaker-separation`: the
  comparison now runs inside the job's own process. Goes out with the next release.
- **10.48 apply only what lowers wrong names: not started.** Nothing has been measured that
  could justify a change, so matching is unchanged: unknown stays the default.

## Numbers so far (r0045 start, 12:39 IST; numbers only)

Answer key, 2/12/26 (the only meeting with any labels):

| | |
|---|---|
| speakers | 4 |
| marked Not enrolled | 1 (66.1% of the speech) |
| named as an enrolled person | 0 |
| unlabelled | 3 |
| speech | 6,359.7 s (1 h 46 min) |
| fully labelled meetings | **0** |

Matching as deployed, on what is labelled:
- 17 enrolled voiceprints.
- Threshold 0.65: the no-attendees bar, because the meeting has no attendees besides the owner.
- Margin 0.1.
- The one labelled speaker (Not enrolled) came out **"could be A or B": 0 wrong names, 0 correct names**.

Coverage and the wrong-name rate cannot be computed yet: no speaker is labelled as an
enrolled person.

Open set: 162 trials. AS-norm (top 10 and top 50, 80 public cohort voices) had no
labelled speakers to score. The count sweeps had 0 tracks, because no meeting is fully labelled.

## What it needs

1. Speaker separation fixed first, as asked on 10-Dec. That work is 10.49–10.53 in
   `reports/2026-12-10-speaker-separation.md`. Labelling clusters that hold several
   people would make a poor answer key.
2. Then 2/12/26 labelled in full: every speaker named as an enrolled person or marked Not enrolled.
   The eval then gives correct names, wrong names, "could be A or B", unknown and the
   count error, and 10.44–10.46 can be tuned against it.

## Tracker

10.43–10.46 stay In progress, 10.47 Done, 10.48 To Be Started. Rows point here.
