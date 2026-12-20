# Runner generative exploration (#101)

`scripts/explore_runner.py` runs generative exploration on a latest `aura-runner` checkout.
One round produces `data/explore/runner-rN/` (write-once):

- `intents.jsonl`: M4-proposed intent per closed real define (`id`, `prompt_id`, `commit`, `file`,
  `define`, `kind` in feature/bugfix/refactor/perf, `expect` in changed/preserved, `intent`,
  `intent_text`, `original_body`, `context_source`, `callsites`, `proposer` usage/model).
- `trajectories.jsonl`: all samples at >=2 temperatures: `id`, `intent_id`, `prompt_id`,
  `input{source,intent}`, `target` (patch array or null), `completion`, `label` (`KEEP`,
  `KEEP_SUSPECT`, `KEEP_WEAK`, `ROLLBACK`), `tier`, `sft`, `verify` (`schema_ok`, `apply_ok`,
  `behavior_v5`, `runner_checks{tests,play_review,tick_smoke}`, `reason`), `sample`
  (`index`, `temperature`, `max_tokens`, `parameters`), `api` (`model`, tokens, sec, finish_reason),
  `meta`.
- `pairs.jsonl`: same-prompt keep_strong chosen vs non-keep_strong rejected (chosen/rejected
  single JSON arrays, no fences; ids, params, tiers recorded).
- `sft.jsonl`: keep_strong samples in the sample schema (`input`, `target`, `verify`, `meta`).
- `summary.json` / `manifest.json`: counts, pass rates by gate/checks, failure reasons, token/time
  cost per intent and per strong sample, dedup checks, sha256/bytes/rows.

## Judge

1. schema + host strict apply on the closed context;
2. behavior-v5 gate original vs candidate (`feature`/`bugfix` require deterministic `fail`/change;
   `refactor`/`perf` require `pass`/same and non-equivalent body);
3. isolated sandbox copy of aura-runner receives the rebind in its real file, then:
   - `aura test` (AURA_SANDBOX=off),
   - `aura --quiet --preset dev scripts/play-review.aura`,
   - `bash scripts/check-boot.sh` (core boot + hello + 10 ticks with sandbox on);
4. `keep_strong` requires matching behavior + all checks; preserved-intent static-audit suspect
   downgrades to `keep_suspect`; failures are retained in trajectories.

Candidate contexts are filtered against frozen eval target keys and existing synth/repair targets
before selection; summary verifies target eval overlap = 0. MiniMax quota 2056 stops cleanly with
resumable state under `--state-dir`; `--write-partial` writes outputs from finished state.

`--mutation --dedup-mode content` enables continuous mutation rollout (`schema/mutation_rollout.md`):
closed contexts and feedback chains are reused as mutation parents, operator templates rotate
through the proposer, and output rows are deduplicated by actual target patch / trajectory content
instead of blocking the whole define.
