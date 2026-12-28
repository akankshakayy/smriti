# 18.6: meeting e-mail through Gmail — 2026-12-22

- **Sender (changed 28-Dec):** an eko.co.in Google Workspace account, smtp.gmail.com, port 587, STARTTLS. The earlier
  consumer Gmail sender is removed. Secrets: `SMTP_USERNAME` (kept out of git) and `SMTP_PASSWORD` (its Google app
  password), typed by its owner with `eko_deploy.py mail-password`; hidden, never in a file.
- **Unchanged rule:** nothing is sent without the meeting owner's yes and the recipients they chose.
- **Recipients:** addresses at eko.co.in and ekosupport.in only (`MEETING_EMAIL_DOMAINS`; the second added by owner decision, 22-Dec).
- **Footer:** says the e-mail was sent by Smriti, Eko's meeting recorder app, and names a contact
  (`MEETING_EMAIL_CONTACT`; empty = the meeting's owner).
- **Send log:** every send is an audit entry with the owner, the meeting ids and, for each recipient, the address, time
  and result (failed ones too). No title or text. The audit log is append-only, so these addresses stay in it.
- **Test e-mail:** `OPS_TEST_EMAIL` sends one message without meeting content to one address, once.
- **Compliance:** the sender is now a Workspace account inside Eko's admin controls; the Compliance Matrix row says so.
- **Refusals (28-Dec):** when the mail server refuses, the test's log line and audit entry keep its own reply (addresses
  removed). The test goes once per address and sending account.

## Result of the test e-mail

Not sent yet: waits for the app password and the deploy.
