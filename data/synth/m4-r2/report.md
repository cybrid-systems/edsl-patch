# synth m4-r2（MiniMax-M4，Aura nightly 588e2fde8，部分轮）

- 教师：`MiniMax-M4`。宿主：`pins/aura-host.json`（nightly 588e2fde8，#65）。fill 行为门禁为 behavior-v2（#64）。
- 候选池：与 m4-r1 相同的 19 个公开仓库 HEAD，每仓上限 40，闭合候选 445 个；与 batch1 / pilot1 / m4-r1
  重复的 110 个、池内重复的 12 个已剔除；按 seed 23 冻结 360 个。
- **只跑完了 81 / 360 个 define**：20:53（UTC+8）MiniMax Token Plan 返回 2056「用量上限」（20:00 开始的窗口已用完，
  周额度剩约 82%）。用 `--write-partial` 写出已完成的 define；剩下 279 个候选留给新的一轮（按轮只写一次，不追加到本目录）。
  本轮出现在 14 个仓库。
- 耗时约 39 分钟，324 次调用，253,313 prompt + 855,722 completion tokens（按行统计）。

| 任务 | n | 通过 | 通过率 | 标签 |
|---|---|---|---|---|
| locate | 81 | 67 | 0.83 | KEEP 67 / ROLLBACK 14 |
| deps | 81 | 64 | 0.79 | KEEP 64 / ROLLBACK 17 |
| fill | 81 | 48 | 0.59 | KEEP 24 / KEEP_WEAK 24 / ROLLBACK 33 |

- 243 条轨迹：KEEP 155、KEEP_WEAK 24、ROLLBACK 64；accepted 179 条。
- 失败原因：locate schema 13、body-changed 1；deps schema 11、body-changed 5、deps-mismatch 1；
  fill behavior-diff 18、host-reject 10、truncated 3、not-rebind 2。
- fill 的 KEEP_WEAK 24 条：behavior-v2 门禁下没有可比信号（全部调用报错 11、原函数输出恒定 13）。6 条 fill 与原实现等价（exact）。
- 抽查：
  - 179 条 accepted 在同一宿主上全部重放 apply 通过（同时用改坏的 body 确认门禁会拒绝）；id 无重复。
  - 用 `scripts/rejudge_behavior.py` 以 behavior-v2 重放 66 条已 apply 的 fill：66 条判定全部不变
    （结果在 `data/synth/rejudge/behavior-v2/m4-r2/`）。
  - 81 个 define 与 m4-r1 无重叠；不含 API key；没有机器绝对路径。
- 已知小问题：6 条 exact fill 在 accepted 里的 `verify.test.gate` 写成了 `behavior-v1`（这些没跑行为门禁，
  `verify.synth.behavior.why` 为 `exact`）。代码已修正为 `kind: exact`，本轮数据按只写一次规则不改。

展开为自包含样本：`python3 scripts/synth_store.py expand data/synth/m4-r2`。
