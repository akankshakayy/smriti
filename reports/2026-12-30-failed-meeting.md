# A meeting of 29-Dec failed to transcribe (10.78), 30-Dec-2026

Times are IST.

**Recording.** Complete and safe: 61.3 MB, 63.4 minutes, 380 parts, no gap and no damaged packet when decoded from start to end. Nothing was deleted or overwritten.

**What failed.** Transcription, at its first step (finding who speaks when), about 5 minutes in, before any words were recognized.

| Run | Attempt | Started | Stopped |
|---|---|---|---|
| 1 | 1 | 29-Dec 21:36 | 21:41:44 |
| 1 | 2 | 29-Dec 21:43 | 21:49:13 |
| 2 | 1 | 29-Dec 22:29 | 22:35:34 |
| 2 | 2 | 29-Dec 22:37 | 22:43:06 |
| 3 | 1 | 30-Dec 11:00 | 11:06:37 |

Message each time: `ComputeEmbeddings: This segment is too short, which should not happen since we have already filtered short segments`, then the program ended (code 255).

**Why.** On some audio the speaker separation library (sherpa-onnx) ends its own program instead of reporting an error, and that program was the whole transcription worker. Since 29-Dec 15:05 finished recordings are separated in many short windows (10.73), so the library meets many more places where this can happen. Not the cause: server restarts, disk, memory, the pyannote runs (the last ended 19:21) and the LLM step. The exact sound that triggers it was not reproduced on public voices.

**Why no retry overnight.** Each run may be tried twice; both tries hit the same spot, and a run that used up its tries is not started again by itself.

**Why no alert.** The worker was back within about a minute each time, and the "worker is down" notice needs two minutes of silence. A meeting that failed for good told nobody; its page showed only a technical message.

**Fixed.**
- The library runs in a small process of its own. If it ends, that window is tried with silence after it, then in halves, then as plain speech. Same results as before on public voices (26 of 26 turns). On the transcription worker since 30-Dec 11:10:50.
- A meeting that fails for good sends a notice to its owner and the admins; its page says why in plain words and that the recording is safe.
- Test jobs start only when no meeting is being transcribed or separated, on this machine or the R730, and one running in the app's worker stops when a meeting needs it.
