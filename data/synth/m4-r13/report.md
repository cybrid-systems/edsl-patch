# synth m4-r13（MiniMax-M4，Aura nightly 588e2fde8，部分轮，behavior-v4）

- 教师：`MiniMax-M4`。宿主：`pins/aura-host.json`（nightly 588e2fde8）。fill 行为门禁 behavior-v4。
- 候选池：同 19 个公开仓库 HEAD，`--per-repo-cap 120`，seed 65；冻结 489 个候选，去掉已做过的 802（r1–r12 的 attempts、batch1、pilot1）和 11 个重复。与 r1–r12 零重叠。
- **只跑完了 62 / 360 个 define**：约 05:54（UTC+8）MiniMax Token Plan 返回 2056「用量上限」（05:00 窗口约 45 分钟用完，本轮 API 响应偏慢）。
  另有 4 个 define 只有中间状态（INFRA，不进本轮）。用 `--write-partial` 写出已完成部分，本轮出现在 11 个仓库。下一轮用新输出目录（本目录 write-once），窗口重置后再跑。
- 以 nice 15、8 个并发运行（跑过 2 次，墙钟约 40 分钟）；245 次调用，176,253 prompt + 599,305 completion tokens。

| 任务 | n | 判定内 | 通过 | 通过率 | 标签 |
|---|---|---|---|---|---|
| locate | 62 | 61 | 47 | 0.77 | KEEP 47 / ROLLBACK 14 / DROP 1 |
| deps | 62 | 61 | 55 | 0.90 | KEEP 55 / ROLLBACK 6 / DROP 1 |
| fill | 62 | 61 | 38 | 0.62 | KEEP 23 / KEEP_WEAK 15 / ROLLBACK 23 / DROP 1 |

- 186 条轨迹：KEEP 125、KEEP_WEAK 15、ROLLBACK 43、DROP 3；accepted 140 条（KEEP 125 + KEEP_WEAK 15）。
- accepted 按仓库：aura-runner 32、aura-agents 27、aura-perf 18、aura-pad 16、aura-rl-sutton 15、aura-kernel-sink 12、aura-rocks 7、aura-redis 5、aura-memory 3、aura-scm-agents 3、aura-insight 2。
- fill 通过数（判定内）按仓库：aura-runner 10/14、aura-perf 6/7、aura-agents 5/13、aura-pad 5/7、aura-rl-sutton 3/7、aura-kernel-sink 3/5、aura-rocks 2/3、aura-redis 1/2、aura-memory 1/2、aura-insight 1/1、aura-scm-agents 1/1。
- fill 通过率逐轮（判定内；r1–r9 为 v3，r10–r13 为 v4）：0.61、0.59、0.56、0.58、0.65、0.66、0.70、0.57、0.62、0.56、0.61、0.65、**0.62**。
- 失败原因：locate schema 14；deps schema 5、body-changed 1；fill behavior-diff 17、host-reject 4、not-rebind 1、schema 1。describe-failed 各任务 1（DROP）。
- fill KEEP_WEAK 15：无可比信号（全部调用报错 7、原函数输出恒定 8）。4 条 fill 与原实现等价（`kind: exact`）。
- 抽查：
  - 140 条 accepted 在同一宿主上全部重放 apply 通过；attempt id 无重复；与 m4-r1..r12 的 accepted 零重叠。
  - behavior-v4 重放已 apply 的 55 条 fill：判定全部不变（KEEP 23、KEEP_WEAK 15、ROLLBACK 17）。
  - 不含 API key、机器绝对路径或客户数据。
