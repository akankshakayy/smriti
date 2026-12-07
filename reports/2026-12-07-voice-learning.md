# 10.38 Learning from every meeting: versioned voiceprints, negative examples, weekly recalibration

Date: 2026-12-07 · Branch: `feat/voice-learning` · Migration: `0054_voice_learning`

## What was asked (plan row 10.38)

A confirmation refines the enrolled person's voiceprint only from clean speech
(>= minimum seconds), weighted so one meeting cannot dominate, with the enrollment as an
anchor. Every voiceprint is versioned, with rollback. A wrong suggestion is stored as a
negative example and tightens the threshold or margin for that pair of people. A weekly
recalibration from all confirmations keeps suggestion precision >= 98% (a setting) and
reports the resulting coverage. Only owners and editors teach. Every change is audited.

## What was built

### Learning only from clean speech, and only a little (`speaker_id.learning`, `learn_voice`)

- **Clean speech only.** `learn_voice` now uses the same clean-speech sorting as matching
  (10.36/10.37): low-audio lines, lines overlapping another speaker on the same track,
  and unclear lines are left out. Less than `SPEAKER_MATCH_MIN_SPEECH` (10 s) of clean
  speech: nothing is learned.
- **Wrong names are caught.** Speech that scores below `VOICE_LEARN_MIN_SCORE` (0.3,
  [decide]) against the current voiceprint is not learned from. It is probably a wrong
  name.
- **Skips are kept.** A skip is a `voice_profile_updates` row with `applied = false` and
  a `reason` (`not_enough_speech` / `too_different` / `other_model`). It counts as the
  meeting's one try. "Refined from N meetings" on `/voice` counts applied rows only.
- **Two parts, encrypted like the voiceprint.** The anchor is the enrollment recordings
  (a second device is averaged into the anchor by speech seconds). The learned part is
  the weighted sum of what meetings added. A meeting weighs its clean seconds, capped at
  `VOICE_LEARN_SECONDS_CAP` (60), so a long meeting counts like a short one.
- **The mix.** The voiceprint is the anchor plus the learned mean. The learned share is
  `min(1 − VOICE_ANCHOR_MIN_SHARE, VOICE_LEARN_MAX_MEETING_SHARE × total weight /
  largest meeting weight)`. So the enrollment is always at least half (0.5), and no single
  meeting is more than 20% (0.2) of the voiceprint. Both values are [decide].
- **Who taught it.** `taught_by` (the owner or editor who confirmed the name) is carried
  in the job and stored on the update and the version.

### Versions and rollback

- `voice_profile_versions` holds the whole state of every change: `enrolled`,
  `re_recorded`, `device_added`, `learned` and `rolled_back` (with `restored_version`).
- A re-recording starts afresh: earlier versions and the learning log are deleted with
  it. Deleting the voiceprint cascades to all of its versions.
- `GET /me/voice/versions` returns numbers and dates only (never the voiceprint, never
  which meeting). `POST /me/voice/rollback` makes the chosen version current, as a new
  version. Both are the signed-in person's own, and both are audited (from/to).
- Web `/voice` has a **History** card listing the versions. "Go back to this version"
  asks first (`useConfirm`).
- The migration makes existing voiceprints version 1 with themselves as the anchor (a
  copy of the ciphertext, no decryption). This was checked on a scratch database.

### Negative examples (`speaker_id.negatives`)

- A suggestion settled as wrong becomes a `speaker_negative_examples` row: `rejected`,
  `unknown`, or `named_other` with the person it really was. The row holds scores and
  user ids only, and cascades with the meeting. The speaker edit's audit entry carries
  `negative_example`.
- **Nobody named:** the suggested person's threshold becomes the wrong score plus
  `VOICE_NEGATIVE_STEP` (0.05), at most `VOICE_NEGATIVE_MAX_THRESHOLD` (0.85).
- **Someone else named:** the margin for that pair becomes their gap (when the actual
  person was the runner-up) plus a step, with one more step for each repeat, at most
  `VOICE_NEGATIVE_MAX_MARGIN` (0.3).
- `matching.rules_for` feeds both into `Rules.threshold_for` / `margin_for`. The hooks
  for these were left in `decision.Rules` by 10.36. Only the meeting's organization
  counts.

### Weekly recalibration (`speaker_id.calibration`, stage `recalibrate_voice`)

- **Queued** once per ISO week by the worker's daily tick (`ensure_weekly_job`). Each
  organization with someone enrolled is calibrated once per week.
