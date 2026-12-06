# synth m4-r12（MiniMax-M4，Aura nightly 588e2fde8，部分轮，behavior-v4）

- 教师：`MiniMax-M4`。宿主：`pins/aura-host.json`（nightly 588e2fde8）。fill 行为门禁 behavior-v4。
- 候选池：同 19 个公开仓库 HEAD，`--per-repo-cap 120`，seed 63；冻结 539 个候选，去掉已做过的 746（r1–r11 的 attempts、batch1、pilot1）和 17 个重复。与 r1–r11 零重叠。
- **只跑完了 102 / 360 个 define**：约 00:56（UTC+8）MiniMax Token Plan 返回 2056「用量上限」（00:00 窗口约 40 分钟用完）。
  没有中间状态的 define。用 `--write-partial` 写出已完成部分，本轮出现在 11 个仓库。下一轮用新输出目录（本目录 write-once），窗口重置后再跑。
- 以 nice 15、8 个并发运行（跑过 2 次，第一次因 shell 展开错误立即失败、未调用 API；墙钟约 38 分钟）；405 次调用，328,600 prompt + 1,118,122 completion tokens。

| 任务 | n | 判定内 | 通过 | 通过率 | 标签 |
|---|---|---|---|---|---|
| locate | 102 | 101 | 84 | 0.83 | KEEP 84 / ROLLBACK 17 / DROP 1 |
| deps | 102 | 101 | 88 | 0.87 | KEEP 88 / ROLLBACK 13 / DROP 1 |
| fill | 102 | 101 | 66 | 0.65 | KEEP 36 / KEEP_WEAK 30 / ROLLBACK 35 / DROP 1 |

- 306 条轨迹：KEEP 208、KEEP_WEAK 30、ROLLBACK 65、DROP 3；accepted 238 条（KEEP 208 + KEEP_WEAK 30）。
- accepted 按仓库：aura-rl-sutton 44、aura-perf 41、aura-runner 38、aura-pad 34、aura-agents 34、aura-kernel-sink 16、aura-rocks 15、aura-memory 8、aura-insight 3、aura-redis 3、aura-harness 2。
- fill 通过数（判定内）按仓库：aura-rl-sutton 14/20、aura-perf 10/17、aura-agents 10/16、aura-runner 10/15、aura-pad 7/15、aura-kernel-sink 4/7、aura-rocks 5/6、aura-memory 3/3、aura-insight 1/1、aura-redis 1/1、aura-harness 1/1。
- fill 通过率逐轮（判定内；r1–r9 为 v3，r10–r12 为 v4）：0.61、0.59、0.56、0.58、0.65、0.66、0.70、0.57、0.62、0.56、0.61、**0.65**。
- 失败原因：locate schema 15、body-changed 1、not-rebind 1；deps schema 9、deps-mismatch 3、body-changed 1；fill behavior-diff 18、host-reject 13、truncated 4。describe-failed 各任务 1（DROP）。
- fill KEEP_WEAK 30：无可比信号（全部调用报错 17、原函数输出恒定 12、可变参数 1）。10 条 fill 与原实现等价（`kind: exact`）。
- 抽查：
  - 238 条 accepted 在同一宿主上全部重放 apply 通过；attempt id 无重复；与 m4-r1..r11 的 accepted 零重叠。
  - behavior-v4 重放已 apply 的 84 条 fill：判定全部不变（KEEP 36、KEEP_WEAK 30、ROLLBACK 18）。
  - 不含 API key、机器绝对路径或客户数据。
