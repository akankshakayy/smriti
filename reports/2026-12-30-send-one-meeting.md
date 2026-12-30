# One meeting e-mailed now, and its true speaker count (18.6, 10.76)

Asked for by the meeting's owner on 30-Dec-2026.

- **One-off send** (`OPS_SEND_MEETING_EMAIL`, `ops/one_meeting.py`): one approved meeting goes
  out once its newest version has a checked summary, just before 9 pm at the latest, to the
  recipients ticked on it, only from its owner's own address, once.
  Every other meeting keeps the rule: 9 pm after the owner's yes; a yes after 9 pm sends at once.
- **Only a checked summary is ever e-mailed** (every meeting e-mail, the 9 pm run too). While the
  newest version's summary is not checked, the last checked one goes out and the e-mail says so;
  if none was ever checked, the meeting is held, its owner is told, and it is tried the next evening.
- **No unconfirmed speaker in any meeting e-mail** (from now on, not only this one):
  "Speaker 3" becomes "a participant"; an owner nobody confirmed becomes "Owner: to be
  confirmed" (before, the e-mail showed "unconfirmed (Speaker 3)"); an item naming a person
  Smriti only suggested, and whose cited lines do not say that name, is left out.
- **"Delivered" means** accepted by the mail server. A later bounce arrives in the sender's
  own mailbox; Smriti does not read it.
- **True speaker count** (`OPS_EXPECTED_SPEAKERS`): saved once, audited; a later change by a
  person is never undone. It is a target for separation, never a cap.
- **Speaker work:** the meeting gets the other diarizer's version and the live-method version.
  Wrongly separated speech can be scored only once blocks are labelled; until then only the
  number of speakers found is compared. `LABEL BLOCKS` in the log lists which 5-minute blocks
  cover the most enrolled people (a guess from voice matching; numbers and aliases only).
