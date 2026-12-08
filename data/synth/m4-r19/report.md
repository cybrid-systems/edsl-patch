# synth m4-r19（MiniMax-M4，Aura nightly 588e2fde8，部分轮，behavior-v4）

- 教师：`MiniMax-M4`。宿主：`pins/aura-host.json`（nightly 588e2fde8）。fill 行为门禁 behavior-v4。
- 候选池：同 19 个公开仓库 HEAD，`--per-repo-cap 120`，seed 77；冻结 355 个候选，去掉已做过的 941（r1–r18 的 attempts、batch1、pilot1）和 6 个重复。与 r1–r18 零重叠。
- **只跑完了 79 / 355 个 define**：约 11:01（UTC+8）MiniMax Token Plan 返回 2056「用量上限」（10:00 窗口约 45 分钟用完）。
  另有 2 个 define 只有中间状态（INFRA，不进本轮）。用 `--write-partial` 写出已完成部分，本轮出现在 9 个仓库。下一轮用新输出目录（本目录 write-once），窗口重置后再跑。
- 以 nice 15、8 个并发运行（跑过 2 次，墙钟约 42 分钟）；313 次调用，263,238 prompt + 866,963 completion tokens。

| 任务 | n | 判定内 | 通过 | 通过率 | 标签 |
|---|---|---|---|---|---|
| locate | 79 | 78 | 68 | 0.87 | KEEP 68 / ROLLBACK 10 / DROP 1 |
| deps | 79 | 78 | 71 | 0.91 | KEEP 71 / ROLLBACK 7 / DROP 1 |
| fill | 79 | 78 | 46 | 0.59 | KEEP 23 / KEEP_WEAK 23 / ROLLBACK 32 / DROP 1 |

- 237 条轨迹：KEEP 162、KEEP_WEAK 23、ROLLBACK 49、DROP 3；accepted 185 条（KEEP 162 + KEEP_WEAK 23）。
- accepted 按仓库：aura-runner 40、aura-pad 39、aura-agents 29、aura-rocks 24、aura-rl-sutton 23、aura-perf 17、aura-redis 8、aura-kernel-sink 3、aura-memory 2。
- fill 通过数（判定内）按仓库：aura-runner 9/19、aura-pad 9/16、aura-agents 8/11、aura-rocks 7/10、aura-rl-sutton 6/10、aura-perf 3/8、aura-redis 2/3、aura-memory 1/1、aura-kernel-sink 1/1。
- fill 通过率逐轮（判定内；r1–r9 为 v3，r10–r19 为 v4）：0.61、0.59、0.56、0.58、0.65、0.66、0.70、0.57、0.62、0.56、0.61、0.65、0.62、0.64、0.81、0.55、0.61、0.62、**0.59**。
- 失败原因：locate schema 9、wrong-target 1；deps schema 4、body-changed 2、deps-mismatch 1；fill behavior-diff 22、host-reject 6、not-rebind 2、truncated 1、schema 1。describe-failed 各任务 1（DROP）。
- fill KEEP_WEAK 23：无可比信号（全部调用报错 9、原函数输出恒定 13、没跑出结果 1）。13 条 fill 与原实现等价（`kind: exact`）。
- 抽查：
  - 185 条 accepted 在同一宿主上全部重放 apply 通过；attempt id 无重复；与 m4-r1..r18 的 accepted 零重叠。
  - behavior-v4 重放已 apply 的 68 条 fill：判定全部不变（KEEP 23、KEEP_WEAK 23、ROLLBACK 22）。
  - 不含 API key、机器绝对路径或客户数据。
