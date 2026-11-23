# Action points golden set (not in git)

- `meetings/<id>.json`: the action points a meeting really contains (format:
  `meeting.schema.json`).
- `followups/<id>.json`: what a later meeting says about one of them (format:
  `followup.schema.json`).

`make eval` (suite `actions`) runs the pipeline's extraction and follow-up on each
**verified** file, without storing anything. It reports:

- extraction precision and recall;
- assignee accuracy;
- deadline accuracy;
- follow-up accuracy.

Results go to `eval/results/actions/`. Drafts come from `make golden-pack`
(`pack/<id>/action_points.json`): correct them, set them verified, move them here.
