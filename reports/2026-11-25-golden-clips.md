# Golden clips: Sahayak calls, meeting clips, correction page (plan 4.2.2)

Date: 2026-11-25 · Branch: `feat/golden-clips` · Plan row: 4.2.2 (and 4.2's details)

## Result in one paragraph

The 20 Sahayak RM–CSP calls are now golden samples on the to-correct list, with their original audio, tags and every existing transcript kept as a draft. A local correction page lets you type each reference yourself, with the audio and the drafts beside an empty editor, and records who saved or verified it and when. The meeting clips (part B) are **not cut yet**: copying the meetings from the Smriti server needs your own login, and you chose to skip that for now. The tools are ready (`make golden-fetch`, then `golden-clips`). Nothing is scored until a reference is verified. Bengali is reported as "not measured".

## A. Phone calls (20)

- **Samples:** `eval/golden/asr/sahayak-call-<id>/` for #89, 415, 431, 434, 454, 460, 501, 504, 509, 517, 521, 528, 536, 539, 540, 541, 558, 567, 571, 574.
- **Audio:** the original MP3s. The copies in `eko-rm-voice-agent/data/stt_bench/audio/` were downloaded from the Sahayak server, and all 20 match the server's file sizes byte for byte (`sizes.txt`) and the audio embedded in `compare_share.html` (sha256). So none needed extracting from the page, and none is re-compressed. Each sample records this in `origin.audio`.
- **Tags:** `source=sahayak_call`, `meeting_type=phone`, one mixed `call` track, `speakers=2`, `roles=[RM, CSP]`.
  - **Language:** guessed from the share of Latin-script words in the Sarvam code-mix draft. All 20 came out `hinglish`; you confirm or change it on the page.
  - **Overlap:** tagged on 12 calls (415, 454, 460, 501, 504, 528, 536, 539, 540, 541, 571, 574). The rule is two Sarvam voices at once for at least 1 s, with 400 ms ignored at each end of a line because Sarvam's phrase timestamps run long. Without that trim, almost every call would have counted.
  - **Noisy:** tagged on **none**. The estimated SNR (loudest vs quietest 10% of 30 ms frames) is 36–64 dB on all 20, well above the 15 dB threshold. The phone codec hides background noise from this measure, so tick *noisy* on the page wherever you hear it.
  - The measurements behind every tag are kept in `detected`.
  - Sahayak marks #571 and #574 as not CSP calls (`origin.csp_call_per_sahayak: false`); they keep the RM/CSP roles you asked for.
- **Drafts** (`drafts/*.json`, all marked `on_prem: false`, nothing re-sent):
  - `sahayak_live`: the live site's transcript, made with Groq `whisper-large-v3-turbo`, with the site's RM/CSP labels.
  - `groq_whisper_local_voices`: the A/B test's "Whisper" column, which was actually **Groq** `whisper-large-v3` plus a local voice model. It isn't on-prem either.
  - `sarvam`: Sarvam `saaras:v4` code-mix. For #415, #501 and #504 the HTML shows one line fewer than the stored result, and the draft keeps the stored result with all its lines (noted in `notes`).
  - In both A/B-test drafts the roles were named by Claude (cloud); the speaker shows as "voice letter (role)".
- **On-prem drafts:** `golden-draft` (Smriti's faster-whisper `large-v3-turbo` int8 plus the sherpa-onnx diarizer, `faster_whisper_large-v3-turbo`) runs in the background on the laptop CPU. The first run stopped after 3 of 20; it was restarted after the merge and skips samples that already have the draft. Run `make eval-sync` once it finishes.
- **Privacy:** no phone number or caller/RM name is copied into `meta.json`, only the Sahayak recording id and URL. A test checks this.

## B. Meeting clips (8–10): ready, not run

- `make golden-fetch` logs in to `https://indev.eko.in/smriti/api` **as you** (the password is typed at the prompt and never stored; every read is audited by the API). It copies f4828db5…, ad623120…, b1882c2f… and the largest in-room meeting you can see (the 85-minute one) into `eval/golden/sources/<id>/`: the tracks, checked by sha256, and the current transcript (raw view where you are owner or editor).
  - I could not do this myself. My SSH user on the R730 has no Docker access, and admins can't read meeting content by design.
- `python -m smriti_eval golden-clips <id>=3 …` picks non-overlapping windows. Each is 2–5 minutes (aiming for 3.5) and starts and ends on line boundaries. Windows are ranked by number of speakers (≥ 3 s of speech each), then overlap, then speech. Every track is cut at the same times (16 kHz WAV).
  - Each clip is tagged the same way as the calls, plus `drafted_from.conversation_id`, so a cloud recognizer can only ever score clips of allow-listed meetings.
  - The meeting's own transcript becomes a draft. A Sarvam transcript is refused unless the meeting is in `CLOUD_ALLOWED_RECORDINGS`, so only the three allow-listed meetings can have Sarvam drafts.
  - Suggested split: 3 + 2 + 2 from the allow-listed meetings and 3 from the 85-minute one, decided after looking at their types and speakers.
- Then run `golden-draft` on the clips to add on-prem drafts.

## C. Correction page

`make golden-correct` opens `http://127.0.0.1:8765/`, which is bound to localhost and refuses other Host headers. It has an index of samples with their status and last correction, and one page per sample:

- **Audio:** the audio with a speed control and keys: Alt+N new line at playback time, Alt+E end = now, Alt+K play/pause, Alt+←/→ 3 s. All tracks of an online meeting play together.
- **Drafts:** every draft side by side with a cloud / on-prem badge. Click a line to jump there; the current line is highlighted.
- **Reference editor:** it **starts empty**. The only optional help is a timing skeleton from a draft (times only: no words, no speakers). You give each line a track, start, end, speaker and text, and can set language, noisy/overlap, speaker count and notes.
- **Saving:**
  - A name is required. *Save* writes `reference_transcript.txt` and `reference_turns.tsv` (checked by the scorer's own parsers) and adds `{by, machine_user, at, action, lines, words}` to `meta.json` `corrections`. The sample stays `to_correct`.
  - *Save and mark verified* needs text and a speaker on every line. It sets `verified_by` / `verified_at`, and only then does the sample count.
  - Saving a verified sample again without verifying takes it back out of scoring.
  - Unsaved edits are kept in the browser.

I checked the page in a headless browser on one call: drafts, badges, tags and the empty editor all rendered.

## Eval changes

- New `reference_status: to_correct`: never scored, and the reference may be missing.
- New `call` track and `phone` meeting type; `source` and `tags` are breakdown categories (`source:<x>`, `tag:<x>`).
- **Languages with no verified words are reported as "not measured"** in the results (`breakdown`) and the printed table. Bengali has no samples, so it reads `language:bn  not measured`. English and Hindi read the same until they have verified samples.
- `meta.schema.json`, `eval/README.md`, `eval/golden/README.md` and `CLAUDE.md` describe all of this.

## Checks

`make lint`, `make test-integration`, `make web-test` and `make web-build` were run before the merge (results in the merge commit's gate run). New tests on synthetic data only: `eval/tests/test_golden_import.py`, `test_golden_meetings.py`, `test_correct.py`, and the not-measured test in `test_breakdown.py`.

## Data location

Everything is under `eval/golden/` (git-ignored, which a test enforces) and pushed to `~/conversational_intelligence/eval-data` on the server with `make eval-sync`. Nothing of it is in git.

## Plan sheet

In `docs/Smriti_Project_Plan.xlsx` (Plan tab), 4.2.2 is renamed to the two sources, set to *In progress* with what is done and what remains, and its blocker is set to "Meeting clips need make golden-fetch with the owner's Smriti login". 4.2's details describe the correction flow and the Bengali "not measured" decision. Rows were edited in place, not inserted, so the phase formulas (`COUNTIF … =24`) stay right.

## Open

1. Run `make golden-fetch`, then `golden-clips` and `golden-draft` (part B).
2. Type and verify the references (about 1 hour per recording per 4.2's assumption; calls are 22–169 s).
3. Bengali: no recordings yet, so not measured.
