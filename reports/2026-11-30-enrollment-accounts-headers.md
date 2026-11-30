# Free-speech enrollment, colleague accounts, security headers, av, 4.16, one more shrink

Date: 2026-11-30 · Tasks: 10.12 (item 1), 17.8 (item 2, new), 17.7 (item 5, new), 4.16 (item 4), 4.13 (item 6); item 3 (av) has no plan task. Everything on premises: no audio, voiceprint or password left Eko's machines.

| # | Item | Result |
|---|---|---|
| 1 | Enrollment by free speech | **Done.** On-screen prompt (exact wording you gave), live timer and speech meter, save allowed only after 30 s of detected speech (target 40 s), checked again on the server. Optional second recording on another device. |
| 2 | Colleague accounts | **Did not exist; built.** Before: an admin could create one account at a time by typing a temporary password. Now: one or many (names and e-mails), each with a one-time set-password link. Enrollment confirmed: only the signed-in person, only for themselves. |
| 3 | av 18.1.0 → 18.1.1 | **Done.** Full suite green. |
| 4 | Close 4.16 | **Done:** covered by 10.11–10.15. |
| 5 | 17.7 security headers and HSTS | **Done.** eko-deploy verification: both checks now pass (r0011). |
| 6 | 4.13 encoder feed-forward int8 | **Still loops; stopped and recorded.** Memory dropped (5.4 → 4.4 GB), but word repeats rose 6× on core. |

## 1. Voice enrollment by free speech (10.12)

- **Prompt** (shown while recording, in place of the reading paragraphs): "Tell us your name, your team, what you do and what you're working on these days, in your normal voice and whatever mix of Hindi and English you'd use in a meeting. Don't mention phone numbers, account numbers or anything private."
- **Live timer and speech meter** in the browser: elapsed seconds, "hearing you" while the person speaks, and a bar showing "Speech heard: N s of at least 30 s (aim for 40 s)". The meter's noise floor adapts, so a fan or hum does not count. "Use this recording" stays disabled until 30 s of speech. Recording stops by itself at 120 s (`VOICE_ENROLL_MAX_SECONDS`).
- **The server checks again** (the browser meter only guides the person): the worker runs the Silero voice activity detector that ships with faster-whisper (already a worker dependency, on premises), counts only speech, and makes the voiceprint from the speech alone (silences and noise removed). Under 30 s it fails with "we heard about N s of speech; at least 30 s are needed…", and the recording is still deleted.
- **Optional second recording on another device:** after enrolling, the page offers "Record on this device" with a short explanation (a phone, or the laptop in a meeting room). It is averaged into the voiceprint, weighted by seconds of speech. At most `VOICE_MAX_RECORDINGS` (2). Recording again replaces the voiceprint (back to 1 recording). The status shows "From 2 recordings (different devices), N s of speech".
- Settings: `VOICE_ENROLL_MIN_SPEECH_SECONDS` (30), `VOICE_ENROLL_TARGET_SPEECH_SECONDS` (40), `VOICE_MAX_RECORDINGS` (2); `VOICE_ENROLL_MIN_SECONDS` is gone. Migration 0039: `voice_enrollments.kind` (replace / add) and `voice_profiles.recordings`. Checked up, down and up on a scratch database.
- The consent text is unchanged (still the draft marked [decide] for compliance), so its version is unchanged.

## 2. Colleague accounts (new task 17.8)

**What existed:** `POST /admin/users`, one account at a time, with a temporary password the admin typed and then had to pass on. No bulk creation, no e-mail, no link.

**Built:**
- **One person:** People → *Add person*: name, e-mail, optional username (default: the part of the e-mail before @), role. Smriti creates the account with no password and shows a one-time link once, with a Copy button.
- **Many people:** People → *Add several*: paste "name, e-mail" lines (from a spreadsheet works too). Each row is created on its own. A row that fails (e-mail already used, not an e-mail, listed twice) is reported and the rest are created. The results show each link, plus "Copy all links".
- **The link:** `https://indev.eko.in/smriti/set-password#token=…`. The token is in the URL fragment, which browsers send neither to the server nor in a Referer header, and the page removes it from the address bar at once. Only its SHA-256 is stored. It works once, expires after `PASSWORD_SETUP_LINK_HOURS` (72), and a newer link for the same person stops older ones. The person sees their name and username, chooses a password (12 characters minimum, typed twice), then signs in normally. Setting the password ends their other sessions. The same "Password reset link" button covers forgotten passwords.
- **Nobody types or sends a password:** admins pass the link through Teams or e-mail themselves (Smriti sends no e-mail yet). The People page has no password field any more. The old API endpoint stays for scripts.
- **Sign-in by username or e-mail** (any case).
- Status on the People page: Active / *Invited: password not set* / Deactivated.
- Audited: the invite (username, role, "e-mail: set", bulk or not, expiry; never the token or the address), each new link, every refused link (as denied), the password being set (never the password).
- Also fixed: the role picker said "Admin: sees every meeting". Admins see no meeting content by default, so it now says so.
- Migration 0038: `users.email` (unique ignoring case) and `password_setup_links`. Checked up, down and up on a scratch database.

