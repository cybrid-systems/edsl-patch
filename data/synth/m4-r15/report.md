# synth m4-r15（MiniMax-M4，Aura nightly 588e2fde8，部分轮，behavior-v4）

- 教师：`MiniMax-M4`。宿主：`pins/aura-host.json`（nightly 588e2fde8）。fill 行为门禁 behavior-v4。
- 候选池：同 19 个公开仓库 HEAD，`--per-repo-cap 120`，seed 69；冻结 423 个候选，去掉已做过的 869（r1–r14 的 attempts、batch1、pilot1）和 10 个重复。与 r1–r14 零重叠。
- **只跑完了 48 / 360 个 define**：约 15:50（UTC+8）MiniMax Token Plan 返回 2056「用量上限」（15:00 窗口约 40 分钟用完，本轮 API 响应偏慢）。
  另有 3 个 define 只有中间状态（INFRA，不进本轮）。用 `--write-partial` 写出已完成部分，本轮出现在 8 个仓库。下一轮用新输出目录（本目录 write-once），窗口重置后再跑。
- 以 nice 15、8 个并发运行（跑过 2 次，墙钟约 39 分钟）；192 次调用，178,756 prompt + 510,124 completion tokens。

| 任务 | n | 判定内 | 通过 | 通过率 | 标签 |
|---|---|---|---|---|---|
| locate | 48 | 48 | 40 | 0.83 | KEEP 40 / ROLLBACK 8 |
| deps | 48 | 48 | 38 | 0.79 | KEEP 38 / ROLLBACK 10 |
| fill | 48 | 48 | 39 | 0.81 | KEEP 17 / KEEP_WEAK 22 / ROLLBACK 9 |

- 144 条轨迹：KEEP 95、KEEP_WEAK 22、ROLLBACK 27；accepted 117 条（KEEP 95 + KEEP_WEAK 22）。没有 DROP。
- accepted 按仓库：aura-pad 28、aura-agents 23、aura-rocks 19、aura-runner 18、aura-rl-sutton 11、aura-perf 8、aura-redis 6、aura-kernel-sink 4。
- fill 通过数（判定内）按仓库：aura-pad 10/11、aura-rocks 7/8、aura-agents 7/9、aura-runner 6/7、aura-perf 3/4、aura-rl-sutton 3/4、aura-redis 2/3、aura-kernel-sink 1/2。
- fill 通过率逐轮（判定内；r1–r9 为 v3，r10–r15 为 v4）：0.61、0.59、0.56、0.58、0.65、0.66、0.70、0.57、0.62、0.56、0.61、0.65、0.62、0.64、**0.81**。本轮样本只有 48 个 define，0.81 偏高，不宜单独当作趋势。
- 失败原因：locate schema 7、body-changed 1；deps schema 7、body-changed 2、deps-mismatch 1；fill behavior-diff 4、host-reject 2、schema 2、not-rebind 1。
- fill KEEP_WEAK 22：无可比信号（全部调用报错 11、原函数输出恒定 9、可变参数 2）。5 条 fill 与原实现等价（`kind: exact`）。
- 抽查：
  - 117 条 accepted 在同一宿主上全部重放 apply 通过；attempt id 无重复；与 m4-r1..r14 的 accepted 零重叠。
  - behavior-v4 重放已 apply 的 43 条 fill：判定全部不变（KEEP 17、KEEP_WEAK 22、ROLLBACK 4）。
  - 不含 API key、机器绝对路径或客户数据。
