# Task tracker for "Meeting Summary"

Date: 2026-11-25 · Branch: `feat/task-tracker` · Plan row: 0.3 (tracking sheet)

## What was built

- **`docs/Task_Tracker.xlsx`:** one row for each of the plan's 201 tasks and subtasks, plus one for each of its 22 phases (`P0` to `P21`), so 223 rows in all.
  - The columns are exactly the template's: same 13, same order.
  - Every row has Project Name "Meeting Summary", Owner Akanksha (the plan names no one else) and Reviewer "N/A". No reviewer has been named yet. Review Result is blank everywhere.
  - Status counts: 84 Done, 19 In Progress, 98 To Be Started (phase rows not counted).
  - Priority: 33 rows are P0 and the rest are P2.
  - The sheet has dropdowns for Priority, Status and Review Result, a frozen header and a filter.
- **`docs/Task_Tracker_User_Manual.docx`:** the manual, unchanged.
- **`docs/meeting-summary-process.md`:** the manual's step 3 diagram. It has nine plain steps, from "Record the meeting" to "Follow up action points … until they are done", plus the same steps as a list.
- **`make tracker`** (`scripts/task_tracker.py generate`):
  - Rebuilds every row from the plan sheet, plus `docs/task_tracker_text.toml`, which holds the plain task names, the Friday Win wording, the evidence notes and the P0 list.
  - Keeps Reviewer and Review Result exactly as they were, plus any reviewer comments written after `Review:` in Notes.
  - Refuses to run if a plan task has no plain name.
- **`make tracker-check`:** checks every row against the manual:
  - exact column headers and exact Project Name;
  - Priority, Status and Review Result use only the allowed values;
  - dates are present for each status and written YYYY-MM-DD;
  - Due Date is not before Start Date;
  - Friday Win is filled in every row and its date really is a Friday;
  - Dependency / Blocker is "Name — explanation" or None, never just Blocked or Pending;
  - Reviewer is a name or N/A, never Team, Manager or Pending;
  - a Review Result needs a named reviewer, and Disapproved needs comments;
  - every plan task is in the tracker and every tracker row is in the plan.

  It warns about planned dates that have already passed. Result: **passed, 223 rows, 71 warnings**.
- **CLAUDE.md** has a new section, "Task tracker (standing rule)":
  - Update the plan row and the tracker in the same commit as the work, after every task and on every change.
  - Run `make tracker-check` before every commit that touches the tracker.
  - Fill Review Result only with the decision you give me.
  - Run the section 5 checklist before reporting a task done.
- **Tests:** `scripts/tests/test_task_tracker.py` has 24 tests, all on synthetic data:
  - generation follows the manual;
  - Reviewer, Review Result and review comments survive a regeneration;
  - every check rule is caught;
  - a full generate-and-check round trip works.
- `openpyxl` was added to the dev dependencies.

## How the rows were filled

- **Task / Subtask:** plain wording for a non-technical colleague. For example, 6.2 reads "Detect and hide Aadhaar, PAN, account, card and phone numbers in transcripts".
- **Status:** the plan's "Not started" becomes "To Be Started". The plan's "Blocked" and "Waiting on others" become "In Progress", with the person named under Dependency / Blocker.
- **Dates:**
  - Done rows: Start = the plan's start, and End = "Completed on". If the work finished before its planned start, Start is moved back to the end date.
  - To Be Started rows: the Due Date is left out when the planned due date has already passed, because that date is no longer a confident one.
- **Dependency / Blocker:**
  - Done rows: None.
  - When the plan's "Needs (others)" column names a role: "Name needed (Role) — what is awaited".
  - When the task depends on another plan task that isn't done: "Akanksha — waits for 4.2 (…)".
  - 4.2.1 and 4.2.2 read "Akanksha — reference transcripts need correcting / typing and checking by ear".
- **Friday Win:** "Fri YYYY-MM-DD: outcome". The date is the Friday on or after the due date (or the start date if there is no due date). The outcome is worded per phase, or per task for new requirements.
- **Notes:**
  - Done rows: the report file or merge that proves the work.
  - Other rows: the expected deliverable, taken from the plan's Details column.
  - Phase rows: "n of m tasks done".
- **P0 (new requirements):**
  - Phase 10 (action points), including 14.4 and 18.4, which cover Smriti-set deadlines.
  - 4.11 (transcription fallback).
  - 4.12–4.17 (the open-source speech-to-text plan, including 4.16, speaker identification).
  - 5.8 (cloud providers), 12.8 (web recorder), 12.9 (upload page), 13.2.5 and 21.6 (deletion), 14.7 (light/dark mode) and 16.7 (performance dashboard).
  - **Check:** I counted the open-source speech-to-text tasks 4.12–4.15 and 4.17 as new requirements, since `docs/stt-plan.md` came after the original plan. Your list didn't name them, so tell me if they should be P2.

## Plan sheet synced (`docs/Smriti_Project_Plan.xlsx`)

The plan was behind the merged work. A status changed only where a merge commit or report names the task:

