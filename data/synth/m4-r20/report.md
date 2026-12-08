# synth m4-r20（MiniMax-M4，Aura nightly 588e2fde8，部分轮，behavior-v4）

- 教师：`MiniMax-M4`。宿主：`pins/aura-host.json`（nightly 588e2fde8）。fill 行为门禁 behavior-v4。
- 候选池：同 19 个公开仓库 HEAD，`--per-repo-cap 120`，seed 79；冻结 312 个候选，去掉已做过的 985（r1–r19 的 attempts、batch1、pilot1）和 5 个重复。与 r1–r19 零重叠。
- **只跑完了 104 / 312 个 define**：MiniMax Token Plan 返回 2056「用量上限」。没有中间状态的 define。用 `--write-partial` 写出已完成部分，本轮出现在 11 个仓库。下一轮用新输出目录（本目录 write-once），窗口重置后再跑。
- 以 nice 15、8 个并发运行（跑过 2 次，墙钟约 37 分钟）；416 次调用，343,037 prompt + 1,124,583 completion tokens。

| 任务 | n | 判定内 | 通过 | 通过率 | 标签 |
|---|---|---|---|---|---|
| locate | 104 | 104 | 92 | 0.88 | KEEP 92 / ROLLBACK 12 |
| deps | 104 | 104 | 79 | 0.76 | KEEP 79 / ROLLBACK 25 |
| fill | 104 | 104 | 58 | 0.56 | KEEP 30 / KEEP_WEAK 28 / ROLLBACK 46 |

- 312 条轨迹：KEEP 201、KEEP_WEAK 28、ROLLBACK 83；accepted 229 条（KEEP 201 + KEEP_WEAK 28）。没有 DROP。
- accepted 按仓库：aura-runner 60、aura-pad 55、aura-agents 33、aura-rl-sutton 28、aura-perf 24、aura-rocks 14、aura-redis 5、aura-memory 5、aura-aima 2、aura-scm-agents 2、aura-harness 1。
- fill 通过数（判定内）按仓库：aura-runner 17/27、aura-pad 11/27、aura-perf 7/10、aura-rl-sutton 7/13、aura-agents 7/14、aura-rocks 6/6、aura-redis 2/2、aura-memory 1/2、aura-harness 0/1、aura-aima 0/1、aura-scm-agents 0/1。
- fill 通过率逐轮（判定内；r1–r9 为 v3，r10–r20 为 v4）：0.61、0.59、0.56、0.58、0.65、0.66、0.70、0.57、0.62、0.56、0.61、0.65、0.62、0.64、0.81、0.55、0.61、0.62、0.59、**0.56**。
- 失败原因：locate schema 8、body-changed 4；deps schema 11、deps-mismatch 9、body-changed 5；fill behavior-diff 33、host-reject 11、truncated 2。
- fill KEEP_WEAK 28：无可比信号（全部调用报错 14、原函数输出恒定 13、可变参数 1）。14 条 fill 与原实现等价（`kind: exact`）。
- 抽查：
  - 229 条 accepted 在同一宿主上全部重放 apply 通过；attempt id 无重复；与 m4-r1..r19 的 accepted 零重叠。
  - behavior-v4 重放已 apply 的 91 条 fill：判定全部不变（KEEP 30、KEEP_WEAK 28、ROLLBACK 33）。
  - 不含 API key、机器绝对路径或客户数据。
