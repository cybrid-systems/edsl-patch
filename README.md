# edsl-patch

Post-training data for [Aura](https://github.com/cybrid-systems/aura) — 失败喂下一轮: the current model proposes one EDSL patch, Aura keeps or rolls it back, and that trajectory trains the next proposer.

## The loop

1. The current model proposes one mutation: name-based queries, then one `rebind` (or a `refuse`).
2. Aura applies it and runs tests. The outcome is KEEP or ROLLBACK.
3. The trajectory is stored whole: the proposal, the apply result, the fail reason, and whether it was kept.
4. KEEP with passing tests becomes SFT. A failure that has a better correction becomes a DPO pair, or a negative. Failures are clustered and backfilled.
5. Training is a small LoRA. The backend is mlx-lm LoRA / QLoRA on Apple Silicon (M5 Ultra): SFT now, DPO-style later. Upstream mlx-lm has no DPO trainer ([ml-explore/mlx-lm#417](https://github.com/ml-explore/mlx-lm/pull/417) closed unmerged).
6. A frozen Aura regression set is the promotion gate. An adapter is kept only when that set shows no regression. Then the loop repeats.

Rows are chat JSONL. Train with `mask_prompt=true` so the loss falls on the proposal. A few hundred clean trajectories are the quality bar. Start on Qwen to prove the pipe, or on DeepSeek V4.1 Flash (MLX 4-bit).

That flywheel is the goal. What runs today collects and labels traces: git diffs of public Aura programs, a MiniMax teacher, and the rewrite seeds in `catalog/`. Checked-in work stops at those labeled traces. Training and promotion are still ahead of this tree.

## Install

Python 3. Tests and the collector use the standard library.

Aura nightly is the intended host. Its install is one script, and the rolling image is `ghcr.io/cybrid-systems/aura:nightly`:

```sh
curl -fsSL https://raw.githubusercontent.com/cybrid-systems/aura/main/install.sh | sh
```

```sh
docker run --rm -v "$PWD:/w" -w /w ghcr.io/cybrid-systems/aura:nightly main.aura
```

The collector runs the build recorded in [`pins/aura-host.json`](pins/aura-host.json): Aura nightly `588e2fde8` (an ancestor of Aura main), the release tarball by sha256 or `ghcr.io/cybrid-systems/aura:588e2fde8` by digest. For the tarball, `AURA_BIN` is `<unpacked>/bin/aura`; the pin checks `libexec/aura`, the launcher and `rt/`. The identity-control baseline on this host is in [`data/pipeline/host-588e2fde8-identity`](data/pipeline/host-588e2fde8-identity/report.md). Batches before it (`batch1`, `batch2`) ran on Aura `133d701`. Synth batch1 and pilot1 read [`pins/aura-host-synth.json`](pins/aura-host-synth.json), whose `aura_sha` is unknown; synth rounds from `m4-r1` on run on Aura nightly `588e2fde8` ([`pins/aura-host-synth-nightly.json`](pins/aura-host-synth-nightly.json)).

## Quick start

From a checkout of this repo:

```sh
python3 -m unittest discover -s tests
```

With that pinned binary on `AURA_BIN` (or `--aura-bin`):

```sh
python3 -m scripts.pipeline selftest
python3 -m scripts.pipeline collect --repo <path> --out <dir> --export
```

`selftest` prints one JSON object and exits 0 when the pin matches and the keep-gate passes. `collect` writes `<dir>/report.json` with KEEP, ROLLBACK, the gates, and `export_allowed`. `--export` writes `sft.jsonl` when every blocking gate passes. Training and promotion have no command here.

## What a patch is

One answer is one JSON array. One or more queries (`find`, `def-use`, `root`, by name), then one `rebind` or a `refuse`. `fill` is legal only for a template already registered on the host. `rebind.body` is a single `(lambda …)` form. Host apply does not call a model: `set-code`, then the queries, then `mutate:rebind`. Export is chat JSONL, and the assistant message is that array.

```json
[
  {"kind": "query", "op": "find", "name": "f"},
  {"kind": "query", "op": "def-use", "name": "f"},
  {"kind": "synthesis", "op": "rebind", "name": "f", "body": "(lambda (x) (if (< x 0) (* x -1) x))", "summary": "abs"}
]
```

## What this is not

- Not Aura. Aura is an AI-native Lisp — 代码自己进化: running code proposes new source, `evo:trial` keeps or rolls it back, no restart.
- Not control-policy data. `skip`, `persist`, `restore`, `yield`, and `heal` are not training targets.
- Not live `synthesize:define`.

## Trajectories

Trajectory JSONL is tracked and committed. Success and failure are both first-class: KEEP and ROLLBACK, accepted rows and failed attempts.

- `data/raw/`
- synth `accepted.jsonl` and `attempts.jsonl`; from `m4-r1` on one write-once directory per round with shared `contexts.jsonl` ([schema/synth.md](schema/synth.md)). The synth teacher defaults to `MiniMax-M4`.
- pipeline collect output: `units.jsonl`, `labeled.jsonl`, `train.jsonl`, `eval.jsonl`, `negatives-train.jsonl`, `negatives-eval.jsonl`, `sft.jsonl`, including under `runs/` when that is the collect out dir
- rollout hops

Weights and checkpoints stay out of git (`checkpoints/`, `*.pt`, `*.safetensors`, `*.bin`). The secret and absolute-path export gates still apply. Do not commit API keys.

## Learn more

- [Patch sequence](schema/patch.md)
- [Sample record](schema/sample.md)
- [Host apply](schema/apply.md)
- [Collection pipeline](schema/pipeline.md)
- [Git harvest](schema/collect.md)
- [Rollout record](schema/rollout.md)
- [Synth rounds](schema/synth.md)
- [Legacy control traces](schema/trace.md)

## License

Apache License 2.0