- **Now Done:**
  - 3.8 on 24-Nov (HTTPS through eko-deploy).
  - 4.6 and 9.2 on 23-Nov.
  - 10.1–10.5 (with 10.2.1–10.2.3) and 13.1 on 22-Nov.
  - 10.6 (with 10.6.1–10.6.3), 10.7, 10.8, 10.10, 12.8 and 14.1–14.6 on 23-Nov.
  - 17.1–17.3 on 24-Nov.
- **Now In progress:**
  - 10.9: the tooling is built, but the checked examples are not written yet.
  - 13.2 and 13.2.5: deletion is built, retention changes are not.
  - 21.6: deletion is verified, retention is not.
- **New rows (P0):**
  - 4.11 transcription fallback (Done 24-Nov).
  - 4.12 speech-to-text evaluation metrics (Done 25-Nov).
  - 4.13 compare open-source models with Sarvam.
  - 4.14 self-hosted pipeline behind a switch.
  - 4.15 glossary clean-up (In progress).
  - 4.16 speaker identification.
  - 4.17 Indic-Transcribe licence review.
  - 5.8 development-only cloud AI (Done 24-Nov).
  - 12.9 upload page.
  - 14.7 light/dark mode (Done 23-Nov).
  - 16.7 performance dashboard.

  New rows that are not started have a proposed planned start of 30-Nov or 7-Dec.
- **Housekeeping:** phase formulas, Days left, the status dropdown, colours, the filter and the Overview links were rebuilt for the new row numbers. A Decisions row was added for 25-Nov.

## Needs your input

1. **"Name needed" rows.** Fill in the person for each role. The text after the dash is what is awaited.

   | Task | Role | Awaited |
   | --- | --- | --- |
   | 0.1, 0.1.1, 0.1.2 | Requester | goals, success measures and scope sign-off |
   | 0.5 | Compliance, IT | kickoff meeting |
   | 0.6 | Requester | name the second approver |
   | 0.8, 0.9.2, 0.9.3 | Compliance | classification and retention, purpose limits, data-rights process |
   | 0.9 | Compliance, Legal | DPDP review |
   | 0.9.1 | Legal | recording notice wording |
   | 0.9.4 | Compliance, IT security | breach notification procedure |
   | 0.10, 0.10.1, 0.10.2 | Compliance | RBI applicability and controls |
   | 0.11, 21.1 | IT | GPU |
   | 0.12 | IT, Compliance | Teams integration approval |
   | 0.12.1, 18.1 | IT | Teams request, Azure registration and relay |
   | 3.4 | IT security | threat model review |
   | 3.5.3, 3.9, 3.10 | IT | production access rules, encryption, Microsoft sign-in |
   | 4.3 | Requester | accuracy target |
   | 4.13 | IT | GPU for comparing models |
   | 4.16 | Compliance, Legal | consent for voice samples (DPDP) |
   | 4.17 | Legal | Indic-Transcribe licence review |
   | 6.1 | Requester | review the agent scope draft |
   | 7.6 | Team | Eko terms and people list |
   | 12.2 | IT | Windows test machine |
   | 13.2, 13.2.1–13.2.5, 13.3, 13.4, 19.3 | Second approver | the named second approver / code reviewer |
   | 15.1 | Compliance | which model may see admin data |
   | 17.5, 17.6 | Requester | pilot users, pilot start |
   | 20.1 | IT | read-only file share |
   | 21.2 | IT | disaster recovery plan |
   | 21.3, 21.4 | IT security | security monitoring access, penetration test |
   | 21.7, 21.8 | Compliance | DPDP and RBI evidence |
   | 21.10 | Requester, Compliance | go / no-go |

   To fill a name: put the person's name in the plan's "Blocker" column (for example "Priya — DPDP review pending"), then run `make tracker`.
2. **Reviewer.** Every row says N/A until you name a reviewer.
3. **71 planned dates have already passed.** These are tasks still To Be Started whose planned start has passed, or In Progress tasks whose expected end has passed. Most are phase 0 and the 3.x, 4.x and 8.x tasks from early November. `make tracker-check` lists them all. They need new dates in the plan sheet, which is your call. Until then, those rows show their original Friday.
4. **12.9 upload page and 16.7 performance dashboard need a scope.** Each meeting page has had an upload panel since 29-Oct (1.7), and the repo has no performance page. Both rows say "Akanksha — confirm what … should add / show".

## Checks

- `make tracker-check` passed: 223 rows, 0 errors.
- Section 5 checklist on row 0.3, this task's plan row:
  - plan, diagram and plain name are all done;
  - Project Name and Priority (P2) are correct;
  - status is In Progress, with a start date and due date;
  - blocker is None;
  - Friday Win is filled;
  - Reviewer is N/A;
  - Review Result is blank.

  0.3 stays In Progress: the Friday review cadence is yours to set up, and its due date (05-Nov) is one of the 71 dates to re-plan.
- `make lint`, `make test-integration`, `make web-test` and `make web-build` were run through a stop-on-failure script before the merge.
