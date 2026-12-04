# 10.28–10.32 Indic default, script views, matching, attendees, cloud from a date (03–04 Dec)

Requirements added 03-Dec. No meeting content in this report.

| Task | Branch | Merged |
|---|---|---|
| 10.28 Indic worker first for every new meeting, recognizer mix on Status | `fix/indic-default` | 03-Dec |
| 10.30 Voice matching for meetings without attendees | `feat/match-without-attendees` | 03-Dec |
| 10.31 Suggested attendees picked with a tap | `feat/attendee-suggestions` | 03-Dec |
| 10.32 Cloud allow-list from 2 Dec (development only) | `fix/cloud-allowed-from` | 03-Dec |
| 10.29 Transcript script views | `feat/script-views` | 04-Dec |

## 10.29 Transcript script views

- **Derived only.** `segment_scripts` holds each current line in Roman letters or as an
  English machine translation, made from the line's *redacted* text and stored with that
  text's SHA-256. A view older than the line (after a correction) is never shown: the line
  falls back to the original. Raw rows are untouched (rule 2). Migration 0049.
- **Roman is the default view.** The `romanize` stage (queued by `screen` and after line
  corrections) converts at once by rules, word by word: the organization's glossary/people
  spelling → the hand-checked English-in-Devanagari dictionary → an IndicXlit candidate
  found in the English word list (SCOWL, sizes 10–35) unless it is a common Hindi word →
  IndicXlit's first candidate → the rule romanizer.
- **IndicXlit on premises** (MIT, `ai4bharat-transliteration==1.1.3`) runs on the Indic
  worker host in its own Python 3.9 environment (`scripts/indic_worker_host.py xlit`). With
  `TRANSLITERATION_WORKER=true` a remote `transliterate` job sends the worker **the
  meeting's distinct words only** (no lines, no audio); its top-4 candidates rebuild the view.
- **English** only on request (`POST /conversations/{id}/translation`), an AI stage (kill
  switch and cloud allow-list apply), prompt `transcript.translate@1`, PII-scrubbed,
  labelled "Machine translation".
- **API:** `GET …/segments?script=roman|english` (same segment ids, so citations still
  land on the same lines), `GET …/scripts`, `PUT …/scripts/choice` (remembered per person
  and meeting). Search indexes the Roman and English text with each chunk, so Roman or
  English words find Devanagari lines. Summaries and Q&A still read the original
  redacted text.
- **Tests:** `backend/tests/test_roman_view.py`, `backend/tests/integration/test_script_views.py`,
  `worker/tests/test_xlit.py`, screening queues romanize (`test_pii.py`).
- **Not done:** the plan row says "measured on the 20 golden calls and 1/12/26". The golden
  data is not on this laptop and no eval suite for Roman spelling exists yet, so it was
  **not measured**. This is a follow-up: build a hand-checked Roman reference for a few
  calls, then score it.

## 10.28, 10.30–10.32 (merged 03-Dec)

- **10.28:** every new meeting (web recording, upload) uses the chain
  `indic_worker,faster_whisper`. Faster-whisper is used only when the worker is down or the
  meeting is not the operator organization's. The Status page and the `ASR MIX` start-up
  log count which recognizer each meeting of the last 14 days got.
- **10.30:** a meeting with no attendees besides its owner is matched against everyone
  enrolled and active in its organization, at the stricter
  `SPEAKER_MATCH_THRESHOLD_NO_ATTENDEES` (0.65, [decide]). The scope and threshold are in
  the audit and on each suggestion. Suggestions still need a person to confirm them.
- **10.31:** `GET /users/suggested` suggests people from my recent meetings (that I own or
  attended and can open, most shared first), then my workspaces' members. They are offered
  with one tap when a meeting starts and on the Attendees card.
- **10.32:** `CLOUD_ALLOWED_FROM` (development only, operator organization only) lets
  meetings created at or after an approved time use Claude and Sarvam. It is set to
  2026-12-02 00:00 IST, as the project lead chose.

## Checks

The branch was merged after `make lint`, `make test-integration`, `make web-test` and
`make web-build` all passed, run through the stop-on-first-failure gate. The migration
goes up and down cleanly on a scratch database.
Tracker: rows 10.28–10.32 pass the manual's section 5 checklist (status Done, both dates,
Friday Win, named blocker "None", reviewer N/A until one is named), and `make tracker-check`
passes.
