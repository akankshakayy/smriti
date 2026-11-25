# Transcription fallback (4.11) and long tracks on the server

**Date:** 2026-11-24/25 · **Branches:** `feat/asr-fallback` (merged, deployed as r0004), `fix/asr-long-audio-memory` (this report's fix).

**Checks:** before each merge, lint, the Python suite (708 tests on the fix branch), web tests and the web build passed (stop-on-failure script).

## 1. What 4.11 added (`feat/asr-fallback`)

- **Provider chain** `ASR_PROVIDERS="sarvam,faster_whisper"` (`asr.build_chain`): each provider is tried in order.
  - Sarvam raises `ProviderUnavailable` and Whisper takes over when:
    - **credits are exhausted** (402 `insufficient_quota_error`, 429 `seat_budget_exhausted_error`): at once;
    - **rate limits persist** (429) after `SARVAM_RATE_LIMIT_RETRIES` (5) backoff retries;
    - there's an **outage** (5xx, network, a stuck job) longer than `SARVAM_FALLBACK_AFTER_SECONDS` (600 s).
  - A meeting **not in `CLOUD_ALLOWED_RECORDINGS`** skips Sarvam (rule 1) and goes straight to Whisper, which runs on premises. No alert for this.
  - A **rejected key** (403) never falls back. The job fails and admins get an `asr_auth_failed` notification.
  - A provider that can't be set up (e.g. no key) counts as `not_configured`, and the next one takes over.
- **Provenance:** every transcript version stores `fallback_reason` (migration 0034; diarized and corrected versions inherit it). The raw output lists every attempt. A real fallback notifies admins (`asr_fallback`), and the meeting page says "Transcribed with fallback (Whisper)" with the reason.
- **Credit meter** (`asr_usage.py`, table `provider_usage_days`, deliberately not linked to meetings): Sarvam's billed audio seconds per IST day, against `SARVAM_MONTHLY_BUDGET_HOURS` (10 on the server). Admins get one notification per month at 80% and one at 100%. It appears on the Status page.
- **Re-transcribe with Sarvam:** `POST /conversations/{id}/retranscribe` (owner or admin), `POST /admin/retranscribe` (bulk), `GET /admin/fallback-meetings`. Each adds a new raw version and the later stages rerun on it. Only for meetings allowed for the cloud.
- **Image:** faster-whisper `small` int8 is baked in, with `HF_HUB_OFFLINE=1` and 2 CPU threads.
- **Tests:** `test_sarvam_fallback.py`, `test_transcribe_fallback.py`, `test_retranscribe.py`, `FallbackBanner.test.tsx`, Status page.

## 2. What went wrong on the server

After r0004, someone recorded an **85-minute meeting** in the browser (509 chunks, mic only). The upload and finalize worked. The meeting isn't in `CLOUD_ALLOWED_RECORDINGS`, so it went straight to Whisper, as designed. All three attempts were then **killed by the kernel (exit -9, out of memory)** about 40 s in, right after the VAD step. The job gave up after attempt 3. Nothing was lost: the track is stored, immutable, and can be retried.

**Cause:** faster-whisper keeps the whole decoded waveform, a second copy of the speech, and the **whole log-mel spectrogram** in memory before it decodes anything. I measured this on the laptop on an 85-minute track with the same model (`small`, int8):

| Path | Peak memory |
|---|---|
| Before: whole track at once | **3,976 MB** before the first segment, about 2× the container's 2 GB limit |
| After: 10-minute pieces | **1,541 MB** for a full 577 s piece (4 threads); 1,258–1,304 MB at 2 threads for 120, 300 or 600 s pieces |

The remaining ~1.3 GB is a fixed cost: model, VAD model and decoder buffers. It doesn't grow with the meeting's length.

The Dockerfile says `medium` and `large-v3-turbo` were "killed for memory" in the earlier benchmark on this server. That benchmark probably hit this same whole-track problem rather than a pure model-size limit. With pieces, a larger model might fit; that's worth re-measuring (see Open).

## 3. The fix (`fix/asr-long-audio-memory`)

- `asr.decode_stream`: decodes the track as it is read, as mono int16 at 16 kHz. Damaged frames are skipped, as faster-whisper does.
- `asr.split_stream`: cuts the stream into pieces of about **`ASR_PIECE_SECONDS`** (600, new setting; 0 = whole track). Each cut falls at the **quietest 100 ms within the last 30 s** before the target length, so words are rarely split. The search never goes into the first half of a piece. At most one piece and one chunk are held in memory.
- `FasterWhisperTranscriber.transcribe`: runs Whisper on each piece with the same options and shifts segment and word timings back to the track's clock. The track's language is the one detected over the most audio, and its duration is the sum of the pieces.
- **Trade-off:** decoder context (`condition_on_previous_text`, off by default) doesn't carry across a piece boundary, about once every 10 minutes. The cut is in silence.
- **Tests (`worker/tests/test_asr.py`):**
  - a cut lands in the quiet moment, not at the target;
  - nothing is lost or repeated and offsets are continuous;
  - piece length 0 keeps the whole track;
  - streaming decode resamples to 16 kHz;
  - a 50 s track at 20 s pieces gives three model calls, with timings on the track clock, word timings shifted with their segment, the right duration, and the majority language.
  The existing settings test now feeds a real (synthetic) WAV.
- `.env.example`, CLAUDE.md updated.

## Open

1. **Deploy the fix, then press Retry** on the failed meeting's transcription (owner). It will take a while on 2 CPU threads (`small` int8, CPU).
2. **Memory margin:** the job process at ~1.3–1.5 GB plus the app at ~240 MB is under the 2 GB limit, but without much room. Watch the first long meeting on the Status page. The app could go up to the 4 GB quota if needed (eko-deploy currently uses 2.8 GB of it).
3. **Re-measure larger models** (`medium`, `large-v3-turbo`) with pieces on the server. Better Hinglish accuracy for meetings that aren't allowed for the cloud.
4. Minor: if Sarvam transcribes one track and then fails on the next, the first track's billed seconds aren't counted in the meter.
