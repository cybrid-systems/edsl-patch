# synth m4-r24（MiniMax-M4，Aura nightly 588e2fde8，部分轮，behavior-v4）

- 教师：`MiniMax-M4`。宿主：`pins/aura-host.json`（nightly 588e2fde8）。fill 行为门禁 behavior-v4。
- 候选池：同 19 个公开仓库 HEAD，`--per-repo-cap 120`，seed 87；冻结 193 个候选，去掉已做过的 1108（r1–r23 的 attempts、batch1、pilot1）和 1 个重复。与 r1–r23 的 gold body 零重叠。
- **只跑完了 69 / 193 个 define**：约 10:52（UTC+8）MiniMax Token Plan 返回 2056「用量上限」。另有 3 个 define 只有中间状态（INFRA，不进本轮）。用 `--write-partial` 写出已完成部分，本轮出现在 9 个仓库。下一轮用新输出目录（本目录 write-once），窗口重置后再跑。
- 以 nice 15、8 个并发运行（跑过 2 次，墙钟约 37 分钟）；273 次调用，232,802 prompt + 766,535 completion tokens。

| 任务 | n | 判定内 | 通过 | 通过率 | 标签 |
|---|---|---|---|---|---|
| locate | 69 | 68 | 60 | 0.88 | KEEP 60 / ROLLBACK 8 / DROP 1 |
| deps | 69 | 68 | 54 | 0.79 | KEEP 54 / ROLLBACK 14 / DROP 1 |
| fill | 69 | 68 | 42 | 0.62 | KEEP 25 / KEEP_WEAK 17 / ROLLBACK 26 / DROP 1 |

- 207 条轨迹：KEEP 139、KEEP_WEAK 17、ROLLBACK 48、DROP 3；accepted 156 条（KEEP 139 + KEEP_WEAK 17）。
- accepted 按仓库：aura-runner 55、aura-pad 42、aura-agents 25、aura-rl-sutton 14、aura-rocks 7、aura-perf 6、aura-kernel-sink 3、aura-kernel-agents 2、aura-memory 2。
- fill 通过数（判定内）按仓库：aura-runner 16/21、aura-pad 10/19、aura-agents 8/12、aura-rl-sutton 5/6、aura-perf 1/4、aura-rocks 1/3、aura-kernel-sink 1/1、aura-kernel-agents 0/1、aura-memory 0/1。
- fill 通过率逐轮（判定内；r1–r9 为 v3，r10–r24 为 v4）：0.61、0.59、0.56、0.58、0.65、0.66、0.70、0.57、0.62、0.56、0.61、0.65、0.62、0.64、0.81、0.55、0.61、0.62、0.59、0.56、0.60、0.69、0.66、**0.62**。
- 失败原因：locate schema 8、describe-failed 1；deps schema 10、body-changed 2、deps-mismatch 2、describe-failed 1；fill behavior-diff 12、truncated 7、host-reject 5、not-rebind 1、schema 1、describe-failed 1。
- fill KEEP_WEAK 17：无可比信号（原函数输出恒定 10、全部调用报错 7）。7 条 fill 与原实现等价（`kind: exact`）。
- 抽查：
  - 156 条 accepted 在同一宿主上全部重放 apply 通过；attempt id 无重复；与 m4-r1..r23 的 accepted 零重叠。
  - behavior-v4 重放已 apply 的 54 条 fill：判定全部不变（KEEP 25、KEEP_WEAK 17、ROLLBACK 12）。
  - 不含 API key、机器绝对路径或客户数据。
