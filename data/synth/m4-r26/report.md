# synth m4-r26（MiniMax-M4，Aura nightly 588e2fde8，部分轮，behavior-v4）

- 教师：`MiniMax-M4`。宿主：`pins/aura-host.json`（nightly 588e2fde8）。fill 行为门禁 behavior-v4。
- 候选池：同 19 个公开仓库 HEAD，`--per-repo-cap 120`，seed 90；冻结 166 个候选，排除 r1–r25 的 attempts、batch1、pilot1（排除文件逐个作为参数传入）。与 r1–r25 零重叠。
- **只跑完了 157 / 166 个 define**：生成从 12-13 21:10 开始；夜间 box 多次挂起/恢复导致 MiniMax 连接僵死、请求读超时（单次延迟被拉长到数小时），12-14 09:27 与 10:14 两次从 state-dir 续跑（已完成 define 不丢）；12-14 10:48 MiniMax Token Plan 返回 2056「用量上限」。另有 3 个 define 只有中间状态（INFRA，不进本轮），6 个 define 未开始。用 `--write-partial` 写出已完成部分，本轮出现在 8 个仓库。下一轮用新输出目录（本目录 write-once），窗口重置后再跑。
- 以 nice 15、8 个并发运行；619 次调用，547,938 prompt + 2,012,880 completion tokens。

| 任务 | n | 判定内 | 通过 | 通过率 | 标签 |
|---|---|---|---|---|---|
| locate | 156 | 153 | 130 | 0.85 | KEEP 130 / ROLLBACK 23 / DROP 3 |
| deps | 156 | 153 | 117 | 0.76 | KEEP 117 / ROLLBACK 36 / DROP 3 |
| fill | 156 | 153 | 87 | 0.57 | KEEP 45 / KEEP_WEAK 42 / ROLLBACK 66 / DROP 3 |

- 468 条轨迹：KEEP 292、KEEP_WEAK 42、ROLLBACK 125、DROP 9；accepted 334 条（KEEP 292 + KEEP_WEAK 42）。
- accepted 按仓库：aura-runner 126、aura-pad 93、aura-agents 64、aura-rl-sutton 25、aura-perf 13、aura-rocks 10、aura-kernel-sink 2、aura-memory 1。
- fill 通过率逐轮（判定内；r1–r9 为 v3，r10–r26 为 v4）：0.61、0.59、0.56、0.58、0.65、0.66、0.70、0.57、0.62、0.56、0.61、0.65、0.62、0.64、0.81、0.55、0.61、0.62、0.59、0.56、0.60、0.69、0.66、0.62、0.66、**0.57**。
- 失败原因：locate schema 23、describe-failed 3；deps schema 22、deps-mismatch 10、body-changed 4、describe-failed 3；fill behavior-diff 27、host-reject 20、truncated 15、not-rebind 4、describe-failed 3。
- fill KEEP_WEAK 42：无可比信号。18 条 fill 与原实现等价（`kind: exact`）。
- 抽查：
  - 334 条 accepted 在同一宿主上全部重放 apply 通过；attempt id 无重复；与 m4-r1..r25、batch1、pilot1 的 accepted id 和 gold body 零重叠。
  - behavior-v4 重放已 apply 的 114 条 fill：判定全部不变（KEEP 45、KEEP_WEAK 42、ROLLBACK 27）。
  - 不含 API key、机器绝对路径或客户数据。
