# Web recorder for in-person meetings (12.8)

**Date:** 2026-11-23 · **Branch:** `feat/web-recorder` · **Merge:** `ab64bcc` (lint, 579 Python tests, 43 web tests and the web build passed, through the stop-on-failure check script)

**Note on the plan:** task 12.8 isn't in the Plan tab of the sheet, whose phase 12 ends at 12.7. It was done because it was named in the prompt.

## What was built

- **"Record meeting"** on an in-person meeting's page, while no audio has been uploaded:
  - uses MediaRecorder (WebM/Opus);
  - a microphone picker, plus a live level meter (RMS, updated ten times a second);
  - a clear indicator (pulsing dot, "Recording · m:ss", parts saved and waiting);
  - a warning before the tab is closed or left while recording or saving;
  - a warning after **60 s of silence**.
- **Online meetings** show a note instead: the browser can't hear the other people in a call, so online meetings use the desktop app (or uploading both tracks).
- **The recording notice:**
  - before the first recording, the user must tick "I have told everyone in the room that this meeting is being recorded";
  - `POST /conversations/{id}/recording/consent` stores when, by whom and which notice text (`web-recorder-1`) on the conversation (migration 0026), and is audited;
  - the server refuses chunks (428) until it has been recorded.
- **Chunked, resumable upload: new.** There was no resumable upload API before this task, only a one-shot multipart track upload, so it was built here:
  - `PUT …/tracks/{source}/chunks/{n}`: the raw chunk with `X-Chunk-SHA256`, checked on arrival (422 on mismatch). Re-sending the same chunk is harmless; different bytes for a received index get 409.
  - `GET …/chunks`: what the server holds, with `next_index`.
  - `POST …/chunks/finalize`: joins chunks 0..n-1 into the immutable track (the same `audio_tracks` row, with the whole file's checksum), deletes the chunks, and lists any missing ones with 409.
  - The page then calls the existing `/recording/complete`, which starts the pipeline.
  - The desktop app's upload queue (12.6) can use the same API.
- **Chunks are 10 s long and sent as they are made:**
  - a crash or a closed tab loses at most the chunk in flight;
  - a failed upload is retried with backoff while recording continues;
  - on reload, the page offers **"Keep what was saved"**, and blocks a new recording until then.

## Tests

- **Backend** (`test_chunked_upload.py`):
  - consent is required, 422 if not informed, editors only, audited;
  - a checksum mismatch is refused;
  - same chunk → `already_received`, different bytes → 409;
  - resume via `next_index`;
  - viewers 403, strangers 404;
  - finalize lists missing chunks, joins in order with the right checksum and size, deletes the chunk files, and refuses a second finalize and late chunks;
  - `/recording/complete` then queues `transcribe`;
  - in-person meetings have no system track.
- **Web:**
  - `chunkUploader.test.ts`: order and checksums, retry until stored, resume after what the server holds, empty chunks skipped;
  - `MeetingRecorder.test.tsx`: online → desktop note; the notice is required before the first recording and the consent is sent; chunks are uploaded with the checksum header while recording; stop → finalize → complete; an interrupted recording is offered for keeping, and blocks a new one.

## The 2-minute test in Chrome

**What could and couldn't be done here:** this machine has no microphone and no Chrome install. The test therefore used **Playwright's Chromium** (the Chrome engine) with Chrome's fake-microphone flags, fed with 120 s of real meeting speech from a WAV file. It drove the real web app (Vite dev server), the real backend and the real worker. **A test with a person speaking into a real microphone in desktop Chrome is still to be done**: please try one.

| Check | Result |
| --- | --- |
| Microphone picker | 3 inputs offered |
| Notice | dialog shown; "Start recording" disabled until ticked; consent stored (`web-recorder-1`) |
| Indicator after 2 min | "Recording · 2:00 · 12 parts saved" |
| Level meter | moved with the speech (samples 0–59 of 100) |
| Silence warning | not shown during speech, as expected (the 60 s silence path wasn't exercised in the browser) |
| Before-leave warning | armed while recording |
| Track | `audio/webm`, 1.94 MB, decodes to **120.4 s** of Opus audio, 48 kHz mono |
| Pipeline | transcribe ✓ (36 segments), diarize ✓, screen ✓, summarize ✓, extract_actions ✓ (0 action points), index ✓ |
| Crash test | tab killed about 25 s in; the server held parts 0–1 (20 s, 314 KB); reopening offered "Keep what was saved" (2 parts); the track decodes to **20.0 s** (about 5 s lost, less than one chunk); the pipeline ran too |

**Problems met during the test:**

- **Summarize and index failed at first** because the LLM tunnel had dropped (`Connection refused`). After `make llm-tunnel` and the Retry endpoint, both succeeded. This is environment, not code.
- **`extract_actions` failed on the 20-second crash recording.** The model replied `{}` three times (nothing to extract), and the schema check treated a missing `action_points` key as a wrong shape. That's a bug: it's fixed in the next branch (Fix A, `actions.extract@2`).
- **Content:** WebM from MediaRecorder carries no duration header ("N/A" in ffprobe). Decoding and ASR are unaffected.
- **Small leftover:** finalize leaves an empty `chunks/` folder behind.

## Not done

- **A real-microphone test in desktop Chrome:** needs a person and a microphone.
- **Continuing after a crash:** the saved part becomes the track. To record more, start a new meeting, because two MediaRecorder streams can't simply be joined into one file.
- **Chunk uploads aren't audited one by one** (that would be 360 entries an hour). Consent and finalize are audited, with the chunk count.
