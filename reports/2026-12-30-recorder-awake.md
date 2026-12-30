# The recorder on sleeping devices, and private test recordings (12.10, 10.80)

30-Dec-2026. After 24 minutes of a meeting were lost because the recording device slept.

## The recorder (12.10)

- **Screen kept on** while recording (Wake Lock), on phones and laptops, and asked for again
  each time the page is shown. Where the browser refuses (battery saver, old iPhones) the
  page asks the person to keep it awake.
- **Before recording**, a phone says that switching apps, locking the screen or a call can
  stop it; a laptop says that closing the lid still does.
- **A gap is noticed** by comparing the wall clock with the audio clock. The warning gives
  the times and the minutes missed, during recording where the page still runs (a call
  holding the microphone), otherwise the moment the device wakes.
- **Continue recording**: after a sleep the recording is running again by itself; when the
  browser ended it, the button saves what exists and records on as the next part of the
  same meeting.
- **The meeting page** names every gap, so the transcript is not taken for the whole meeting.

No web page can stop the lock button, a closed lid or a phone call. What was said during a
gap is lost.

## What was tested

| Where | How | Result |
|---|---|---|
| Chromium as an Android phone | made-up microphone; every browser process stopped for 25 s; then the microphone ended | warned before; screen kept on; no false warning in 12 s; said 25 s missed; continued as part 2; both gaps on the meeting page |
| Chromium as Edge on Windows | the same | the same |
| Safari's behaviour (mp4 only, no wake lock, audio clock standing still, muted microphone) | unit tests | pass |
| A real Android phone, iPhone and Windows laptop with Edge | **not tested: none is available here** | checklist below |

The two Chromium runs use Chrome's and Edge's engine, not those devices.

### Checklist for each real device (about 3 minutes)

1. New in-person meeting > Record meeting. "screen stays on" shows under the timer.
2. Leave it untouched for longer than its normal screen timeout: the screen stays on.
3. Lock the phone (laptop: close the lid) for 1 minute, then open it: the warning says about
   1 minute.
4. Phone only: switch to another app for 1 minute and come back. Either it kept recording
   (no warning) or the warning gives the time.
5. Stop and save: the meeting page names the missing minutes.

## Test recordings (10.80)

- Only short excerpts: the 72.7 s window that stopped the library, 4 minutes of the 29-Dec
  meeting and 4 minutes of the 28-Dec meeting.
- Sealed (AES-256-GCM, a key of their own) in the meeting's own folder; deleted with the
  meeting, at the end of its organization's retention, or when taken off the list.
- Only the test runner's token can read them, every read is audited, and the runner keeps
  them in memory only.
- In the Compliance Matrix (Exceptions and temporary data).
- The host workers' temporary audio folders left by a crash are now removed at every start.

Smriti stores a retention period per organization but does not yet delete whole meetings by
age; these excerpts apply it themselves.
