# Speaker models: Eko audio and public data, reported separately (10.64) — 2026-12-22

Models ran on the R730 only. Numbers only: no names, titles or text.

## 1. On Eko audio (what matters)

**Accuracy on Eko audio cannot be stated yet for any model.** The labelled speech holds
0 enrolled people, so nothing can be counted as a right name. What was measured
(`voice_diag`, 22-Dec, 1 h 44 min of audio):

**The production model (WeSpeaker ResNet34-LM) separates Eko voices poorly:**
- 18 enrolled people make 153 pairs of *different* people. Their voiceprints score 0.73
  against each other (median); **139 of 153 pairs are above 0.5**, the naming threshold
  when attendees are known.
- 74 pieces of one speaker who is **not enrolled** still scored 0.83 (median) against the
  closest enrolled person; the lowest was 0.76. The bar without attendees is 0.65.
- None of the 74 was given a wrong name, only because two people were always too close
  together (the 0.1 margin). The threshold itself stopped none of them.
- Subtracting the average voice lowers the 0.83 to 0.74. Removing room echo did not help.

**The other models have no Eko accuracy at all.** They need voiceprints of their own;
enrollment recordings are deleted after use, and there is no labelled enrolled speech.

| Model | Accuracy on Eko audio | Seconds per audio second | Peak memory |
|---|---|---|---|
| WeSpeaker ResNet34-LM (production) | not measurable; weak separation, above | 0.044 | 5.9 GB* |
| WeSpeaker CAM++-LM | not measurable | 0.024 | 5.8 GB* |
| 3D-Speaker CAM++ (VoxCeleb) | not measurable | 0.022 | 0.6 GB |
| 3D-Speaker ERes2NetV2 | not measurable | 0.072 | 0.9 GB |
| WeSpeaker ResNet152-LM | not measurable | 0.112 | 0.8 GB |
| WeSpeaker ResNet221-LM | not measurable | 0.134 | 0.8 GB |

\* Includes the room-echo removal run; the model itself needs about 0.4 GB.

## 2. On public data (LibriSpeech, clean read English, 40 speakers)

**These numbers do not predict Eko results**: no Hindi, no meeting rooms, no far microphones,
one speaker at a time. They only show which models are worth testing on Eko audio.

| Model | EER 3 s | EER 10 s | Named 10 s | Wrong of named 10 s | d' 10 s | RTF | Peak MB |
|---|---|---|---|---|---|---|---|
| wespeaker_en_voxceleb_resnet34_LM | 5.07% | 2.92% | 92.9% | 0.45% | 3.808 | 0.0191 | 367 |
| wespeaker_en_voxceleb_CAM++_LM | 0.32% | 0.02% | 99.6% | 0.00% | 7.875 | 0.0122 | 367 |
| wespeaker_en_voxceleb_resnet152_LM | 0.41% | 0.03% | 98.8% | 0.00% | 8.819 | 0.0708 | 585 |
| wespeaker_en_voxceleb_resnet221_LM | 0.08% | 0.04% | 98.3% | 0.00% | 8.696 | 0.0779 | 598 |
| wespeaker_en_voxceleb_resnet293_LM | 0.32% | 0.02% | 98.3% | 0.00% | 8.982 | 0.142 | 617 |
| 3dspeaker_speech_campplus_sv_en_voxceleb_16k | 0.50% | 0.02% | 100.0% | 0.00% | 8.085 | 0.0153 | 365 |
| 3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced | 0.00% | 0.00% | 100.0% | 0.00% | 8.94 | 0.0183 | 363 |

Still running: 3D-Speaker ERes2Net, ERes2NetV2 and ERes2Net-large.

EER = the error rate where wrong accepts and wrong rejects are equal. 240 test pieces per
length: differences between the good models are too small to rank them.

## 3. What follows

- The production model is clearly the weakest on public data and separates Eko voices
  poorly. Replacing it is the main lever, not a new threshold.
- First candidate: **WeSpeaker CAM++-LM** (CC BY 4.0, faster than today's model). The
  3D-Speaker models score as well, but their weights' licence is not stated.
- Until it is replaced, treat every suggested name as a suggestion.
- **Needed from Akanksha:** 20–30 minutes of 2/12/26 labelled, with several enrolled people.
  It gives the first real accuracy, and voiceprints for the other models without anyone
  recording again.
