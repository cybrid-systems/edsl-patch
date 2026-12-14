# Frozen real-repair eval v1 (#95)

- rows: 220, sha256 `370838017b03bc5ea62fe92a1fd47fb6f7058daa9e5915968a32e9b1d039e010`
- repos: aura-agents, aura-arena, aura-coder, aura-eac, aura-evolve, aura-film, aura-fx, aura-harness, aura-insight, aura-kernel-sink, aura-loading-prototype, aura-pad, aura-perf, aura-pg, aura-quant, aura-redis, aura-rl-sutton, aura-rocks, aura-rogue, aura-runner, aura-tetris, aura-type-pet
- sources: {'bugfix': 21, 'injection': 199}
- host: Aura `588e2fde86f3` (linux-arm64)
- training define-key intersection: 0

Rows: bad/before context + symptom-only intent + gold rebind patch + strict-apply/differential probe judge.
The older 13-row eval at `data/pipeline/host-588e2fde8-identity/eval.jsonl` is retained, not overwritten;
it is superseded for repair measurement by this frozen set.
