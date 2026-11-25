# Re-baseline the plan around the internal pilot (2026-11-25)

Every task in `docs/Smriti_Project_Plan.xlsx` that isn't Done now has new planned dates, built around an internal pilot on **Mon 2026-12-14** and the business pilot go/no-go on **Fri 2027-02-12**. Nothing else changed.

## New schedule

| Window | Tasks |
|---|---|
| 26-Nov – 4-Dec | Phase 0. Kickoff (0.5), second approver (0.6), consent (0.7), GPU request (0.11) and Teams request (0.12.1) by 27-Nov; DPDP (0.9.x), RBI (0.10.x) and data classification (0.8) by 4-Dec |
| by 4-Dec | 4.2.1 / 4.2.2 golden corrections (4.2); dashboard 16.2, 16.3, 16.7 |
| 7 – 11 Dec | 4.13 open-source model comparison, 4.14, 4.16 speaker identification; pilot preparation: 17.5 onboarding, 17.4 feature freeze |
| Mon 14-Dec | 17.6 internal pilot starts |
| 15-Dec – 11-Feb | Everything else in plan order (2.3.1, phase 3 hardening, the remaining 4.x, 6.1 … 16.x, then Teams/zero UI 18.x, learning loop 19.x, documents 20.x, phase 21). Each task gets about 3 working days; weekends, 25-Dec, 1-Jan and 26-Jan are skipped. 13.4 (phase sign-offs) runs the whole window |
| Fri 12-Feb | 21.10 business pilot go/no-go |

In Progress tasks keep their actual start date and get only a new expected end.

## Choices you should know about

- **4.4 and 4.7 moved up to 2–4 Dec.** 16.3 (evaluation history) depends on 4.7 (default settings and eval gate), which depends on 4.4 (tuning experiments). For 16.3 to finish by 4-Dec, both have to finish then too. To keep them after the pilot, remove 4.7 from 16.3's "Depends on" and I'll re-run the dates.
- **4.14 moved into 7–11 Dec.** 4.16 depends on 4.14, which depends on 4.13. The order is now 4.13 (7–9 Dec), 4.14 (9–10 Dec), 4.16 (10–11 Dec).
- **4.17 (Indic-Transcribe licence review) is on 24–29 Dec, after the 4.13 comparison.** The plan doesn't list 4.17 as a dependency of 4.13, so it falls under "everything else". If the licence must be cleared before the model is tried, add 4.17 to 4.13's dependencies.
- **In Progress work such as 4.15, 7.6, 9.3, 10.9 and 11.6 now ends between late December and early January,** following the "everything else in plan order" rule.
- **The Overview and Risks tabs** still said 30-Nov / 29-Jan. Their target text is now 14-Dec / 12-Feb (Overview B8–B10, risk R4).

## 12.9

12.9 is not done. The upload panel on a meeting page only adds tracks to a meeting that already exists (`web/src/components/UploadPanel.tsx`). Creating the meeting is a separate step: the "New meeting" modal asks for a title and type, then you upload on the meeting page. 12.9's scope (Details) is now **"New meeting from a file button"**. The "confirm what the upload page should add" blocker is cleared, and the row is planned for 12–14 Jan.

## Decisions

New row (25-Nov): "Internal pilot 2026-12-14; business pilot go/no-go 2027-02-12".

## Checks

- No task is due before anything it depends on. The re-baseline script checked every dependency, including dependencies on Done tasks.
- `make tracker` and `make tracker-check` passed: 223 rows, 0 errors, **0 warnings** (it was 71 warnings for passed dates).
- Friday Wins were recomputed by `make tracker` from the new due dates.
- Section 5 checklist on the changed rows (e.g. 12.9, 17.6, 21.10):
  - Project Name and Priority are unchanged;
  - status is To Be Started, with a future start;
  - due dates are filled;
  - blockers are named;
  - Friday Win is filled;
  - Reviewer is N/A;
  - Review Result is blank.
- `make lint`, `make test-integration`, `make web-test` and `make web-build` were run through a stop-on-failure script before the merge.

## Still open (unchanged)

- Blocker names for roles (IT, Compliance, Legal, second approver).
- Reviewers.
- 16.7's scope ("confirm what the performance dashboard should show").
