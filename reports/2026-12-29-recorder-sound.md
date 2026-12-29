# The recorder's sound settings (10.77), 29-Dec-2026

**Current settings** (in-room, browser): echo cancellation off, noise suppression off, automatic gain on; no sample rate or bitrate requested. Chromium then records 48 kHz mono Opus at 128 kbps. The 28/12 file agrees: 62.2 MB for 64.4 minutes = 129 kbps.

**Test.** One simulated 5-minute room (5 people, each quieter than the one before, constant noise) was played into the microphone of a real Chromium and recorded four times with the recorder's own code path. Then the current separation and the voiceprint method (10.75) ran on each file.

| Setting | Rate, kbps | Loudest / quietest voice above noise | Wrong, current method | Wrong, with voiceprints |
|---|---|---|---|---|
| Original sound | - | 26 / 10 dB | 13.1% | 6.4% |
| **Now** (gain on) | 48 kHz mono, 129 | 26 / 11 dB | 13.0% | 7.3% |
| Gain off | 44.1 kHz stereo, 129 | 26 / 11 dB | 15.6% | 7.7% |
| Gain off, 256 kbps | 44.1 kHz stereo, 257 | 26 / 11 dB | 11.3% | 6.5% |
| Browser defaults (suppression, echo cancellation and gain on) | 48 kHz mono, 129 | 43 / 29 dB | 19.7% | 14.7% |

- The three settings without suppression sound the same: gain only raises everything by about 3.4 dB, voices and noise alike. Their 11-16% is chance (two of them hold practically the same sound), so nothing here is a reason to change.
- Noise suppression makes voices stand out more but separates worse: the quietest person was lost almost completely (0-6% right). It stays off.
- 256 kbps doubles the upload and changes nothing measurable.

**Limits.** One simulated room, one run per setting. The sound was played in behind the operating system, so what Windows, a laptop's microphone array or a Bluetooth headset do before the browser is not covered. That is where the dull sound of 28/12 is likely to come from: its labelled speech has only 0.1-0.6% of its energy above 3.4 kHz. The answer key's sound check now also reports up to which frequency speech reaches (`speech_up_to_hz`).

**Decision:** settings unchanged.
