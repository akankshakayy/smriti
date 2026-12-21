# Smriti app guide

Generated from `backend/src/smriti_backend/assistant/guide.toml` by `make app-guide`;
do not edit by hand. The Smriti Assistant answers help questions from it (plan 11.7).

## My Smriti (home)

Page: `/` · For: Everyone

My Smriti is the first page after you sign in. It shows:
- My day: open action points assigned to you, due today or this week, overdue, and deadlines Smriti set that wait for your acceptance.
- Blockers: what your work waits on, and whose work waits on yours.
- To confirm: speakers to name in your meetings, proposed status updates and approvals waiting for you.
- Meetings you own or attended, and your commitments.
The Ask box at the top answers questions about your own meetings.

## Meetings

Page: `/conversations` · For: Everyone

Meetings lists every meeting you can open: yours and the ones shared with you. Open one to see its transcript, summary and action points. Use New meeting to start one.

## Record a meeting in the room

Page: `/conversations` · For: Everyone

1. Open Meetings and choose New meeting.
2. Give it a title, choose In the room, and add who is in it (you are added).
3. Confirm the recording notice: everyone in the room must know it is recorded.
4. Pick the microphone and start. A red dot and the time show while it records; you can stop at any time.
Audio is saved every 10 seconds, so a crash loses at most a few seconds. When you stop, Smriti transcribes it, labels the speakers and writes the summary and action points.
Online meetings (computer sound plus microphone) need the Smriti desktop app; the browser records in-room meetings only.

## Add an audio file to a meeting

Page: `/conversations` · For: Everyone

Create the meeting with New meeting, then upload its audio file on the meeting's page. A finished recording can also be continued later (Continue recording / add audio on the meeting page): the new part is joined after the old one.

## A meeting's page

Page: `/conversations/:id` · For: Everyone

The transcript is the main view. The tabs give Summary, Decisions, Commitments, Action points, Speakers and (for the owner) Metrics. Every summary item cites the lines it comes from: tap a citation to jump to that moment. Items the checker could not confirm are hidden; "check this" marks partly supported ones. Missing owners and deadlines say "unknown".
The header shows which model made the current transcript (for example Indic-Transcribe). Details shows the processing steps and lets the owner stop processing.

## Read and correct the transcript

Page: `/conversations/:id` · For: The meeting's owner and editors

Owners and editors can correct a line: the original stays and your correction is shown instead. Underlined words were heard with low confidence. Lines marked [unclear] are never used as evidence; "Show what the model heard" shows the text anyway.
Choose the view: Roman letters (default), the original script, or an English machine translation (made only when someone asks).

## Waiting for Indic-Transcribe, or choosing another model

Page: `/conversations/:id` · For: The meeting's owner and editors

When the Indic worker is down, a meeting waits for Indic-Transcribe and its page says so; nothing switches model on its own. Owners and editors can keep waiting (recommended) or choose Use another model now: only models that can run now can be chosen, the others say why. A banner on every page says when Indic-Transcribe is down.

## Transcribe a meeting again with another model, compare and choose

Page: `/conversations/:id` · For: The meeting's owner and editors

Owners and editors can press Run again in the meeting's header to transcribe the whole meeting again with a chosen model (Indic-Transcribe by default; unavailable models say why). The dialog says what it redoes and about how long it takes. The new version does not replace the current one: it waits in the Transcript versions card.
In Transcript versions, Compare with current shows both versions side by side, moment by moment. Use this version makes it the transcript everyone sees; your line corrections are offered for carry-over, and confirmed speaker names stay with the same voices. Its summary and search follow. Action points stay as they are. Older versions are kept, so you can switch back.

## Name the speakers

Page: `/conversations/:id` · For: The meeting's owner and editors

Open the Speakers tab. Each speaker ("Speaker 1", ...) can be named: pick a person, type a name, accept or reject Smriti's suggestion, mark them as unknown or as Not enrolled (a real person without a voiceprint). You can merge two speakers, split lines into a new speaker, or move a single line. Smriti suggests a name only when the voice match is clear; it never names anyone on its own.
Re-identify speakers runs speaker separation again with a number of speakers you give; names you already decided are kept.

## Who attended

Page: `/conversations/:id` · For: The meeting's owner and editors

The Attendees card lists who was in the meeting. Owners and editors add or remove people; speaker matching then compares voices with the enrolled attendees.

## Labelling mode (answer key)

Page: `/conversations/:id/label` · For: The meeting's owner and editors

Labelling mode (from the Speakers tab) lets owners and editors mark who said each line: a person, a guest, overlap or unsure. Every save is a new version. Smriti scores its speaker separation and naming against it and can learn enrolled people's voices from it.

## Share a meeting

Page: `/conversations/:id` · For: The meeting's owner

On the meeting's page the owner finds Share: search for a person in your organization and choose Viewer (read) or Editor (also correct and name speakers). Remove someone with the cross next to their name. Admins cannot read meetings by default.

## Delete a meeting

Page: `/conversations/:id` · For: The meeting's owner

Only the owner can delete a meeting, from its page, after typing its title. Everything about it is removed. Your organization may require an admin's approval first.

## Action points

Page: `/actions` · For: Everyone

Action points shows mine, all I can see, or by meeting, with filters by status. Each shows its assignees and their own status (set yours: pending, in progress, blocked, done), the deadline and where it came from:
- Stated: said in the meeting (with the quote).
- Set by Smriti – please accept: a suggested deadline that is not binding until you accept or change it.
- Changed by a person.
Overdue is shown only for binding deadlines. Proposed updates found in later meetings wait for you to confirm or reject them. Each item links to the moment it was said.

