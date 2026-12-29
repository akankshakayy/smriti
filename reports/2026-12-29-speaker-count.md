# 10.70 One speaker found in a meeting of five (28/12): cause and fix — 2026-12-29

Numbers only. Measured on the answer key v82's labelled stretch (300 s, 5 people).

## Cause: the voice model, not the count or the threshold alone

28/12 was transcribed live. A live meeting is cut into single-speaker pieces, and the pieces are grouped by voice at the end.
The grouping used the voiceprint model (WeSpeaker ResNet34), which scores *different* people nearly as alike as the same person.

| Public voices (LibriSpeech, 5 s pieces) | Same person (5 / 50 / 95 %) | Different people |
|---|---|---|
| ResNet34 (used until now) | 0.74 / 0.84 / 0.90 | 0.34 / 0.53 / 0.73 |
| WeSpeaker CAM++ | 0.70 / 0.81 / 0.88 | -0.02 / 0.13 / 0.36 |

Production's own grouping code with 5 real voices:

| | Speakers found (12 tries) |
|---|---|
| ResNet34 at 0.5 (production) | 1 in every try |
| CAM++ at 0.65-0.70 | 5 in every try |

In simulated rooms (echo, noise, short turns, one person 45% and one 3% of the speech):

| | Share of speech with the wrong speaker |
|---|---|
| ResNet34 at 0.5, no count | 56% (28/12 measured: 56.9% in all, 47.8% confusion) |
| ResNet34 at 0.5, told there are 5 people | 55% (one big voice and four scraps) |
| CAM++ at 0.5 | 4.6% (8 rooms), but about 25 scraps |
| CAM++ at 0.5, scraps under 10 s joined to the closest voice | 1.1% (worst room 7%), exactly 5 people in 7 of 8 rooms |

The settings were picked on these same 8 rooms, with English readers: the labelled meeting is the real check.

## Also found

- The speaker count was read at the meeting's first chunk, before anyone added attendees or a count. It is now read when the recording ends.
- The pyannote runner on the R730 had not run since 10-Dec, so new speaker versions queued since then waited.
- New speaker versions were scored on names only, not on separation.

## Changed

- Live meetings are separated with CAM++ (`LIVE_CLUSTER_MODEL`, CC BY 4.0). Voiceprints and naming keep their model.
- `key_eval` gives new speaker versions the same separation numbers as the current speakers, and runs by itself when a version is ready.
- Start-up logs: `SPEAKER COUNT` (recent meetings) and `KEY BLOCKS` (what to label next); ids and numbers only.
- Labels, current speakers and names are not changed by any of this. Meetings already recorded keep their speakers until a new version is chosen.
- Not changed: uploads and Re-identify use the batch diarizer, which still groups with ResNet34.

## Results on 28/12

Filled in after the run.
