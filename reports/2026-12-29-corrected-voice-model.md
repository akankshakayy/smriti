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

## Separating speakers (simulated 8-minute meetings, 5 people, real voices in simulated rooms)

| How | Speakers found | Wrongly separated |
|---|---|---|
| Whole recording at once, old model (uploads until now), 6 rooms | 1–2 | 36–56% |
| Whole recording at once, corrected model, bar 0.5 | 47–74 | 64–78% |
| Same, bar 0.7 | 19–32 | 36–60% |
| Window by window, old model inside windows (live until 29-Dec afternoon), 4 rooms | 1 | 56% |
| Window by window, corrected model inside windows (live from 29-Dec 14:53, then uploads and Re-identify), 4 rooms | 3–4 | 15–32% |

Switching only the clustering model for live meetings (10.70, 29-Dec 13:16) was not enough: the old model still joined different people inside each window.

## Results on 28/12

Answer key v166, 10 labelled minutes, 5 people (3 enrolled, 2 guests).

**Voiceprints** made from the labels: 3 (of 18 enrolled). Held-out minutes 5-10, 10-second clips cut by the labels:

| Voiceprints | Right | Wrong | No name (of 29) |
|---|---|---|---|
| Old | 0 | 0 | 29 |
| Corrected | 23 | 0 | 6 |

**Separation** (missed / false / confusion):

| | Speakers in the labelled part | Total wrong | Missed | False | Confusion |
|---|---|---|---|---|---|
| Current speakers (old model) | 1 of 5 people | 51.2% | 18.6% | 0% | 32.6% |
| Re-run, window by window, corrected model | 2 of 5 | 51.1% | 26.8% | 0% | 24.4% |
| - minutes 0-5 | 2 of 5 | 55.0% | 21.6% | 0% | 33.4% |
| - minutes 5-10 (held out) | 1 of 3 | 47.5% | 31.6% | 0% | 15.9% |

The re-run found 7 voices in the whole meeting (was 1), but in the labelled part three people are still in one voice, so no voice gets a name: 0 right, 0 wrong. The simulated meetings improved clearly (56% to 15-32%); the real one did not. **Separation, not naming, is what fails now.**

**The recording:** one microphone, Edge on a Windows computer, Opus 48 kHz mono. Voices are 15-22 dB above the room noise but muffled: only 0.1-0.6% of their energy is above 3.4 kHz. Most missed speech is the main speaker talking quietly (73 s in minutes 5-10).

**Correction:** the pyannote run with 8 voices reported earlier on 29-Dec was another meeting. The one for 28/12 is running; its score follows here.
