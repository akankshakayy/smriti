# Separating speakers with voiceprints, and the fixed test set (10.75, 10.76), 29-Dec-2026

**Question.** Naming works (23 of 29 right, 0 wrong), separation does not: 51% of the labelled speech of 28/12 is wrongly separated. Can the voiceprints separate the speakers?

## Method
Speech is cut into 1.5 s windows, one every 0.5 s. Each window is compared with every enrolled voiceprint. A moment goes to a person only when the score passes a bar and is clearly ahead of the second best; that also splits a stretch in which two enrolled people talk. Everything else is clustered as before, with the people already found as anchors.

## Choosing the settings (simulated rooms only)
Six simulated 5-minute rooms (public voices, 5 people, 3 of them enrolled, each quieter than the one before). The settings were chosen here and not on the labelled meeting, so its score stays honest.

| Method | Wrongly separated, average (worst room) |
|---|---|
| Current | 27.2% (38.2%) |
| Current, every stretch brought to the same loudness first | no real change (28.1% against 28.3% on the five rooms finished) |
| Voiceprint windows, 1.5 s, bar 0.35, margin 0.05 | **16.2% (22.1%)** |
| Voiceprint windows, 2.5 s, bar 0.35 | 15.8% (23.3%) |

About 9% of the seconds given to a person by the voiceprints were someone else's, so the bar is a compromise; stricter ones are in the test set too.

## Fixed test set
Every meeting whose newest answer key has a fully labelled stretch is separated with every method and scored the same way: all labelled speech, each 5-minute block, and the blocks that never taught a voiceprint. Today that is two blocks of 28/12; every newly labelled block joins by itself. It runs when the app starts, once per change label (`OPS_SEPARATION_TEST_SET`) and set of labels. A method replaces the current one only when it separates better **and** at most 2 of 100 names are wrong.

## Result on 28/12
Follows from the first run.
