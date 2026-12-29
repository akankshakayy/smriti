# Recording outage and stuck "Saving", 29-Dec-2026

**What happened.** From 16:25 to 17:27 IST the app answered nothing. A meeting was being recorded. The recording browser kept its unsent audio and sent it after the restart: 380 parts (about 63 minutes) are on the server, none missing in between.

**Cause 1, the outage.** The chunk upload locked the meeting's row and only then waited for the request body, on the web process's single event loop. A second upload of the same meeting then blocked that loop on the lock, so the first could never finish. Nothing was logged. An old fault, not from the day's release.
Fix: the body is read first, and the database work runs in a worker thread. A test with a slow and a fast upload at once fails on the old code and passes now.

**Cause 2, two uploads at once and "Saving" for ever.** Pressing Record (or Start recording) several times quickly made several recorders (3 here). Only one could save part 0; the others retried it for ever, and Stop waited for the last one.
Fix: one recorder only, and a part the server refuses as "other data" is not retried: the page then offers what was saved. Both tests fail on the old code.

**Also.** The pyannote runner's heartbeat died in the outage, so its result for 28/12 would have been refused after an hour of work. It now survives an outage and retries sending. The 28/12 run was started again at 17:31.

**Not done.** The health check saw the outage within a minute but only writes to the log. An automatic restart or an alert would have cut an hour to a few minutes (proposed).

Checks: Python 1,458 passed, web 320 passed, lint and build clean.
