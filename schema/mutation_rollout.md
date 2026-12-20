# Continuous mutation rollout (#102)

Static pools stop when every closed define body has appeared once (`selected=0`). The
continuous pipeline keeps producing aura-runner data by reusing closed real contexts as
mutation parents and deduplicating actual emitted content instead of blocking an entire
define forever.

## Seed mining

`scripts/mutation_rollout.py` mines closed contexts from committed synth rounds
(`contexts.jsonl` + `attempts.jsonl`, latest main and historical snapshots, all modules) and
explore intents (`context_source`), filtered to `repo=aura-runner`. It also adds feedback
chains: a previously applied candidate body becomes a new seed (depth + 1 up to
`--max-chain`), keeping the prior label/tier/reason.

## Operators

- Deterministic repair pool: `mutation_rollout.py repair-pool` applies semantic / logic /
  boundary / perf / rules / multi-step DSL-combo mutations to a seed body, verifies a
  deterministic differential behavior change on the Aura host, builds a symptom-only repair
  task, and writes `synth.py --tasks repair --repair-pool` JSONL.
- Runner explore: `explore_runner.py --mutation` rotates the same operator templates into
  the proposer prompt (including cross-module combination intents), keeps multi-temperature
  sampling, and derives SFT / DPO pairs as before.

## Content-level dedup

`rollout_dedup.py` defines the content keys:

- target patch key: `(define name, normalized rebind body)` for every emitted synthesis;
- trajectory key: hash of `(input source/context_id, intent, hole, target)` (or completion
  when no target);
- intent key: `(define, normalized original_body, kind, intent)` for explore proposer dedup;
- frozen eval keys: all targets/gold/bad/context defines from `eval/repair/*/eval.jsonl`.

`--dedup-mode content` lets a seed define be reused while dropping any emitted row whose
target patch key or trajectory key exists in prior committed data or earlier in the round;
stronger rows win when two samples share a target patch. `synth.py --dedup-mode content`
does the same for repair-mutation rounds and records `summary.content_dedup`.

Every round is checked offline with `mutation_rollout.py validate` (replay, target eval v2
overlap 0, prior target/trajectory/intent overlap 0, context eval overlap 0, leak 0).
