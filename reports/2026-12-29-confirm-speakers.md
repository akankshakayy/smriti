# 10.74 Confirm speakers after each meeting — 2026-12-29

After a meeting has been processed, its owner gets one notice in the Inbox: "Who spoke in this meeting?". It opens the Speakers tab, which asks about one speaker at a time, the one who speaks most first.

For each speaker: **Listen** (up to 8 s, with up to two more clips from other parts of the meeting), then one tap:

- a person (the suggestion first, then attendees, then people the owner usually meets, or find by name)
- Guest, with a name for this meeting only if typed
- Two people mixed
- Same person as another speaker
- Skip

What an answer does:

- A person who enrolled: their corrected voiceprint learns from this meeting's clear speech, only if a check on speech kept aside does not get worse. Nobody records again.
- Guest: never gets a voiceprint.
- Two people mixed: no name, never learned from. "Separate them again" runs Re-identify with one more person for each mixed speaker; confirmed speakers stay as they are.

Only owners and editors can hear clips, and every clip played is in the audit log. The notice can be turned off in Settings. Older meetings do not send notices, but the same step is on their Speakers tab.

## Checks

Three new integration tests (asked once and only for fresh meetings; clips for editors only; mixed speakers never matched, learned from or kept) and three web tests.
