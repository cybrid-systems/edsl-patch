# synth m4-r22（MiniMax-M4，Aura nightly 588e2fde8，部分轮，behavior-v4）

- 教师：`MiniMax-M4`。宿主：`pins/aura-host.json`（nightly 588e2fde8）。fill 行为门禁 behavior-v4。
- 候选池：同 19 个公开仓库 HEAD，`--per-repo-cap 120`，seed 83；冻结 247 个候选，去掉已做过的 1052（r1–r21 的 attempts、batch1、pilot1）和 3 个重复。与 r1–r21 零重叠。
- **只跑完了 74 / 247 个 define**：MiniMax Token Plan 返回 2056「用量上限」。另有 3 个 define 只有中间状态（INFRA，不进本轮）。用 `--write-partial` 写出已完成部分，本轮出现在 8 个仓库。下一轮用新输出目录（本目录 write-once），窗口重置后再跑。
- 以 nice 15、8 个并发运行（跑过 2 次，墙钟约 40 分钟）；290 次调用，251,073 prompt + 736,775 completion tokens。

| 任务 | n | 判定内 | 通过 | 通过率 | 标签 |
|---|---|---|---|---|---|
| locate | 74 | 72 | 60 | 0.83 | KEEP 60 / ROLLBACK 12 / DROP 2 |
| deps | 74 | 72 | 61 | 0.85 | KEEP 61 / ROLLBACK 11 / DROP 2 |
| fill | 74 | 72 | 50 | 0.69 | KEEP 23 / KEEP_WEAK 27 / ROLLBACK 22 / DROP 2 |

- 222 条轨迹：KEEP 144、KEEP_WEAK 27、ROLLBACK 45、DROP 6；accepted 171 条（KEEP 144 + KEEP_WEAK 27）。
- accepted 按仓库：aura-runner 52、aura-agents 41、aura-pad 35、aura-rl-sutton 13、aura-perf 12、aura-rocks 10、aura-redis 5、aura-memory 3。
- fill 通过数（判定内）按仓库：aura-runner 13/21、aura-agents 12/17、aura-pad 10/15、aura-rl-sutton 5/7、aura-rocks 4/4、aura-perf 3/6、aura-memory 2/2、aura-redis 1/2。
- fill 通过率逐轮（判定内；r1–r9 为 v3，r10–r22 为 v4）：0.61、0.59、0.56、0.58、0.65、0.66、0.70、0.57、0.62、0.56、0.61、0.65、0.62、0.64、0.81、0.55、0.61、0.62、0.59、0.56、0.60、**0.69**。
- 失败原因：locate schema 11、wrong-target 1；deps schema 8、deps-mismatch 2、body-changed 1；fill behavior-diff 16、host-reject 4、truncated 1、schema 1。describe-failed 各任务 2（DROP）。
- fill KEEP_WEAK 27：无可比信号（全部调用报错 14、原函数输出恒定 13）。7 条 fill 与原实现等价（`kind: exact`）。
- 抽查：
  - 171 条 accepted 在同一宿主上全部重放 apply 通过；attempt id 无重复；与 m4-r1..r21 的 accepted 零重叠。
  - behavior-v4 重放已 apply 的 66 条 fill：判定全部不变（KEEP 23、KEEP_WEAK 27、ROLLBACK 16）。
  - 不含 API key、机器绝对路径或客户数据。
