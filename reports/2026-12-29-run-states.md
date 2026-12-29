# 10.71 Run states, and voiceprints checked before and after learning — 2026-12-29

## What people see

- **Scores screen:** each Score now / Learn voices run is a row: Waiting or Running (start time, step, progress bar), Done (finish time, duration) or Failed (plain reason, Retry).
- Score now and Learn voices are off while a run is going; the server refuses a second one too.
- Coming back to the labelling page while a run is going shows a notice with a link to the scores.
- **Speakers tab:** "Separating speakers… started 13:16, about X min left", then "New version ready". The time left is an estimate from the speed of earlier versions and says so when it is passed.

Steps are the real ones: scoring reads both blocks together, so it shows step 1-3 of 3; the voiceprint check goes block by block.

## Voiceprint check

After learning updates a voiceprint, the same speech is matched with the voiceprints before and after, on the labelled blocks and on up to 3 other meetings that never taught these people.
A labelled block that was learned from is marked, because its "after" is flattered.

What the learning result of key v166 does not show: nobody was named in any of the 29 held-out trials, before or after, so "0 wrong names" is not evidence that the voiceprints got better.
Naming in meetings compares with the enrollment recordings only (`SPEAKER_MATCH_USE_LEARNED` is off), so learning changes no names yet.

## Results on 28/12

Filled in after the run.
