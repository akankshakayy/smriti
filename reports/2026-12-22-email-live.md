# 18.6: meeting e-mail through Gmail — 2026-12-22

- **Sender:** smritidailydigest@gmail.com, smtp.gmail.com, port 587, STARTTLS. The only password is the secret
  `SMTP_PASSWORD` (a Google app password), typed by its owner with `eko_deploy.py mail-password`; hidden, never in a file.
- **Unchanged rule:** nothing is sent without the meeting owner's yes and the recipients they chose.
- **Recipients:** addresses at eko.co.in and ekosupport.in only (`MEETING_EMAIL_DOMAINS`; the second added by owner decision, 22-Dec).
- **Footer:** says the e-mail was sent by Smriti, Eko's meeting recorder app, and names a contact
  (`MEETING_EMAIL_CONTACT`; empty = the meeting's owner).
- **Send log:** every send is an audit entry with the owner, the meeting ids and, for each recipient, the address, time
  and result (failed ones too). No title or text. The audit log is append-only, so these addresses stay in it.
- **Test e-mail:** `OPS_TEST_EMAIL` sends one message without meeting content to one address, once.
- **Compliance:** the consumer Gmail account is recorded in the plan's Compliance Matrix as pending IT/Compliance approval
  or a Workspace account.

- **After 21:00:** an approval (a single meeting too) sends that day's e-mail right away. If the mail server was not set at
  21:00, meetings already approved go out as soon as it is. One send at a time per owner, so nothing goes out twice.

## Result of the test e-mail

Not sent yet: waits for the app password and the deploy.
