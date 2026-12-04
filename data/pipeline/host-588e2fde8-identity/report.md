# Pipeline v2 quality report — `baseline-588e`

- edsl-patch: `53f53d39d8a1`; pipeline 2.0.0, code sha256 `d775c2627c32a72d…`
- host: Aura `588e2fde86f3`, bin sha256 `dc7605d167a28620…`, self-test OK
- repo `aura-pad` @ `3cf0f86e7d58` (https://github.com/cybrid-systems/aura-pad.git)
- repo `aura-redis` @ `e8840d7cbdb5` (https://github.com/cybrid-systems/aura-redis.git)
- intents: template

## Funnel per repo

| repo | commits_scanned | commits_with_units | units | closure_ok | identity_ok | apply_ok | prints_same | host_reject | KEEP | ROLLBACK | after_dedup | train | eval | train_neg | eval_neg |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| aura-pad | 160 | 81 | 336 | 197 | 197 | 189 | 0 | 0 | 155 | 42 | 113 | 102 | 11 | 38 | 2 |
| aura-redis | 37 | 8 | 37 | 27 | 27 | 27 | 0 | 0 | 27 | 0 | 22 | 20 | 2 | 0 | 0 |

## Drop / skip reasons

- aura-pad:closure-fail:identity-host-unbound: 40
- aura-pad:files-harness: 39
- dedup:cap-commit: 34
- aura-pad:skip:illegal-token: 27
- aura-pad:closure-fail:context-too-long: 22
- aura-redis:skip:non-lambda: 21
- aura-pad:skip:non-lambda: 19
- aura-pad:closure-fail:identity-host-type: 15
- aura-pad:skip:abs-path-in-context: 15
- aura-pad:closure-fail:identity-other: 12
- dedup:near-dup: 11
- aura-pad:skip:schema: 8
- aura-redis:closure-fail:identity-host-unbound: 4
- aura-redis:closure-fail:identity-other: 4
- dedup:cap-name: 2
- dedup-neg:near-dup: 2
- aura-pad:skip:comment-or-whitespace: 1
- aura-redis:closure-fail:context-too-long: 1
- aura-redis:skip:illegal-token: 1
- aura-redis:files-harness: 0

## Rates

- closure_failure: 0.304
- closure_failure_context: 0.05
- closure_failure_host_typecheck: 0.183
- closure_failure_budget: 0.071
- apply_ok_given_closed: 0.964
- keep_share_of_labeled: 0.812
- keep_tested_share: 0.231
- units_to_train: 0.327
- intent_llm_share: 0.0

- closure failure kinds: {'host': 59, 'context': 16, 'budget': 23}
- host typecheck: unbound symbols that the repo does not define (top): {'ast:restore': 14, 'ast:snapshot': 11, 'workspace:delete': 9, 'hot-strategy:swap!': 7, 'query:code': 7, 'hot-strategy:heal!': 6, 'query:defines': 5, 'query:calls': 4, 'workspace:conflicts-with': 4, 'query:node-types': 4, 'mutate:set-agent-fingerprint': 3, 'query:mutations-since': 3, 'query:node-provenance': 3, 'mutate:rename-symbol': 3, 'mutate:boundary-safe?': 3}

## Labels

- all: {'KEEP': 182, 'ROLLBACK': 42}
- ROLLBACK reasons: {'test-regressed': 34, 'rejected-arity-coupled': 5, 'rejected-arity': 3}
- KEEP test status: {'none': 139, 'pass': 42, 'no-signal': 1}

## train (n=122)

- exact_dup_rows: 0
- near_dup_rows: 0
- conflict_rows: 0
- intent_shared_rows: 0
- intent_auto_line_rows: 0
- intent_violation_rows: 0
- intent_mentions_name_rows: 122
- intent_source: {'template': 122}
- secret_rows: 0
- abs_path_rows: 0
- schema_invalid_rows: 0
- expected_eq_input_rows: 0
- commit_groups: 45
- max_rows_per_commit: 8
- multi_unit_commit_rows: 99
- per_repo: {'aura-redis': 20, 'aura-pad': 102}
- test: {'none': 84, 'pass': 37, 'no-signal': 1}
- prompt_chars: {'n': 122, 'min': 175, 'p50': 2137, 'p90': 6144, 'max': 9955, 'mean': 2691.0}
- prompt_tokens_est: {'n': 122, 'min': 58, 'p50': 712, 'p90': 2048, 'max': 3318, 'mean': 896.6}
- target_tokens_est: {'n': 122, 'min': 91, 'p50': 242, 'p90': 718, 'max': 4190, 'mean': 392.5}

## eval (n=13)

- exact_dup_rows: 0
- near_dup_rows: 0
- conflict_rows: 0
- intent_shared_rows: 0
- intent_auto_line_rows: 0
- intent_violation_rows: 0
- intent_mentions_name_rows: 13
- intent_source: {'template': 13}
- secret_rows: 0
- abs_path_rows: 0
- schema_invalid_rows: 0
- expected_eq_input_rows: 0
- commit_groups: 10
- max_rows_per_commit: 2
- multi_unit_commit_rows: 6
- per_repo: {'aura-redis': 2, 'aura-pad': 11}
- test: {'none': 11, 'pass': 2}
- prompt_chars: {'n': 13, 'min': 597, 'p50': 2056, 'p90': 3638, 'max': 5369, 'mean': 2109.7}
- prompt_tokens_est: {'n': 13, 'min': 199, 'p50': 685, 'p90': 1212, 'max': 1789, 'mean': 702.8}
- target_tokens_est: {'n': 13, 'min': 100, 'p50': 266, 'p90': 560, 'max': 568, 'mean': 294.9}

## all (n=224)

- exact_dup_rows: 0
- near_dup_rows: 17
- conflict_rows: 0
- intent_shared_rows: 4
- intent_auto_line_rows: 0
- intent_violation_rows: 0
- intent_mentions_name_rows: 224
- intent_source: {'template': 224}
- secret_rows: 0
- abs_path_rows: 0
- schema_invalid_rows: 0
- expected_eq_input_rows: 0
- commit_groups: 64
- max_rows_per_commit: 31
- multi_unit_commit_rows: 197
- per_repo: {'aura-redis': 27, 'aura-pad': 197}
- test: {'none': 147, 'pass': 42, 'regressed': 34, 'no-signal': 1}
- prompt_chars: {'n': 224, 'min': 175, 'p50': 2212, 'p90': 5836, 'max': 10142, 'mean': 2779.3}
- prompt_tokens_est: {'n': 224, 'min': 58, 'p50': 737, 'p90': 1945, 'max': 3380, 'mean': 926.1}
- target_tokens_est: {'n': 224, 'min': 88, 'p50': 247, 'p90': 813, 'max': 4322, 'mean': 417.6}

## Export gates

| gate | level | ok | value |
|---|---|---|---|
| train-nonempty | block | PASS | 122 |
| train-size>=200 | warn | FAIL | 122 |
| host-pinned+selftest | block | PASS | dc7605d167a2 |
| schema-valid | block | PASS | 0 |
| train-all-keep-strict | block | PASS | {'KEEP': 122} |
| secrets==0 | block | PASS | 0 |
| abs-paths==0 | block | PASS | 0 |
| exact-dup==0 | block | PASS | 0 |
| conflicts==0 | block | PASS | 0 |
| near-dup<=2% | block | PASS | 0 |
| expected==input==0 | block | PASS | 0 |
| intent-auto-lines==0 | block | PASS | 0 |
| intent-model/personal==0 | block | PASS | 0 |
| intent-shared<=5% | block | PASS | 0 |
| source<=MAX_FOCUS_CHARS | block | PASS | 0 |
| no-commit-group-crosses-split | block | PASS | 0 |
| eval-nonempty | warn | PASS | 13 |
| closure-failure(context)<=10% | block | PASS | 0.05 |
| closure-failure(all)<=30% | warn | FAIL | 0.304 |
| tested-share>=30% | warn | FAIL | 0.231 |
| max-rows-per-commit<=8 | block | PASS | 8 |

**Export allowed: yes**

