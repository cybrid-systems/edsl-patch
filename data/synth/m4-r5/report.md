# synth m4-r5（MiniMax-M4，Aura nightly 588e2fde8，部分轮，behavior-v3）

- 教师：`MiniMax-M4`。宿主：`pins/aura-host.json`（nightly 588e2fde8）。fill 行为门禁 behavior-v3。
- 候选池：同 19 个公开仓库 HEAD；剔除与 batch1 / pilot1 / m4-r1..r4 重复的 226 个、池内重复 8 个之后，剩 333 个候选
  （`pool_candidates` 是去重后的数字），全部冻结（seed 37，与前四轮零重叠）。这是候选池里剩下的全部。
- **只跑完了 102 / 333 个 define**：10:37（UTC+8）MiniMax Token Plan 返回 2056「用量上限」（10:00–15:00 窗口用完）。
  用 `--write-partial` 写出已完成部分；还有 231 个 define 未跑。本轮出现在 15 个仓库。
- 耗时约 27 分钟，402 次调用，322,630 prompt + 1,131,692 completion tokens（按行统计）。

| 任务 | n | 通过 | 通过率 | 标签 |
|---|---|---|---|---|
| locate | 102 | 81 | 0.81（判定内 81/100） | KEEP 81 / ROLLBACK 19 / DROP 2 |
| deps | 102 | 84 | 0.84（判定内 84/100） | KEEP 84 / ROLLBACK 16 / DROP 2 |
| fill | 102 | 65 | 0.65（判定内 65/100） | KEEP 29 / KEEP_WEAK 36 / ROLLBACK 35 / DROP 2 |

- 306 条轨迹：KEEP 194、KEEP_WEAK 36、ROLLBACK 70、DROP 6（2 个 define 的 describe 失败，没有出题）；accepted 230 条。
- 失败原因：locate schema 16、not-rebind 2、body-changed 1；deps schema 9、deps-mismatch 4、body-changed 2、not-rebind 1；
  fill behavior-diff 24、host-reject 9、truncated 1、not-rebind 1。
- fill KEEP_WEAK 36：无可比信号（全部调用报错 16、原函数输出恒定 20）。13 条 fill 与原实现等价（`kind: exact`）。
- 抽查：
  - 230 条 accepted 在同一宿主上全部重放 apply 通过；id 无重复；与 m4-r1..r4 的 define 零重叠。
  - behavior-v3 重放 89 条已 apply 的 fill：判定全部不变（`data/synth/rejudge/behavior-v3/m4-r5/`）。
  - 不含 API key、机器绝对路径或客户数据。
  - 人工看了 3 条 KEEP fill：`perf:squash`、`perf:ends-colon?`（aura-perf）与原实现等价，多出 `char->integer` 包装但各探针输出一致；
    `run-runs`（aura-rl-sutton）只是把 `if` 分支对调，但有效比较只有 8 次（`typed` 块 0 次），信号偏弱。

展开为自包含样本（默认叠加最新重判）：`python3 scripts/synth_store.py expand data/synth/m4-r5`。
