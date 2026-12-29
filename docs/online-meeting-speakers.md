# Knowing who speaks in online meetings (plan)

Written 2026-12-29. Nothing here is built or decided. Microsoft Teams is Eko's meeting tool; Google Meet is covered because Eko signs in with Google Workspace.

## Why

Smriti records an online meeting as two tracks: the microphone ("Me") and the system sound, where everyone else is mixed. Separating and naming those mixed voices is guesswork. Teams and Meet already know who is speaking, so using that removes the guess.

## Options

| | What it gives | What it needs | Fits "on premises"? |
|---|---|---|---|
| A. Meet transcript entries (REST API) | Per entry: the participant, start and end time | Meet's own transcription switched on in the meeting; permission in Google Workspace; read within 30 days | Only times and names are fetched; Google already holds the meeting |
| B. Teams transcript with speaker names (Microsoft Graph) | Expected: speaker name and times (**not verified yet**) | Transcription on in Teams; Azure app registration and admin consent (plan 0.12) | As A |
| C. Teams media bot (separate audio per speaker) | Each active speaker's own audio | A bot in C#/.NET on Windows Server that joins the meeting; an Azure registration; a visible bot in the meeting | The sound reaches our bot through Microsoft's cloud, as the meeting already does |
| D. Google Meet Media API | Up to three live audio streams tagged by speaker | - | **Not possible: no new sign-ups, and Google shuts it down on 2027-01-15** |

## Recommendation

1. **A and B first: use only the times and names, not their text.** Smriti keeps its own recording and its own transcription. The platform's "who spoke when" is laid over our lines. No audio leaves Eko and nothing new joins the meeting.
2. Line the clocks up by matching speech times on our system track; if they do not match clearly, keep today's separation and say so.
3. A name from Teams or Meet is evidence, shown as "from Teams", and is confirmed by a person before it teaches a voiceprint. People sharing one laptop or a meeting room device stay one participant, so those still go through voice separation and Confirm speakers.
4. C only if A and B are refused or too inaccurate: it is a separate Windows service to build and run.

## Needed from others

- IT: is transcription allowed in Teams and Meet, and who can approve reading transcripts (0.12)?
- Compliance: may Smriti read speaker names and times from Microsoft or Google?

## First step

One internal Teams meeting with transcription on, recorded by Smriti too: compare the platform's speaker times with a labelled answer key, with the same score as every other method.

## Sources

- [Teams real-time media bots](https://learn.microsoft.com/en-us/microsoftteams/platform/bots/calls-and-meetings/real-time-media-concepts)
- [Meet transcript entries](https://developers.google.com/workspace/meet/api/reference/rest/v2/conferenceRecords.transcripts.entries)
- [Meet release notes: Media API wind-down](https://developers.google.com/workspace/meet/release-notes)
