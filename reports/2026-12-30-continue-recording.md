# "No speech found" after Continue recording (12.11), 30-Dec-2026

Times are IST. Nothing was deleted and nothing was released during the investigation.

## What the server received

| Part | Recorded | Length | Size | Sound |
|---|---|---|---|---|
| 1 | about 16:23:20 | 2 s | not measured | no words recognized; loudness not measured |
| 2 | about 16:39:50 to 18:46 | 7,559 s (126 min) | 121.7 MB | real: middle loudness -31 dBFS, 1 s of silence below -60 dBFS, 96.4 min of detected speech |

Part 2 has no damaged packet; three gaps in its timestamps, 0.6 to 1.2 s each. A part can only
be closed once the server holds every piece the browser made, and both were closed.

**Lost:** about 16.5 minutes, 16:23:2x to about 16:39:50. No audio of them reached the server.

## Why

- **The stop.** The recorder ended about 2 seconds after it started, not at 16 minutes: another
  Smriti page was opened right after Record (confirmed by the owner), which closed the recorder
  without a word. 16 minutes is how long it went unnoticed.
- **Continue recording** did reconnect a working microphone (table above).
- **"No speech found" was wrong.** All of part 2 was transcribed by 19:02. The page showed part
  1's empty result while the speakers of the whole recording were being separated. That step was
  stopped twice at 19:39 and is not finished.
- **Run again** (19:39) then marked the empty version as the one to keep.

## Changed

- Each start and each Continue checks the microphone: "microphone works" at the first sound,
  after 4 s without any a warning on the page, in the tab's title, a tone and a vibration, with
  *Reconnect the microphone* and the choice of another one.
- The same alarm when a recording stops by itself.
- Links, the meeting's tabs and the back button no longer close a running recording.
- An empty first part no longer reads "No speech found" while the rest is processed.
- Run again never keeps a version that lacks audio added later.

## Tested

Chromium as an Android phone and as Edge on Windows, with a made-up microphone: pass. **Not on a
real phone or laptop:** the owner runs the checklist below right after the release (30-Dec).

1. Record, say a few words: "microphone works" shows.
2. Tap Home and Back: the recording goes on and says so.
3. Mute the microphone in the system settings, start a recording: the warning comes in about 4 s
   with a tone; unmute and speak: it goes.
4. Take a call or unplug the microphone: "Recording stopped"; Continue, speak: "microphone works".
5. Stop and save: the transcript has both parts.

## E-mail rule (18.6)

An approval after 9 pm, or a meeting whose newest version is still being made at 9 pm, is e-mailed
within a minute of that version's summary being checked, also after midnight, never with an earlier
or unchecked summary. The log names each recipient (shortened) with the time and result.

## Evening of 30-Dec: what the server log shows

- *Stop processing* was not received after 20:00: the second transcription, asked for with Run
  again at 19:39, ran to its end at 21:30:46. Its speakers have been separated since 21:30:51.
- That version waits for *Use this version*; until then the meeting keeps its earlier version.

## Waiting on the server, not on the laptop

The laptop was closed and the waiting stopped with it. `scripts/release_when_idle.py start
<meeting id>` now runs the deploy gates on the laptop, then waits on the server and releases once
the meeting's summary is checked, no job runs and nobody has recorded for 10 minutes. It gives
up after 10 hours and releases only the commit it was started for (`status`, `cancel`).
