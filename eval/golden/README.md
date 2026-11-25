# Golden data (not in git)

The golden sets hold real meeting content: audio, reference transcripts, speaker
turns, and search questions with the lines that answer them. None of it is ever
committed. `.gitignore` ignores everything here except README files, the
`*.schema.json` files that describe the formats, and `CONVENTIONS.md` (how to
write a reference transcript).

The data is stored and backed up on Eko's server, in
`~/conversational_intelligence/eval-data` (mode 700), using the same SSH login as
`make llm-tunnel` (`LLM_SERVER_*` in `.env`):

```bash
make eval-sync        # copy newer files both ways (push, then pull)
make eval-sync-push   # this machine -> server
make eval-sync-pull   # server -> this machine (e.g. on a new laptop)
```

Nothing is ever deleted by a sync. If the same file changed on both sides, the
newer one wins. Run `make eval-sync` after correcting references or adding
samples.

| Folder | What | Format |
|---|---|---|
| `asr/<sample>/` | transcription + diarization samples | `asr/meta.schema.json`, and `eval/README.md` |
| `sources/<conversation id>/` | meetings copied from the Smriti server by `make golden-fetch` (tracks, current transcript), cut into clips | `eval/README.md`, "Golden clips" |
| `qa/` | search questions with the segments that answer them | `qa/question.schema.json` |
| `actions/meetings/` | the action points each meeting really contains | `actions/meeting.schema.json` |
| `actions/followups/` | what a later meeting says about an earlier action point | `actions/followup.schema.json` |
| `selected.txt` | meetings to draft golden packs for (one conversation id per line) | `make golden-pack` |
| `pack/<id>/` | drafts to correct (transcript, summary, action points, 6 questions), each with a README | `make golden-pack` |