**Enrollment is only for the signed-in person, for themselves (confirmed and now tested):** every voice endpoint is under `/me/voice` and takes the account from the session; no voice route takes anyone's id (checked over every route of the API); a `user_id` field added to the form is ignored (the enrollment is the caller's); signed out gets 401; there is no admin voice endpoint. Test: `test_enrollment_only_ever_enrolls_the_signed_in_person`.

## 3. av 18.1.1

`uv.lock`: av 18.1.0 (withdrawn: memory corruption with custom channel layouts) → 18.1.1 for Python 3.11. The Python ≥ 3.12 entry stays at 19.0.2. Full suite: 884 passed, 1 skipped (the torch-only shrink test).

## 4. 4.16 closed

Plan: Done on 30-Nov, "covered by 10.11–10.15 (attendees, opt-in voiceprints, suggestions confirmed by a person, speaker editor, eval)".

## 5. Security headers and HSTS (new task 17.7)

Every response from the app now carries:
- `Strict-Transport-Security: max-age=31536000` (`SECURITY_HSTS_SECONDS`; 0 switches it off). No includeSubDomains or preload.
- `X-Content-Type-Options: nosniff` and `X-Frame-Options: DENY`.
- `Referrer-Policy: no-referrer`.
- `Permissions-Policy`: the microphone for this site only; camera, location and the rest off.
- `Cross-Origin-Opener-Policy: same-origin`.
- `Content-Security-Policy`:
  - **Web pages:** only our own scripts, styles, fonts and API. The one inline script (it sets the theme before the first paint) is allowed by its SHA-256, read from the built `index.html` at startup, so a rebuild needs no code change.
  - **API answers:** `default-src 'none'`.
  - **API docs** (`/docs`): left without a policy (Swagger loads from a CDN).

I checked the real web build in a browser behind these headers: the theme and fonts load, there were no CSP violations, and sign-in works.

eko-deploy verification before (r0010): `security-headers` FAIL (x-content-type-options, x-frame-options, referrer-policy), `hsts` FAIL. After: `security-headers` PASS and `hsts` PASS. The whole verification is 20 pass, 0 fail, 2 skipped (r0011, re-run after deploy). I also loaded the live sign-in, set-password and My voice pages in a browser: no console errors.

## 6. Shrinking Indic-Transcribe, one more try (4.13)

What was tried (low effort, as asked):
- `CANDIDATE_QUANTIZATION=int8_encoder_ff`: int8 (dynamic) only for the encoder's feed-forward layers, the conformer's `feed_forward1/2`: 128 linear layers over 32 encoder layers. Attention, convolution and the whole decoder stay float32.
- The shrunk model is saved once (`CANDIDATE_MODEL_DIR/shrunk/<model>/encoder_ff_int8.pt`, 3.3 GB) and later runs load it directly, so the float32 feed-forward weights are never in memory.
- Drafts are suffixed `_ff_int8`.
- `candidate-agreement` now also counts immediate word repeats and words.
- Same host, threads and calls as on 27-Nov.

| | float32 | int8 (all linear, 27-Nov) | **ff int8 (today)** |
|---|---:|---:|---:|
| Core: pipeline peak (diarize, unload, transcribe; 3 calls) | 5.4 GB | 6.8 GB | **4.4 GB** |
| Core: recognizer load | 6 s | 22 s | **11 s** (from the saved file) |
| Core: RTF, pieces, 8 threads, 20 calls | 0.38 | 0.28 | **0.34** |
| Core: WER vs float32 (20 calls) | — | 0.80 | **0.62** |
| Core: word repeats (20 calls) | 64 | 807 | **372** |
| Core: words (20 calls) | 4,765 | 4,574 | **3,781** |
| Flex: WER vs float32 (first 6 calls) | — | 1.48 (20 calls) | **1.12** |
| Flex: repeats (first 6 calls) | 295 | — | **1,179** |