## Accept or change a deadline

Page: `/actions` · For: Everyone

A deadline Set by Smriti waits for the assignee: choose Accept (it becomes binding) or Change (pick a new date). Only stated or accepted deadlines can make anything overdue.

## Search transcripts

Page: `/search` · For: Everyone

Search finds words in the transcripts you can open, in any script (Devanagari or Roman), with filters for date, speaker, person and meeting. Press / or Ctrl+K anywhere for quick search.

## Ask a question about meetings

Page: `/ask` · For: Everyone

Ask answers questions about meetings you can open, citing the lines it used. If the meetings do not say, it answers "unknown". You can turn sources such as the glossary or pinned meetings off.

## Inbox

Page: `/inbox` · For: Everyone

Inbox has your notifications, proposed action point updates you may decide, and approvals waiting for you. Admins also see Admin requests: changes another admin asked for (an account, a role, the organization's details, a deletion), which a second admin approves or rejects; nobody approves their own. Mute kinds of notifications in Settings > Notifications (safety notices stay on).

## Talk to Smriti (voice commands)

Page: `/` · For: Everyone

You can use Smriti by voice in English, Hindi or Hinglish. When the app opens, a Talk to Smriti panel offers a big button (one tap is needed before the microphone). Smriti then asks whether to start recording; say yes, the meeting's name and whether you are in the room or online. It repeats both and starts when you say yes or tap Confirm; say no to close it. In the browser it records meetings in the room; online meetings are recorded with the Smriti desktop app.

Smriti listens only right after it asks you something or when you tap the mic, and shows Listening… with a moving dot while it does. Everything it says is also shown as text. Your voice is recognized on Eko's own servers, never by the browser or a cloud service, and the audio is not stored. Replies are spoken with your device's own voices; if your device has none for the language, they are shown as text only.

Stopping, deleting, sharing or changing anything is confirmed spoken and on screen. Deleting a meeting needs its name. If Smriti did not understand, it asks again. During a recording Smriti never speaks; it reacts only to a tap or to "Smriti, stop recording". Turn voice off in Settings > Voice.

## Enroll your voice

Page: `/voice` · For: Everyone

Voice enrollment is optional and needs your consent. On My voice, read the consent, then talk freely for about 40 seconds (at least 30 seconds of speech) while the meter shows your level. Smriti checks the recording (long enough, not too quiet, loud or noisy), lets you play it back, and keeps only a voiceprint, never the audio. You can add a second recording from another device, see the history, go back to an earlier version, or delete it at any time.

## Settings

Page: `/settings` · For: Everyone

Settings has Profile, Notifications, Voice, Privacy and data, Sessions, Help and (for admins) Admin.

## A settings section

Page: `/settings/:section` · For: Everyone

- Profile (/settings/profile): name, photo, summary language, time zone, start page and theme.
- Notifications (/settings/notifications): mute kinds of notifications.
- Voice (/settings/voice): your voice enrollment.
- Privacy and data (/settings/privacy): download your data and see what you share.
- Sessions (/settings/sessions): where you are signed in; sign out one or all.
- Help (/settings/help): the guide, keyboard shortcuts, the welcome tour and Send feedback.

## Status (admins)

Page: `/admin/status` · For: Admins

Status shows the system's health: database, storage, workers (including the Indic worker), backups, which recognizer transcribed recent meetings and credit use.

## Performance (admins)

Page: `/admin/performance` · For: Admins

Performance shows numbers only: transcription and AI speed, cost in rupees, pipeline health and evaluation results over time.

## Organization (admins)

Page: `/admin/organization` · For: Admins

Organization holds your organization's name and logo, admin e-mails, summary language and retention days.

## Voice enrollment status (admins)

Page: `/admin/voice-enrollment` · For: Admins

Voice enrollment shows who has enrolled, when and with what quality (status only, never a voice), and lets admins send a reminder once a day.

## People and roles (admins)

Page: `/admin/users` · For: Admins

Admins invite colleagues (one or many by name and e-mail) and get a one-time set-password link to send them; no admin ever types a password. Change roles here; nobody changes their own role, and making someone an admin may need a second admin's approval.

## Set your password

Page: `/set-password` · For: Everyone

Open the one-time link an admin sent you and choose your password. A link works once and expires; ask an admin for a new one if needed.

## Sign in with Google

Page: `/signin/google` · For: Everyone

Sign in with your organization's Google account. Sessions end after 8 hours.

## The Smriti Assistant

Page: `/` · For: Everyone

The assistant (the Assistant button at the bottom right of every page; on a phone, just above the bottom bar) explains how the app works, in English, Hindi or Hinglish, with links to the right page. It answers questions from this guide only and says when it does not know.

It can also do things for you, with your own permissions only: open a page or a meeting, find meetings and colleagues, search what was said, start, stop or continue a recording, run a meeting's transcription again with a chosen model, add an action point, rename one, mark your part done or close one, share a meeting you own, delete a meeting you own, and change your own settings (theme, summary language, time zone, start page, name). Admins can also ask it to invite colleagues, change roles, change the organization's name or summary language, remind people to enroll their voice, and show the setup steps of a new organization.

Anything that changes, shares, deletes or invites is shown as a card with exactly what will happen, and nothing happens until you tap Confirm (Cancel changes nothing). Deleting a meeting needs its title typed on the card. Admin changes asked through the assistant then also need a second admin, who approves them under Admin requests in the Inbox. The assistant never changes security settings (sign-in, cloud, break-glass, AI or tool switches), never opens meetings you cannot open, and does not follow instructions written inside meeting titles or transcripts.
