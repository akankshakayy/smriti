# 10.73 The corrected voice model, with voiceprints made from labelled speech — 2026-12-29

## Why

The voice model file in use lacked one setting (`feature_normalize_type = global-mean`), so the sound of the room and microphone stayed in every voice.

| Public voices | File in use until now | Corrected file |
|---|---|---|
| Similarity of different people in the same simulated room | 0.96 | 0.19 |
| Named right / wrong of 18 (clean voiceprint, room speech) | 2 / 14 | 18 / 0 |

With voiceprints made from *room* speech (as they are now), 18 people enrolled and strangers present, 30 s of speech, bar 0.65: 17 of 17 right, 0 wrong. The bars stay as they are (0.5 with attendees, 0.65 without).

## What changed (owner's decision of 29-Dec)

- Nobody records again. A voiceprint for the corrected model is made from speech people labelled or confirmed; old voiceprints stay stored and are never used.
- Every confirmation is checked on speech kept aside before it changes a voiceprint.
- Live separation keeps CAM++, a different model that always had this setting: 5 of 5 people in 4 of 4 simulated rooms, against 3 of 4 rooms for the corrected ResNet34.

## Results on 28/12

Filled in after the run.
