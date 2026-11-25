## Context
I'm building Smriti, Eko's Conversation Intelligence & Organizational Memory Platform. It is live on Eko's own server and currently uses Sarvam's paid API for meeting transcription.

Eko's mission is "Distribution as a Service" through community micro-entrepreneurs, and the company policy is: use open source across our apps, with zero inclination toward paid APIs/software — but no compromise on quality. So I want to replace Sarvam with a fully self-hosted, open-source speech-to-text pipeline that matches or beats Sarvam on our meetings.

Our meetings: Hindi, Hinglish (heavy Hindi–English code-mixing), some Bengali and Indian English. Mix of online calls and in-room recordings, 2+ speakers, often overlapping. Audio must stay on Eko's servers (DPDP Act / RBI compliance).

## Evidence gathered so far
1. Indic-Transcribe-core (Bodhan AI + AI4Bharat) — https://huggingface.co/bodhan-ai/indic-transcribe-core
   - 27 Indian languages incl. Hindi, Bengali, Indian English.
   - On the "Voice of India" benchmark (published by Bodhan): 8.7% average WER vs Sarvam Saaras V3's 10.7%. The "flex" variant is ~11.3% but adds native / mixed-script / romanized output modes.
   - LIMITATION: trained for single-speaker audio only; needs diarization upstream.
   - License: Indic Open Model License v1.0 — free self-hosting incl. commercial and fine-tuning, attribution required, share-alike for derivatives, and WRITTEN APPROVAL NEEDED to host it as a service for other companies.

2. Tara (Trelis Research) — https://huggingface.co/Trelis/tara
   - Apache 2.0. Whisper-large-v3 based, Hindi + Hinglish only (no Bengali).
   - Trelis benchmark: Vistaar Hindi mean 12.06 WER vs Sarvam 12.32; on conversational code-switch (CoSHE) Sarvam is better (11.25 vs 14.41).
   - Has a <|mixedcode|> mode: Hindi in Devanagari, English words in Latin script.

3. Tiron (Trelis Research) — https://huggingface.co/Trelis/tiron , harness: https://github.com/TrelisResearch/tiron
   - Apache 2.0. Whisper-large-v3 based multi-speaker meeting model; outputs text with stable SPEAKER_XX labels.
   - Trained/benchmarked on English meetings only.
   - MY OWN TEST on an 82-second Hinglish call (258 words, 2 speakers):
     - Speaker attribution: essentially perfect (speaker-attributed WER ≈ plain WER; only missed one opening "Hello"), including an overlap.
     - Transcription: 31% raw WER; 28.7% after removing a junk "ौ" character inserted at the start of every segment after the first 30s chunk; 23.6% if Devanagari-written English words (संडे=Sunday, कॉल=call, मंदे=Monday) are counted correct.
     - Issues: English words switch to Devanagari after the first chunk; mishearings of names (आशुतोष → आशोतोर) and words (बारिश → बाडी, थाना → ठाना).
   - Conclusion: great at WHO spoke WHEN, weak at WHAT was said in Hindi.

4. pyannote — open-source diarization, fallback if Tiron struggles on in-room audio.

## Recommended architecture
Combine models, each doing what it is best at:

1. Diarization: run Tiron on the full meeting, keep ONLY its speaker segments + timestamps, discard its text. (Fallback: pyannote.)
2. Segmenting: cut audio into per-speaker turns (≤30s pieces, split at pauses).
3. Transcription: transcribe each turn with Indic-Transcribe-core (primary, all languages). For Hindi/Hinglish, also evaluate Tara and keep whichever wins on our eval set. Pass the language explicitly where known (Indic-Transcribe's built-in language ID is weak for Hindi).
4. Post-processing with an LLM + Eko glossary: fix names (DCs, staff), Eko terms (CSP, police verification, circle head, product names), and normalize English words to Latin script so search works (e.g., "Monday", not "मंदे"). Strip junk characters. Prefer a self-hosted open-source LLM here, in line with the policy.
5. Speaker naming: map SPEAKER_XX to real people using the meeting platform's participant data for online meetings, and consented voice-embedding enrollment for in-room meetings (voiceprints are personal data under DPDP: needs explicit consent and secure storage).

## Why open source can beat Sarvam here
Fine-tuning: every transcript corrected in Smriti becomes training data. A few hours of corrected Eko audio fine-tuned into Indic-Transcribe or Tara should improve accuracy on our names, vocabulary and accents — something a paid API can't offer.

## Constraints
- Self-hosted on Eko's server with one GPU (16–24 GB). No audio leaves our infrastructure.
- Keep Sarvam running until the open pipeline proves itself; switch only when it matches Sarvam on our own eval set.
- Flag the Indic-Transcribe license condition for legal review if Smriti or its transcription is ever offered as a service to other companies.
- Follow our existing security model: least privilege, maker-checker, secrets in a secrets store / env vars (never in code).

## What I want from you
1. Review this plan and point out any gaps or risks.
2. First build an evaluation harness: a folder of 20–30 real Eko clips (Hindi, Hinglish, Bengali, online + in-room) with hand-corrected reference transcripts. Score each system (Sarvam, Indic-Transcribe-core, Tara, Tiron-for-diarization) on: WER and CER after light normalization (Unicode NFC, lowercase, punctuation removed), a script-equivalent variant (English words written in Devanagari count as correct), and speaker-attributed WER. Report per language and per recording type.
3. Then implement the pipeline as a module that can replace the current Sarvam call in Smriti behind a config flag, so we can A/B test both.