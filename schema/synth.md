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

## Behavior gate signal

A fill whose body differs from the original passes only if the probes give signal: at least one profile
ran without error **and** the original printed more than one distinct value across all probes. A
constant-output original (`behavior.why = constant-output`) is `no-signal`, so the row is `KEEP_WEAK`.
`--rejudge-behavior` re-runs the current gate on stored rows before a round is written.

## Resume and quota

`--state-dir` (keep it outside `data/`) holds the frozen candidate list (`cands.jsonl`), one line per
finished define (`done.jsonl`, fsync'd), and `runs.jsonl`. Rerunning the same command skips finished
defines; defines with an `INFRA` row run again. On MiniMax 2056 ("Token Plan 用量上限") the run stops
without burning the remaining candidates (exit 6); `--write-partial` writes the finished defines as a round.
