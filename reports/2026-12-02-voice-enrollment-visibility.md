# 10.16 Voice enrollment visibility (02-Dec)

> **Status: built and tested, not merged, not deployed.** As decided on 02-Dec, this is
> built **on top of the organizations branch** (22.1/22.2) so that "admins of the
> person's organization only" is real, and nothing is deployed until you confirm
> 22.1/22.2. Branch `feat/voice-enrollment-visibility` (from
> `feat/organizations-18.1-18.2`). This stacks one feature branch on another, which
> the git workflow normally avoids; it was your choice, and both merge together.

Request: "Voice enrollment visibility (task 10.12 follow-up). Do only this." Four items,
tests, plan and tracker, report, push, deploy. New plan task **10.16** under phase 10.

## 1. Quality checks at enrollment

The worker (`enroll_voice`) now measures each recording before making a voiceprint
(`smriti_worker.voiceprint.measure` / `judge`), on premises, numbers only:

| Check | How | Fails as | Setting (default) |
|---|---|---|---|
| Speech seconds | Silero voice activity detector (as before) | "Too short" | `VOICE_ENROLL_MIN_SPEECH_SECONDS` (30) |
| Loudness | RMS of the detected speech, dBFS | "Too quiet" | `VOICE_QUALITY_MIN_LEVEL_DBFS` (-40) |
| Clipping | share of speech samples at full scale | "Too loud" (distorted) | `VOICE_QUALITY_MAX_CLIPPING` (0.01) |
| Background noise | speech level minus the median power of the 50 ms frames *outside* the speech | "Too noisy" | `VOICE_QUALITY_MIN_SNR_DB` (15) |

- The first failing check decides; the person sees **"Accepted"** or the reason with
  what to do ("Too noisy: there was a lot of background sound. Record again somewhere
  quieter."). With no pauses at all the noise is not measured (no false "too noisy").
- Stored on the enrollment: `quality` (accepted / too_short / too_quiet / too_loud /
  too_noisy / unreadable) and `quality_metrics` (speech seconds, level, clipping,
  noise, signal-to-noise). No audio.
- **Playback before saving**: the page already played the clip back; it now says so
  ("Listen to your recording before saving it (it stays on this device until you
  save)") and keeps one playback address per clip (it used to create a new one on
  every render). After the voiceprint is made the recording is deleted, as before;
  a failed recording is deleted too.
- Thresholds are first guesses on synthetic audio: confirm them on real enrollments
  (the numbers are kept per enrollment, so this is easy to check).

## 2. Admin "Voice enrollment" page

`/admin/voice-enrollment` (sidebar "Voice enrollment"), `GET /admin/voice-enrollment`:

- **Only the admin's organization** (active users); a member gets 403, Acme's admin
  sees only Acme's people.
- **Enrolled** table: person, status, enrolled on, number of devices (recordings),
  quality of the last recording, last updated.
- **Not enrolled** list: not enrolled / needs re-recording / **deleted by the person**
  / processing, last recording's quality, last updated, last reminded, and a
  **Remind** button (`POST /admin/voice-enrollment/{user_id}/remind`): an in-app
  notification "… invites you to enroll your voice (optional)".
- Reminders: at most once a day per person; never to someone enrolled or processing;
  **not to someone who deleted their voiceprint** ("their choice": re-asking someone
  who opted out felt like pressure; easy to change if you want them remindable).
  Another organization's user answers 404.
- "Deleted by the person" needs a record that outlives the deleted voiceprint:
  `voice_enrollment_events` (migration 0042: enrolled, re_recorded, device_added,
  needs_re_recording, deleted, reminded; no audio, no voiceprint; organization filled
  by the database guard from the user).
- Every read and reminder is audited.

