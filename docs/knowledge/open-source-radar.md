# Open-source radar

Projects relevant to Smriti, checked against licence, self-hosting, maintenance,
security and data handling (smriti-continuous-improvement skill, loop 3). Sources are
the projects' own pages; re-check Adopt and Trial entries every quarter.

| Project | Area | Licence | Self-hostable | Scale evidence | Status | Last checked |
|---|---|---|---|---|---|---|
| pyca `cryptography` | Encryption at rest (voiceprints, 10.12) | Apache-2.0 OR BSD-3-Clause | Yes (wheels bundle OpenSSL; no network) | De-facto standard Python crypto library (pip, cloud SDKs depend on it) | Adopt | 2026-11-27 |
| onnxruntime | CPU inference (evaluation only, 4.13) | MIT | Yes | Microsoft; widely deployed | Trial | 2026-11-27 |
| AI4Bharat IndicConformer 600M multilingual | Speech recognition (4.13) | MIT (gated: accept conditions on Hugging Face) | Yes (ONNX graphs, CPU) | AI4Bharat / IIT Madras, Bhashini ecosystem | Trial | 2026-11-27 |
| gpt-oss-20b (OpenAI, open weights) | Summary LLM on premises (bake-off 0.2.4) | Apache-2.0 (+ OpenAI usage policy) | Yes (Ollama `gpt-oss:20b`, MXFP4, CPU) | Widely served (Ollama, vLLM, llama.cpp) | Trial | 2026-12-09 |
| Sarvam-30B (Sarvam AI) | Summary LLM on premises, Indic-first (bake-off 0.2.4) | Apache-2.0 | Yes (official GGUF, llama.cpp, CPU) | Sarvam AI; MoE, 2.4B active | Trial | 2026-12-09 |
| llama.cpp (`llama-server`) | OpenAI-compatible LLM server on CPU (bake-off 0.2.4) | MIT | Yes (built from source on the R730) | ggml-org; the engine under Ollama | Trial | 2026-12-09 |

## pyca cryptography
- Fit: AES-256-GCM for voiceprints and enrollment audio at rest (`speaker_id/crypto.py`).
- Licence: Apache-2.0 OR BSD-3-Clause (PyPI, https://pypi.org/project/cryptography/).
- Version checked: 50.0.2 (2026-09-30); cp311-abi3 manylinux x86_64 wheels; OpenSSL statically linked in binary wheels (https://cryptography.io/en/latest/security/).
- Security: private reporting via GitHub advisories, acknowledgement within 48 h, fixes on main and the latest release; advisories listed on osv.dev.
- Data handling: no service, no account; nothing found about telemetry on the pages read (not verified in source).
- Decision: Decisions tab, 2026-11-27.

## onnxruntime
- Fit: the int8 ONNX encoder experiment for Indic-Transcribe and IndicConformer's shipped graphs; evaluation environments only, not the deployed image.
- Licence: MIT (https://pypi.org/project/onnxruntime/); version 1.32.0 (2026-11-13) current, 1.20.1 pinned for IndicConformer as its model card asks.

## AI4Bharat IndicConformer (multilingual, 600M)
- Fit: a smaller on-prem recognizer than Indic-Transcribe (1B) to compare on the golden calls.
- Licence: MIT; the repository is gated (the Hugging Face account must accept its conditions).
- Languages: 22 Indian languages incl. Hindi and Bengali; English is not one of them.
- Status: Trial (4.13), pinned at revision 2a77d305038d.

## gpt-oss-20b
- Fit: candidate on-prem summary model (the production prompts unchanged) in the bake-off against Claude (0.2.4).
- Licence: Apache-2.0, with OpenAI's gpt-oss usage policy (model card).
- Build: Ollama `gpt-oss:20b` (MXFP4, 20.9B parameters, 13.8 GB), served on the R730 by Ollama 0.40.13 as alias `smriti-bakeoff-gpt-oss-20b` (num_ctx 32768).
- CPU (2× Xeon E5-2650 v3, no GPU): cold load 237 s, runner 14.4 GB resident, about 5.5 tokens/s generation with Sarvam-30B loaded beside it. Reasons before answering (harmony format).
- Data handling: runs fully on the host, no network.

## Sarvam-30B
- Fit: candidate on-prem summary model trained for Indian languages (Hindi, Hinglish) (0.2.4).
- Licence: Apache-2.0 (model card, sarvamai/sarvam-30b at 2784c524a2f2).
- Build: official GGUF sarvamai/sarvam-30b-gguf at revision 54e15edbbcb1, Q4_K_M in 6 shards (19.6 GB, SHA-256 checked); architecture `bailingmoe2` (MoE, 2.4B active). Ollama cannot pull sharded GGUFs, so it runs under llama.cpp.
- CPU: load 174 s, about 30 GB resident with 3 slots × 32k context; about 9–10 tokens/s generation, about 36 tokens/s prompt reading. Writes a long reasoning trace (`reasoning_content`) before the answer: about 500 tokens even for a one-line reply.
- Data handling: runs fully on the host, no network.

## llama.cpp
- Fit: serves GGUF models Ollama cannot (sharded files) behind the same OpenAI-compatible API the gateway already uses (`LLM_PROVIDER=vllm`).
- Licence: MIT. Built from source on the R730 at release v1.1.1 (commit 1579b02545274244eb159d204218d8dfab37baf0), `GGML_NATIVE=ON`, no curl; bound to 127.0.0.1 only.

