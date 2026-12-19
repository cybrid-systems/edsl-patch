# aura-runner history pool (#102)

`scripts/history_pool.py --dry-run-pool` mines the full aura-runner commit history (all
`*.aura` commits, no max_commits; v2 on main `b0603a0` scanned 245 commits) and writes two
candidate pools:

- **history synth snapshots**: unique `(define-fn name, normalized body)` content hashes from
  every historical version, deduped against latest main, historical training keys, frozen eval
  v1/v2, existing explore targets and harness. Each snapshot is closure-tested on the current
  nightly host in a current-main dependency context first, then in its own historical commit
  snapshot context; failures are classified (dependency-missing, api-arity-change,
  api-type-change, context-too-long, no-callee, schema-reject, ...). Closed candidates carry
  `history: {commit,parent,file,content_hash,context_mode,subject}` and feed
  `synth.py --candidate-pool` and `explore_runner.py --candidate-pool`.
- **history edit/repair tasks**: every adjacent parent→child changed define-fn from
  `pipeline.units.split_commit` (feature/refactor/perf/bugfix, not only bugfix), deduped against
  latest main/historical training/frozen eval/explore, closed on the historical parent context,
  emitted as `synth.py --tasks repair --repair-pool` tasks with `edit_kind` metadata; rollout
  judgment uses behavior-v5.

The dry-run report records counts and closure rates. Quota windows run `m4-r40+` and
`explore runner-r4+` on the history synth pool and `repair-edit-r1+` on the edit pool,
alternating by 5h window; every round is validated (replay, id uniqueness, zero overlap with
frozen eval/history, no keys/absolute paths) before ff push to main.