**Never any audio or voiceprint**: `test_no_endpoint_returns_audio_or_a_voiceprint`
calls **every GET endpoint** in the OpenAPI document, as the enrolled person and as an
admin (with the person's id in every path parameter), and checks no response is audio
and none contains the encrypted voiceprint (base64 or hex), the vector's values or the
recording's bytes; it also checks the response schemas and every notification payload,
and that no recording is left in Storage. Checked to fail when `/me/voice` is made to
leak the voiceprint.

## 3. Admin notifications

- `voice_enrollment`: one in-app notification to the admins of the person's
  organization per **new enrollment, re-recording or added device** ("Asha Rao
  enrolled their voice (accepted)."). Failed recordings go into the daily summary
  instead.
- `voice_enrollment_digest`: the worker queues it once per IST day together with the
  overdue check; it summarizes **the previous day** per organization: new enrollments,
  re-recordings, samples needing re-recording, deletions ("Voice enrollment on
  2026-12-01: 2 new, 0 re-recorded, 1 need re-recording, 1 deleted."). Sent once per
  organization and day, and **only when something happened** (no daily "all zero"
  message).
- Payloads: user id, name, event, quality, counts. No audio, no voiceprint.
- `notify_admins` takes an `organization_id` for notifications that are about a
  person rather than a meeting.

## 4. Dashboard

"Enrolled users" (active users of the organization with a voiceprint now) sits next
to suggestion accuracy on `/admin/performance` (`speaker_suggestions.enrolled_users`).

Found on the way: the speaker-suggestion numbers on the dashboard were **not limited
to the admin's organization** on the 22.1 branch (every other dashboard number was).
`suggestion_quality` now takes the organization; the dashboard test checks
enrolled-user counts per organization.

## Tests

- `worker/tests/test_voice_quality.py` (7): accepted, too short, too quiet, too loud
  (clipping), too noisy, noise not measured without pauses, nothing heard.
- `backend/tests/integration/test_voice_enrollment_admin.py` (7): accepted vs noisy
  recording through the API and worker (recording deleted either way); admin
  notifications per enrollment / added device / re-recording, own organization only;
  the daily summary (counts, once, only organizations with activity); the admin page
  statuses and organization scope; reminders (403 member, 404 other organization,
  409 enrolled / deleted by the person / twice a day, audited); the dashboard count per
  organization; the no-audio-or-voiceprint sweep.
- `test_speaker_id.py` updated for the detector returning speech spans.
- Web: `AdminVoiceEnrollmentPage.test.tsx` (2), `VoicePage.test.tsx` (+3: playback
  before anything is sent, "Accepted", a clear reason), `InboxPage.test.tsx` (+1),
  `AdminPerformancePage.test.tsx` (+1).
- Migration 0042 up, down and up again on a scratch database.
- `test_account_invites.py`: its rule "admins have no voice endpoints at all" is
  replaced by: enrollment routes still never take an id, and the only admin voice
  routes are the status page (GET) and the reminder (POST).
- Full gate on the branch (02-Dec): lint passed; integration suite **959 passed**,
  8 skipped; web **149 passed**; web build OK.

## Also done today (phase 22, as asked with "continue")

- 22.1: the 2 failing re-transcribe tests only expected the old refusal wording ("not
  in CLOUD_ALLOWED_RECORDINGS" → "not in the organization's cloud allow-list"); fixed,
  plus a new test that re-transcribe (single, bulk, fallback list) stays inside the
  organization (checked to fail without the filter). Full gate green: 951 passed, web
  tests and build OK. **Not merged** (merging puts migration 0041 into the next
  deployment).
- 22.3: `feat/third-party-notices` brought up to date with `main`; full gate green.
  Not merged ("do only this").

## Deployment

**Not deployed**, by your decision (build on 22, deploy nothing): 10.16 needs
migration 0041 (organizations) and adds 0042. Once you confirm 22.1/22.2, merge
`feat/organizations-18.1-18.2`, then this branch, then deploy.

## Tracker (manual section 5 checklist, row 10.16)

- Project Name "Meeting Summary"; Priority **P0** (new requirement, in the `p0` list).
- Status In Progress (plan "Waiting on others"), Start 2026-12-02, Due 2026-12-02.
- Blocker "Akanksha — confirm deployment of 22.1/22.2 (10.16 is built on that branch
  and ships with it, not merged, not deployed on request)".
- Friday Win "Fri 2026-12-04: Speakers named only with people's confirmation and
  consent"; Reviewer N/A; Review Result empty.
- 22.1's blocker and notes updated (tests fixed, gate green).
- Plan row inserted under phase 10 with every reference shifted (phase 10 range and
  task count, later phases' formulas, the Overview links, status validation, filter
  and formatting ranges).
- `make tracker-check` passed (237 rows; the 20 warnings are older planned dates).

## What is left

- Your confirmation to deploy 22.1/22.2 (and with it 10.16).
- Compliance approval of the voice consent text (10.12, unchanged).
- Calibrate the quality thresholds on the first real enrollments.