**Conclusion:**
- Loading the shrunk model directly works. It saves memory: about 1 GB below float32, the first shrink that lowers the peak at all.
- The model still loops: core repeats rose almost 6×, and it also drops about a fifth of the words. Flex is worse.
- As instructed, I **stopped here**: flex's remaining drafts, its memory and its speed runs were cancelled, leaving the shared host free.
- **float32 at 8 threads stays the CPU baseline.**
- What is left on the list is per-channel or calibrated int8, or a GPU.

## Checks

| Merge | Python tests | Web tests |
|---|---|---|
| av 18.1.1 | 884 passed, 1 skipped | 119 passed |
| 17.7 security headers | 889 passed, 1 skipped | 119 passed |
| 17.8 accounts | 889 passed, 7 skipped (*) | 125 passed |
| 10.12 free speech | 897 passed, 1 skipped | 131 passed |
| 4.13 ff int8 | 898 passed, 2 skipped (torch-only) | 131 passed |

Every merge passed `make lint`, `make test-integration`, `make web-test` and `make web-build` through the stop-on-failure gate script.

(*) The accounts branch was gated in a git worktree without the git-ignored LLM tokenizer file, so the 6 tokenizer tests in `test_context_units.py` skipped there. The next gates had the file and ran them.

**One mistake, corrected before anything was pushed:** I merged the accounts branch locally while its gate had failed. Three web tests still looked for the old "Username" label. My background wrapper printed exit 0 instead of the gate's exit 1. I reset local `main`, fixed the tests, re-ran the full gate (green) and merged again. Gates now run with no wrapper command, so the reported exit code is the gate's.

New tests:
- `backend/tests/test_security_headers.py`
- `backend/tests/integration/test_account_invites.py`: link once / expiry / replacement / deactivated, bulk rows, validation, no token or password in the audit log, enrollment only for oneself
- second-recording and prompt tests in `test_speaker_id.py`
- `test_voiceprint.py`: the detector hears no speech in silence or a steady tone
- `web/src/lib/speech.test.ts`
- `VoicePage.test.tsx`: rewritten; speech counted, 30 s gate, silence does not count, second device
- `AdminUsersPage.test.tsx`, `SetPasswordPage.test.tsx`
- `test_candidates_eval.py`: ff suffix, repeat counts, ff-only quantization (torch only)

Visual check:
- People (with the link dialog), set-password and My voice (while recording)
- light and dark, at 1440 px and 390 px
- no console errors, no sideways scrolling

## Plan and tracker

- **New rows** 17.7 and 17.8 under phase 17, both Done on 30-Nov. Every reference below them shifted by two: phase roll-ups, days-left formulas, the Overview links, status validation, conditional formats and the filter. Phase 17's roll-up now covers 8 tasks.
- **4.16:** Done.
- **10.12:** details now describe free speech; stays In Progress until compliance approves the consent text.
- **4.13:** notes record the ff-int8 result; stays In Progress (verified references still needed for any accuracy score).
- `make tracker`; `make tracker-check`: passed (231 rows). Its 9 warnings are planned dates that have passed on phase-0 tasks this work did not touch.
- **Manual section 5 checklist** on 17.7, 17.8, 4.16, 10.12 and 4.13: project name, P0, status with both dates, named blocker or "None", Friday Win, Reviewer N/A, Review Result empty. All passed.
- The tracker was updated in one commit with this report, not in each feature's commit. The tracker is a binary file, and updating it on four branches merged one after another would have meant conflicts.

## Deploy

Items 1–5 are deployed as **r0011** (main at the 10.12 merge), live at https://indev.eko.in/smriti/. Result: `DEPLOY_OK_VERIFIED`. Migrations 0038 and 0039 ran on start. Health is OK.

- Post-deploy verification: 20 pass, 0 fail.
- During the deploy's own run, 2 server-level items were reported, both left to IT:
  - network isolation: SSH reachable from the project network, a host firewall matter
  - image scan: no scanner configured
- The 4.13 change is evaluation code only (the deployed app does not use it). It merged after this deploy and needs no redeploy.
- No new secret. New settings all have defaults: `SECURITY_HSTS_SECONDS`, `PASSWORD_SETUP_LINK_HOURS`, `VOICE_ENROLL_MIN_SPEECH_SECONDS`, `VOICE_ENROLL_TARGET_SPEECH_SECONDS`, `VOICE_MAX_RECORDINGS`. `.env.example` is updated.

## Open

- Compliance: approve the voice consent text [decide] (10.12).
- The match threshold (0.5, [decide]): set from the dashboard once confirmations accumulate.
- Accounts: Smriti sends no e-mail, so an admin passes each link on. E-mail or Teams delivery would come with phase 18.
- 4.13: verified references (4.2) before any accuracy score; per-channel or calibrated int8 only if CPU-only serving matters.
