# synth m4-r18（MiniMax-M4，Aura nightly 588e2fde8，部分轮，behavior-v4）

- 教师：`MiniMax-M4`。宿主：`pins/aura-host.json`（nightly 588e2fde8）。fill 行为门禁 behavior-v4。
- 候选池：同 19 个公开仓库 HEAD，`--per-repo-cap 120`，seed 75；冻结 374 个候选，去掉已做过的 922（r1–r17 的 attempts、batch1、pilot1）和 6 个重复。与 r1–r17 零重叠。
- **只跑完了 67 / 360 个 define**：约 08:15（UTC+8）MiniMax Token Plan 返回 2056「用量上限」（05:00 窗口约 40 分钟用完）。
  另有 1 个 define 只有中间状态（INFRA，不进本轮）。用 `--write-partial` 写出已完成部分，本轮出现在 8 个仓库。下一轮用新输出目录（本目录 write-once），窗口重置后再跑。
- 以 nice 15、8 个并发运行（跑过 2 次，第一次因 shell 展开错误立即失败、未调用 API；墙钟约 40 分钟）；262 次调用，231,182 prompt + 836,384 completion tokens。

| 任务 | n | 判定内 | 通过 | 通过率 | 标签 |
|---|---|---|---|---|---|
| locate | 67 | 65 | 53 | 0.82 | KEEP 53 / ROLLBACK 12 / DROP 2 |
| deps | 67 | 65 | 50 | 0.77 | KEEP 50 / ROLLBACK 15 / DROP 2 |
| fill | 67 | 65 | 40 | 0.62 | KEEP 19 / KEEP_WEAK 21 / ROLLBACK 25 / DROP 2 |

- 201 条轨迹：KEEP 122、KEEP_WEAK 21、ROLLBACK 52、DROP 6；accepted 143 条（KEEP 122 + KEEP_WEAK 21）。
- accepted 按仓库：aura-runner 41、aura-agents 26、aura-pad 25、aura-perf 17、aura-rl-sutton 17、aura-rocks 10、aura-memory 5、aura-harness 2。
- fill 通过数（判定内）按仓库：aura-runner 14/17、aura-rl-sutton 6/8、aura-pad 6/12、aura-perf 5/10、aura-agents 4/13、aura-rocks 3/4、aura-memory 2/2、aura-harness 0/1。
- fill 通过率逐轮（判定内；r1–r9 为 v3，r10–r18 为 v4）：0.61、0.59、0.56、0.58、0.65、0.66、0.70、0.57、0.62、0.56、0.61、0.65、0.62、0.64、0.81、0.55、0.61、**0.62**。
- 失败原因：locate schema 11、body-changed 1；deps schema 10、deps-mismatch 4、body-changed 1；fill behavior-diff 16、host-reject 7、truncated 1、schema 1。describe-failed 各任务 2（DROP）。
- fill KEEP_WEAK 21：无可比信号（全部调用报错 10、原函数输出恒定 9、可变参数 2）。4 条 fill 与原实现等价（`kind: exact`）。
- 抽查：
  - 143 条 accepted 在同一宿主上全部重放 apply 通过；attempt id 无重复；与 m4-r1..r17 的 accepted 零重叠。
  - behavior-v4 重放已 apply 的 56 条 fill：判定全部不变（KEEP 19、KEEP_WEAK 21、ROLLBACK 16）。
  - 不含 API key、机器绝对路径或客户数据。