- **Examples.** For each meeting, speaker and person put first by a matching run (newest
  run per triple), the example is **correct** if the confirmed name is that person, and
  **wrong** if someone else was confirmed, the suggestion was rejected, or the speaker
  was marked unknown. Unsettled speakers are left out. Runs compared with the whole
  organization are put on the attendees' scale by the stricter bar's offset.
- **Threshold choice.** It is the lowest threshold in [0.40, 0.90] (steps of 0.01) from
  which every higher threshold keeps precision >= `VOICE_TARGET_PRECISION` (0.98), with
  the margin rule replayed.
- **Coverage** is the share of speakers named as an enrolled person who would have been
  suggested correctly. Both the new and the old threshold's precision and coverage are
  stored.
- **When nothing changes.** With fewer than `VOICE_CALIBRATION_MIN_EXAMPLES` (20)
  settled speakers, the row is stored with `applied = false` and the note
  `not_enough_examples`. If the target cannot be reached, the threshold goes to the top
  of the range (`target_not_reached`).
- **Where it goes.** Each run is a `voice_calibrations` row (numbers only), an audit
  entry and a `VOICE CALIBRATION {…}` log line. The newest applied row is the
  organization's threshold. The no-attendees bar keeps its offset (0.15 by default).
- The consistency check is not replayed (it only removes suggestions), so the stored
  precision is if anything understated and the coverage overstated.

### Only owners and editors teach

Learning, negative examples and the confirmations calibration reads all come from the
speaker editor's operations. Those need editor access to the meeting; viewers get
403/404 (existing tests).

## Settings added (`.env.example` updated)

`VOICE_LEARN_SECONDS_CAP`, `VOICE_ANCHOR_MIN_SHARE`, `VOICE_LEARN_MAX_MEETING_SHARE`,
`VOICE_LEARN_MIN_SCORE`, `VOICE_NEGATIVE_STEP`, `VOICE_NEGATIVE_MAX_THRESHOLD`,
`VOICE_NEGATIVE_MAX_MARGIN`, `VOICE_TARGET_PRECISION`, `VOICE_CALIBRATION_MIN_EXAMPLES`,
`VOICE_CALIBRATION_MIN_THRESHOLD`, `VOICE_CALIBRATION_MAX_THRESHOLD`.

## Tests

- `backend/tests/test_voice_learning_units.py`:
  - The meeting cap and the anchor and meeting shares.
  - The mix.
  - Threshold choice: lowest safe threshold, too few examples, target not reached,
    margin replay.
  - The ISO week.
  - Learned bars changing `decide` for one person or pair only.
- `backend/tests/integration/test_voice_learning.py`:
  - A confirmation refines the voiceprint by exactly the expected mix, with a version,
    `taught_by` and an audit entry.
  - Faint lines teach nothing, and the skip is kept once.
  - Versions list and rollback (422 for a missing version; another person sees none;
    deletion removes the versions).
  - A rejection raises that person's threshold only.
  - Naming someone else widens the pair's margin.
  - The weekly recalibration sets the threshold that `rules_for` uses (both scopes),
    once per week, audited.
  - The weekly job is queued once per ISO week.
- `test_speaker_id.py`:
  - Naming a 200 Hz voice as Ravi (400 Hz) now records a `named_other` negative example
    and is **not** learned from (`too_different`). Before this change it was averaged
    into Ravi's voiceprint.
  - Enrollment, added device and re-recording versions.
- `test_meeting_deletion.py` passes with the new tables (all cascade with the meeting).
- `web/src/pages/VoicePage.test.tsx`: the History card, and rollback only after
  confirming.

## Checks

Merged after `make lint`, `make test-integration`, `make web-test` and `make web-build` all
passed through the stop-on-first-failure gate. Migration 0054 goes up and down cleanly on
a scratch database, and its backfill was checked there.

Tracker: row 10.38 passes the manual's section 5 checklist: status Done, start and
completion dates, Friday Win, blocker "None", reviewer N/A until one is named.
`make tracker-check` passes.

## Open points

- The [decide] values (anchor share 0.5, meeting share 0.2, minimum learning score 0.3,
  negative step and caps, precision target 0.98, 20 examples) need the project lead's
  confirmation.
- When a confirmed name is later changed, what that meeting already taught is not
  subtracted. Per-meeting contributions are not stored, to keep no meeting-derived
  embeddings. The person can roll back, the minimum-score check stops most wrong
  confirmations, and one meeting is at most 20%.
- Negative examples do not expire. A recalibration does not relax a person's or a pair's
  learned bar.
- Calibration numbers appear in the dashboard in 10.39. 10.40 re-runs matching on the
  meetings since 2 December with these rules.
