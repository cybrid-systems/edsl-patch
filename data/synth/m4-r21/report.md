# synth m4-r21（MiniMax-M4，Aura nightly 588e2fde8，部分轮，behavior-v4）

- 教师：`MiniMax-M4`。宿主：`pins/aura-host.json`（nightly 588e2fde8）。fill 行为门禁 behavior-v4。
- 候选池：同 19 个公开仓库 HEAD，`--per-repo-cap 120`，seed 81；冻结 293 个候选，去掉已做过的 1007（r1–r20 的 attempts、batch1、pilot1）和 2 个重复。与 r1–r20 零重叠。
- **只跑完了 79 / 293 个 define**：MiniMax Token Plan 返回 2056「用量上限」。另有 1 个 define 只有中间状态（INFRA，不进本轮）。用 `--write-partial` 写出已完成部分，本轮出现在 10 个仓库。下一轮用新输出目录（本目录 write-once），窗口重置后再跑。
- 以 nice 15、8 个并发运行（跑过 2 次，墙钟约 41 分钟）；313 次调用，284,449 prompt + 831,450 completion tokens。

| 任务 | n | 判定内 | 通过 | 通过率 | 标签 |
|---|---|---|---|---|---|
| locate | 79 | 78 | 70 | 0.90 | KEEP 70 / ROLLBACK 8 / DROP 1 |
| deps | 79 | 78 | 62 | 0.79 | KEEP 62 / ROLLBACK 16 / DROP 1 |
| fill | 79 | 78 | 47 | 0.60 | KEEP 28 / KEEP_WEAK 19 / ROLLBACK 31 / DROP 1 |

- 237 条轨迹：KEEP 160、KEEP_WEAK 19、ROLLBACK 55、DROP 3；accepted 179 条（KEEP 160 + KEEP_WEAK 19）。
- accepted 按仓库：aura-pad 45、aura-runner 44、aura-agents 29、aura-rl-sutton 22、aura-perf 21、aura-rocks 5、aura-memory 5、aura-harness 3、aura-aima 3、aura-redis 2。
- fill 通过数（判定内）按仓库：aura-runner 13/20、aura-pad 10/20、aura-rl-sutton 7/10、aura-agents 6/13、aura-perf 6/8、aura-memory 2/2、aura-rocks 1/2、aura-harness 1/1、aura-aima 1/1、aura-redis 0/2。
- fill 通过率逐轮（判定内；r1–r9 为 v3，r10–r21 为 v4）：0.61、0.59、0.56、0.58、0.65、0.66、0.70、0.57、0.62、0.56、0.61、0.65、0.62、0.64、0.81、0.55、0.61、0.62、0.59、0.56、**0.60**。
- 失败原因：locate schema 7、body-changed 1；deps schema 11、deps-mismatch 4、body-changed 1；fill behavior-diff 25、host-reject 6。describe-failed 各任务 1（DROP）。
- fill KEEP_WEAK 19：无可比信号（全部调用报错 7、原函数输出恒定 11、没跑出结果 1）。2 条 fill 与原实现等价（`kind: exact`）。
- 抽查：
  - 179 条 accepted 在同一宿主上全部重放 apply 通过；attempt id 无重复；与 m4-r1..r20 的 accepted 零重叠。
  - behavior-v4 重放已 apply 的 72 条 fill：判定全部不变（KEEP 28、KEEP_WEAK 19、ROLLBACK 25）。
  - 不含 API key、机器绝对路径或客户数据。
