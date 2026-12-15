# Synth rounds

`scripts/synth.py` builds Hybrid-Gym style tasks (`locate`, `deps`, `fill`) on closed Aura contexts,
asks a MiniMax teacher for one patch per task, and judges every answer on Aura. Default teacher:
**`MiniMax-M4`** (`MINIMAX_MODEL` in `~/.config/aura-build/minimax.env`, else `DEFAULT_MODEL`).
Host from `m4-r1` on: [`pins/aura-host-synth-nightly.json`](../pins/aura-host-synth-nightly.json).

## Layout (#46): one directory per round, written once

```text
data/synth/<round>/
  contexts.jsonl   {context_id, repo, origin, source}            one row per closed context
  attempts.jsonl   every trajectory, success and failure          input by context_id (+ hole)
  accepted.jsonl   edsl-patch samples with label KEEP / KEEP_WEAK input by context_id (+ hole)
  summary.json     funnel, labels, fail reasons, usage, store.bytes_added / rows_added / data_bytes
  manifest.json    sha256, bytes, rows per file; the expand command
```

- A round directory is never rewritten: `synth.py` refuses an `--out` that already holds any of these
  files, and files are opened with `x` (exclusive create). A new batch is a new directory.
- Rows do not repeat the context. `context_id = "ctx-" + sha256(source)[:16]`. For `fill` the prompt
  source is the context with `input.hole` (`start`, `end`, `text`) spliced in.
- `python3 scripts/synth_store.py expand data/synth/<round> [--which attempts]` prints self-contained
  samples (`input.source` materialized) for `scripts/export_sft.py`.
- A file past 45 MB is sharded as `attempts.001.jsonl`, … (GitHub warns at 50 MB, refuses 100 MB).
- Gates before anything is written: the API key value, or a machine absolute path, in any row blocks
  the round. Aura error text has the host install dir and temp dirs replaced by `<aura-host>` / `<tmp>`
  first; a row that still matches is dropped and counted in `summary.dropped_abs_path`.

## Attempt row

| field | meaning |
|---|---|
| `label` | `KEEP` (Aura gate passed with signal), `KEEP_WEAK` (fill applied, behavior gate saw nothing comparable), `ROLLBACK` (patch judged and rejected), `DROP` (describe step failed, no task was posed), `INFRA` (no model answer: API error) |
| `input` | `context_id`, `intent`, `hole` (fill only) |
| `completion` | the teacher's full answer (think block removed), not truncated |
| `target` | parsed patch array, or `null` when it did not parse |
| `verify` | `schema_ok`, `apply_ok`, `pass`, `reason` (category), `detail` (host verdict, empty queries, deps want/got, body want/got, behavior runs) |
| `api` | `finish_reason`, `think_chars`, `prompt_tokens`, `completion_tokens`, `attempts`, or `error` |
| `describe` | the one-sentence description the intent was built from |
| `meta` | `synth_task`, `name`, `gold_body`, `gold_callees`, `origin` (`repo@sha:file`), `teacher`, `host` |

Fail reasons: `schema`, `parse`, `truncated` (finish_reason `length`), `wrong-target`, `deps-mismatch`,
`body-changed`, `query-empty` (a find / def-use named something not defined in the file),
`host-reject`, `host-error`, `behavior-diff`, `describe-failed`, `api-error`.

`--exclude <jsonl>` skips defines (name + whitespace-normalized body) that earlier rounds used.
`--workers auto` sizes the pool from CPU load and free memory; on HTTP 429 / 503 every worker backs off.

## Behavior gate (`behavior-v4`, `scripts/behavior_gate.py`)

The fill and the original are each rebound into the same closed context and called on six input chunks:

