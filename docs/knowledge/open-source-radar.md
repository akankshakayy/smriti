# Open-source radar

Projects relevant to Smriti, checked against licence, self-hosting, maintenance,
security and data handling (smriti-continuous-improvement skill, loop 3). Sources are
the projects' own pages; re-check Adopt and Trial entries every quarter.

| Project | Area | Licence | Self-hostable | Scale evidence | Status | Last checked |
|---|---|---|---|---|---|---|
| pyca `cryptography` | Encryption at rest (voiceprints, 10.12) | Apache-2.0 OR BSD-3-Clause | Yes (wheels bundle OpenSSL; no network) | De-facto standard Python crypto library (pip, cloud SDKs depend on it) | Adopt | 2026-11-27 |
| onnxruntime | CPU inference (evaluation only, 4.13) | MIT | Yes | Microsoft; widely deployed | Trial | 2026-11-27 |
| AI4Bharat IndicConformer 600M multilingual | Speech recognition (4.13) | MIT (gated: accept conditions on Hugging Face) | Yes (ONNX graphs, CPU) | AI4Bharat / IIT Madras, Bhashini ecosystem | Trial | 2026-11-27 |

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
