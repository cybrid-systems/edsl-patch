# synth m4-r23（MiniMax-M4，Aura nightly 588e2fde8，部分轮，behavior-v4）

- 教师：`MiniMax-M4`。宿主：`pins/aura-host.json`（nightly 588e2fde8）。fill 行为门禁 behavior-v4。
- 候选池：同 19 个公开仓库 HEAD，`--per-repo-cap 120`，seed 85；冻结 215 个候选，去掉已做过的 1086（r1–r22 的 attempts、batch1、pilot1）和 1 个重复。与 r1–r22 零重叠。
- **只跑完了 89 / 215 个 define**：约 09:25（UTC+8）MiniMax Token Plan 返回 2056「用量上限」。另有 2 个 define 只有中间状态（INFRA，不进本轮）。用 `--write-partial` 写出已完成部分，本轮出现在 7 个仓库。下一轮用新输出目录（本目录 write-once），窗口重置后再跑。
- 以 nice 15、8 个并发运行（跑过 2 次，墙钟约 37 分钟）；347 次调用，307,923 prompt + 893,053 completion tokens。

| 任务 | n | 判定内 | 通过 | 通过率 | 标签 |
|---|---|---|---|---|---|
| locate | 89 | 86 | 72 | 0.84 | KEEP 72 / ROLLBACK 14 / DROP 3 |
| deps | 89 | 86 | 76 | 0.88 | KEEP 76 / ROLLBACK 10 / DROP 3 |
| fill | 89 | 86 | 57 | 0.66 | KEEP 34 / KEEP_WEAK 23 / ROLLBACK 29 / DROP 3 |

- 267 条轨迹：KEEP 182、KEEP_WEAK 23、ROLLBACK 53、DROP 9；accepted 205 条（KEEP 182 + KEEP_WEAK 23）。
- accepted 按仓库：aura-runner 67、aura-pad 50、aura-agents 43、aura-rl-sutton 31、aura-perf 10、aura-rocks 3、aura-kernel-sink 1。
- fill 通过数（判定内）按仓库：aura-runner 25/28、aura-rl-sutton 10/12、aura-pad 10/23、aura-agents 9/20、aura-perf 2/4、aura-rocks 1/1、aura-kernel-sink 0/1。
- fill 通过率逐轮（判定内；r1–r9 为 v3，r10–r23 为 v4）：0.61、0.59、0.56、0.58、0.65、0.66、0.70、0.57、0.62、0.56、0.61、0.65、0.62、0.64、0.81、0.55、0.61、0.62、0.59、0.56、0.60、0.69、**0.66**。
- 失败原因：locate schema 13、body-changed 1；deps schema 6、body-changed 2、deps-mismatch 2；fill behavior-diff 20、host-reject 5、truncated 3、not-rebind 1。describe-failed 各任务 3（DROP）。
- fill KEEP_WEAK 23：无可比信号（全部调用报错 7、原函数输出恒定 14、可变参数 2）。10 条 fill 与原实现等价（`kind: exact`）。
- 抽查：
  - 205 条 accepted 在同一宿主上全部重放 apply 通过；attempt id 无重复；与 m4-r1..r22 的 accepted 零重叠。
  - behavior-v4 重放已 apply 的 77 条 fill：判定全部不变（KEEP 34、KEEP_WEAK 23、ROLLBACK 20）。
  - 不含 API key、机器绝对路径或客户数据。