| chunk | inputs |
|---|---|
| `typed` | the v1 profiles (ints, strings, lists, ...), so v2 sees at least what v1 saw |
| `callsite` | up to 10 argument lists taken from real call sites of the define in its repo; an argument is kept only if it is a literal, quoted data, a pure constructor call or a top-level name |
| `boundary` | up to 14 edge values per inferred argument kind (0, -1, huge ints, "", one-char strings, '(), nested lists, ...) |
| `random` | 12 inputs seeded by the define name (deterministic across runs) |
| `shape` | (v3) up to 24 record-shaped inputs for list-like parameters and globals: lists of records whose layout is read off how the context takes records apart (`list-ref r K`, `car`/`cadr`/`caddr`, `hash-ref r "key"`), field 0 in unsorted / ascending / descending / duplicate orders, crossed with numeric pivots (4, 7, 0) on the other numeric or untyped arguments; globals are `set!` before the call. Closes the v2 gap where a global initialised to `(list)` (e.g. `*events*`) was only ever probed with flat lists |
| `limits` | (v4) up to 36 probes derived from the **original** body: for every integer constant C a parameter (or a `let` alias of `(string-length p)` / `(length p)` / `(vector-length p)`) is compared with by `< > <= >= =`, that parameter at C-1 / C / C+1 (strings, lists, vectors are built at that size with `string-repeat` / `make-list` / `make-vector`, so oversized inputs never appear as program text; sizes above 2,000,000 are skipped); string literals the body compares a parameter with (`string=?`, `equal?`): the literal, the literal + `x`, `""`; parameters tested by a type predicate (`string?`, `list?`, `hash?`, ...): `0`, `-1`, `""`, `(list)`, `#f`, `(hash)`. Error branches live behind these constants and guards, and the line compare already counts error vs non-error as a difference (the original `ERR` vs a returned value is a `fail`). Closes the v3 gap where a fill dropped `(if (> (string-length key) 9999) (error ...) #f)` and still passed |

In `boundary` and `random` up to 3 top-level `define` variables the body reads are also changed with
`set!`, and their values after the call are printed (`@@W<i>:<name>`) next to the result (`@@R<i>`).
The original runs twice; lines that differ between those two runs are nondeterministic and ignored.
A chunk that crashes is retried in groups of 3.

Verdict: any differing line is `fail` (`first_diff` is recorded). Otherwise the fill passes only with
signal: at least one non-error result line **and** at least 2 distinct outputs from the original. No
signal is `no-signal` with `why` = `all-err`, `nothing-ran`, `constant-output`, `variadic` or
`hole-not-found`, and the row is `KEEP_WEAK`. A body identical to the original is `pass:exact`.

`--rejudge-behavior` re-runs the current gate on stored rows before a round is written.
`python3 scripts/rejudge_behavior.py <round-dir> --repo-root <sources>` re-judges a committed round
(v2 rounds or old `accepted.jsonl` batches) without touching it and writes a new write-once directory
`data/synth/rejudge/<gate>/<round>/` with `verdicts.jsonl` (one row per fill: old label, new label and the full v2 `behavior` record with
status, why, first_diff), `summary.json` (counts of same/down/up and every transition) and `manifest.json`
(file sha256s, source round, command).

`synth_store.py expand` overlays the newest gate's verdicts (numeric version order) by default: a fill whose
new label is `ROLLBACK` is dropped from `accepted`, other label changes are applied and recorded as
`verify.rejudge = {gate, old, new}`. Verdicts match rows on `(id, meta.origin)` because the id alone repeats in batch1 (same-named defines in different files). Committed round files are never rewritten; `--rejudge none` gives the raw round.

## Resume and quota

`--state-dir` (keep it outside `data/`) holds the frozen candidate list (`cands.jsonl`), one line per
finished define (`done.jsonl`, fsync'd), and `runs.jsonl`. Rerunning the same command skips finished
defines; defines with an `INFRA` row run again. On MiniMax 2056 ("Token Plan 用量上限") the run stops
without burning the remaining candidates (exit 6); `--write-partial` writes the finished defines as a round.

## Offline cleaning (`behavior-v5`) and tiers (#97)

`behavior-v5` adds a static audit to the differential gate: string literals, numeric constants,
string-vs-symbol keys, called-function sets (dropped/extra calls), mutation targets (`set!`,
`hash-set!`, `vector-set!`) and free symbol changes, plus output capture for display/log side
effects.  Offline re-judging (`scripts/rejudge_behavior.py`) writes one verdict per judged fill
into `data/synth/rejudge/behavior-v5/<round>/verdicts.jsonl` and assigns a tier:

- `keep_strong` (`KEEP`): exact gold body, or behavior pass with a clean static audit.
- `keep_weak` (`KEEP_WEAK`): no behavior signal (all-err / constant-output / nothing-ran).
- `keep_suspect` (`KEEP_SUSPECT`): behavior pass but literal/call/mutation/symbol diff flagged.
- `rollback` (`ROLLBACK`): behavior fail or not applied.

`scripts/synth_store.py expand` overlays the newest gate (numeric version); SFT export drops
`KEEP_WEAK` / `KEEP_SUSPECT` from positives and can write them separately with `--weak-out`.
Aggregate evidence is in `data/synth/rejudge/behavior-v5/report.json`.

## Repair tasks, sampling and DPO pairs (#98, #99)

`--tasks repair` with `--repair-pool <jsonl>` (built by `scripts/repair_tasks.py`) poses
`bad function + symptom-only intent -> repair rebind`.  Symptoms come from differential probes;
gold is the original function.  The judge uses the v5 tier rules; no behavior signal never counts
as a strong positive.

`--samples N` (default 1) samples each prompt N times per round with temperatures from
`--sample-temperatures` (recorded as `meta.prompt_id`, `meta.sample_index`, `meta.sample_params`).
`scripts/export_dpo.py` extracts same-prompt `{system, prompt, chosen, rejected}` pairs where
chosen is `keep_strong` and rejected is another attempt of the same prompt; pairs are checked
against the frozen repair eval for zero overlap.

## Unified system prompt

One prompt is shared by synth generation, SFT export and eval baselines:
`scripts/prompt.py` (`SYSTEM_CONTRACT.strip() + "\n" + EXAMPLE`).  Its sha256 is recorded in
round summaries, export manifests, eval baselines and `data/synth/rejudge/behavior-v5/report.json`.

## Frozen eval exclusion

`scripts/synth.py build_pool` excludes any candidate whose target or context define matches
a define key (name + normalized body) from `eval/repair/*/eval.jsonl` (all frozen versions).
A post-freeze training round (m4-r28) contaminated two v1 eval defines; v1 is kept unchanged,
`eval/repair/contamination-report.json` records the contamination, and
`eval/repair/v2/eval.jsonl` is a clean 218-row freeze. Future synth rounds are filtered
automatically so training data cannot reuse eval defines.

## Runner-focused pool (m4-r37+, 2026-12-15)

- `scripts/synth.py` prefilters candidates against prior rounds and frozen eval target keys
  (`name`, normalized body) before closure/cap. `--per-repo-cap 0` scans every unused define.
- `scripts/synth.py --dry-run-pool` prints per-repo `defines`, `unused`, `skipped_prior`,
  `skipped_eval`, `closed`, `kept_after_dedup`, `selected`; evidence saved in
  `data/synth/m4-r37-pool-dry-run.json`.
- m4-r37+ focus scan on latest `aura-runner` main (`858a9ac`): 1315 defines, 859 unused after
  prior/frozen-eval filter, 201 closed and kept after eval-context filter.
- `scripts/eval_repair.py:bugfix_rows` scans the whole commit history touching `*.aura` (not
  only first-parent, not only last N) with configurable `max_commits`/`max_rows` (0 = all);
  `scripts/repair_tasks.py --bugfix-only` mines repair tasks from history without injection and
  excludes all frozen eval versions.
- Host pin is latest nightly `352ffdd77` (`pins/aura-host.json`, `pins/aura-host-synth-nightly.json`).
