# 10.72 Speaker separation methods compared on 28/12's labelled blocks — 2026-12-29

Goal: under 25% of the labelled speech wrongly separated, and close to the 5 people who spoke.

## Before (key v166, 600 s labelled, 571 s scored)

- 5 people, 1 speaker found; 51.2% wrong: 18.6% missed, 0% false, 32.6% confusion.
- Matching: 0 correct, 0 wrong, 1 "could be A or B".

## Methods

| Method | How it is made |
|---|---|
| Old | the meeting's current speakers (ResNet34 at 0.5) |
| Today's live setup | the recording replayed through the live code with CAM++ (`separation-host`) |
| pyannote community-1 | on the R730 host |
| Each new one + enrolled voices | the joint version (10.66) |

DiariZen is not run: its weights are CC BY-NC 4.0 (non-commercial), so Smriti could not use it even if it won.

## Results

Filled in after the runs.
