# Lessons learned

## 2026-11-27 — Faster is not usable if the words change
- What happened: int8 (and an int8 ONNX encoder) made Indic-Transcribe 25-30% faster on CPU, but the shrunk models loop: WER 0.6-1.6 against the float32 output, thousands of repeated words.
- Root cause: per-tensor dynamic int8 of the encoder/decoder linear layers is too coarse for this model.
- How it was fixed: measured agreement with float32 on all 20 golden calls before recommending anything; float32 stays the CPU baseline.
- How to prevent it next time: never report a speed-up of a shrunk model without its agreement (WER vs the full-precision output) and a repetition count.
- Promote to rule? no (already the eval gate's spirit)

## 2026-11-27 — Never symlink node_modules into a worktree
- What happened: a `web/node_modules` symlink was created in a worktree again (caught and removed before any `npm ci`).
- Root cause: habit from quick local checks.
- How it was fixed: removed the link; `npm ci` in the worktree.
- How to prevent it next time: in a worktree, always `npm ci` (already in the dev-machine memory).
- Promote to rule? no
