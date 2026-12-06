# synth m4-r11（MiniMax-M4，Aura nightly 588e2fde8，部分轮，behavior-v4）

- 教师：`MiniMax-M4`。宿主：`pins/aura-host.json`（nightly 588e2fde8）。fill 行为门禁 behavior-v4。
- 候选池：同 19 个公开仓库 HEAD，`--per-repo-cap 120`，seed 61；冻结 598 个候选，去掉已做过的 682（r1–r10 的 attempts、batch1、pilot1）和 22 个重复。与 r1–r10 零重叠。
- **只跑完了 89 / 360 个 define**：约 20:50（UTC+8）MiniMax Token Plan 返回 2056「用量上限」（20:00 窗口约 50 分钟用完）。
  另有 0 个 define 只有中间状态。用 `--write-partial` 写出已完成部分，本轮出现在 14 个仓库。下一轮用新输出目录（本目录 write-once），窗口重置后再跑。
- 以 nice 15、8 个并发运行（跑过 2 次，墙钟约 39 分钟）；350 次调用，281,340 prompt + 946,613 completion tokens。

| 任务 | n | 判定内 | 通过 | 通过率 | 标签 |
|---|---|---|---|---|---|
| locate | 89 | 87 | 70 | 0.80 | KEEP 70 / ROLLBACK 17 / DROP 2 |
| deps | 89 | 87 | 75 | 0.86 | KEEP 75 / ROLLBACK 12 / DROP 2 |
| fill | 89 | 87 | 53 | 0.61 | KEEP 23 / KEEP_WEAK 30 / ROLLBACK 34 / DROP 2 |

- 267 条轨迹：KEEP 168、KEEP_WEAK 30、ROLLBACK 63、DROP 6；accepted 198 条（KEEP 168 + KEEP_WEAK 30）。
- accepted 按仓库：aura-pad 44、aura-runner 31、aura-agents 28、aura-perf 26、aura-rocks 25、aura-rl-sutton 11、aura-redis 10、aura-memory 7、aura-kernel-sink 5、aura-aima 3、aura-eda-agents 2、aura-starter-kits 2、aura-harness 2、aura-scm-agents 2。
- fill 通过数（判定内）按仓库：aura-pad 12/17、aura-runner 10/15、aura-perf 9/12、aura-rocks 7/10、aura-agents 4/15、aura-rl-sutton 5/5、aura-redis 2/5、aura-memory 2/3、aura-kernel-sink 1/2、aura-aima 1/1、aura-eda-agents 0/1、aura-starter-kits 0/1、aura-harness 0/1、aura-scm-agents 0/1。
- fill 通过率逐轮（判定内；r1–r9 为 v3，r10、r11 为 v4）：0.61、0.59、0.56、0.58、0.65、0.66、0.70、0.57、0.62、0.56、**0.61**。
- 失败原因：locate schema 16、body-changed 1；deps schema 9、deps-mismatch 2、body-changed 1；fill behavior-diff 18、host-reject 12、truncated 2、schema 2。describe-failed 各任务 2（DROP）。
- fill KEEP_WEAK 30：无可比信号（全部调用报错 18、原函数输出恒定 11、可变参数 1）。10 条 fill 与原实现等价（`kind: exact`）。
- 抽查：
  - 198 条 accepted 在同一宿主上全部重放 apply 通过；attempt id 无重复；与 m4-r1..r10 的 accepted 零重叠。
  - behavior-v4 重放已 apply 的 71 条 fill：判定全部不变（KEEP 23、KEEP_WEAK 30、ROLLBACK 18）。
  - 不含 API key、机器绝对路径或客户数据。
