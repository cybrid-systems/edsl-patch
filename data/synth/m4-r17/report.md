# synth m4-r17（MiniMax-M4，Aura nightly 588e2fde8，部分轮，behavior-v4）

- 教师：`MiniMax-M4`。宿主：`pins/aura-host.json`（nightly 588e2fde8）。fill 行为门禁 behavior-v4。
- 候选池：同 19 个公开仓库 HEAD，`--per-repo-cap 120`，seed 73；冻结 401 个候选，去掉已做过的 895（r1–r16 的 attempts、batch1、pilot1）和 6 个重复。与 r1–r16 零重叠。
- **只跑完了 57 / 360 个 define**：约 01:00（UTC+8）MiniMax Token Plan 返回 2056「用量上限」（00:00 窗口约 47 分钟用完）。
  另有 2 个 define 只有中间状态（INFRA，不进本轮）。用 `--write-partial` 写出已完成部分，本轮出现在 12 个仓库。下一轮用新输出目录（本目录 write-once），窗口重置后再跑。
- 以 nice 15、8 个并发运行（跑过 2 次，墙钟约 42 分钟）；225 次调用，187,892 prompt + 661,645 completion tokens。

| 任务 | n | 判定内 | 通过 | 通过率 | 标签 |
|---|---|---|---|---|---|
| locate | 57 | 56 | 47 | 0.84 | KEEP 47 / ROLLBACK 9 / DROP 1 |
| deps | 57 | 56 | 40 | 0.71 | KEEP 40 / ROLLBACK 16 / DROP 1 |
| fill | 57 | 56 | 34 | 0.61 | KEEP 12 / KEEP_WEAK 22 / ROLLBACK 22 / DROP 1 |

- 171 条轨迹：KEEP 99、KEEP_WEAK 22、ROLLBACK 47、DROP 3；accepted 121 条（KEEP 99 + KEEP_WEAK 22）。
- accepted 按仓库：aura-runner 30、aura-pad 23、aura-agents 19、aura-rl-sutton 17、aura-rocks 11、aura-perf 8、aura-memory 3、aura-redis 3、aura-scm-agents 3、aura-kernel-sink 2、aura-typeplay 1、aura-harness 1。
- fill 通过数（判定内）按仓库：aura-runner 10/13、aura-rl-sutton 6/8、aura-pad 4/11、aura-agents 4/9、aura-rocks 3/5、aura-perf 3/3、aura-kernel-sink 1/2、aura-memory 1/1、aura-scm-agents 1/1、aura-harness 1/1、aura-redis 0/2、aura-typeplay 0/1。
- fill 通过率逐轮（判定内；r1–r9 为 v3，r10–r17 为 v4）：0.61、0.59、0.56、0.58、0.65、0.66、0.70、0.57、0.62、0.56、0.61、0.65、0.62、0.64、0.81、0.55、**0.61**。本轮样本只有 57 个 define，不宜单独当作趋势。
- 失败原因：locate schema 8、body-changed 1；deps schema 9、deps-mismatch 6、body-changed 1；fill behavior-diff 11、host-reject 10、schema 1。describe-failed 各任务 1（DROP）。
- fill KEEP_WEAK 22：无可比信号（全部调用报错 11、原函数输出恒定 11）。4 条 fill 与原实现等价（`kind: exact`）。
- 抽查：
  - 121 条 accepted 在同一宿主上全部重放 apply 通过；attempt id 无重复；与 m4-r1..r16 的 accepted 零重叠。
  - behavior-v4 重放已 apply 的 45 条 fill：判定全部不变（KEEP 12、KEEP_WEAK 22、ROLLBACK 11）。
  - 不含 API key、机器绝对路径或客户数据。
