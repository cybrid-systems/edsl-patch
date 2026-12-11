# synth m4-r25（MiniMax-M4，Aura nightly 588e2fde8，部分轮，behavior-v4）

- 教师：`MiniMax-M4`。宿主：`pins/aura-host.json`（nightly 588e2fde8）。fill 行为门禁 behavior-v4。
- 候选池：同 19 个公开仓库 HEAD，`--per-repo-cap 120`，seed 89；冻结 175 个候选，去掉已做过的 1126（r1–r24 的 attempts、batch1、pilot1）和 1 个重复。与 r1–r24 零重叠。
- **只跑完了 89 / 175 个 define**：生成从 12-09 15:12 开始，中途长时间很慢，直到 12-11 10:07 MiniMax Token Plan 返回 2056「用量上限」。另有 25 个 define 只有中间状态（INFRA，不进本轮）。用 `--write-partial` 写出已完成部分，本轮出现在 7 个仓库。下一轮用新输出目录（本目录 write-once），窗口重置后再跑。
- 以 nice 15、8 个并发运行（跑过 2 次）；350 次调用，297,028 prompt + 826,341 completion tokens。

| 任务 | n | 判定内 | 通过 | 通过率 | 标签 |
|---|---|---|---|---|---|
| locate | 89 | 87 | 73 | 0.84 | KEEP 73 / ROLLBACK 14 / DROP 2 |
| deps | 89 | 87 | 75 | 0.86 | KEEP 75 / ROLLBACK 12 / DROP 2 |
| fill | 89 | 87 | 57 | 0.66 | KEEP 31 / KEEP_WEAK 26 / ROLLBACK 30 / DROP 2 |

- 267 条轨迹：KEEP 179、KEEP_WEAK 26、ROLLBACK 56、DROP 6；accepted 205 条（KEEP 179 + KEEP_WEAK 26）。
- accepted 按仓库：aura-runner 67、aura-pad 65、aura-agents 44、aura-rl-sutton 14、aura-rocks 7、aura-perf 5、aura-redis 3。
- fill 通过数（判定内）按仓库：aura-pad 19/27、aura-runner 18/29、aura-agents 11/19、aura-rl-sutton 4/6、aura-rocks 3/3、aura-perf 1/2、aura-redis 1/2、aura-scm-agents 0/1。
- fill 通过率逐轮（判定内；r1–r9 为 v3，r10–r25 为 v4）：0.61、0.59、0.56、0.58、0.65、0.66、0.70、0.57、0.62、0.56、0.61、0.65、0.62、0.64、0.81、0.55、0.61、0.62、0.59、0.56、0.60、0.69、0.66、0.62、**0.66**。
- 失败原因：locate schema 12、describe-failed 2、not-rebind 1、wrong-target 1；deps schema 8、describe-failed 2、deps-mismatch 2、body-changed 1、not-rebind 1；fill behavior-diff 19、host-reject 7、schema 2、describe-failed 2、not-rebind 1、truncated 1。
- fill KEEP_WEAK 26：无可比信号（全部调用报错 10、原函数输出恒定 15、可变参数 1）。10 条 fill 与原实现等价（`kind: exact`）。
- 抽查：
  - 205 条 accepted 在同一宿主上全部重放 apply 通过；attempt id 无重复；与 m4-r1..r24、batch1、pilot1 的 accepted id 和 gold body 零重叠。
  - behavior-v4 重放已 apply 的 76 条 fill：判定全部不变（KEEP 31、KEEP_WEAK 26、ROLLBACK 19）。
  - 不含 API key、机器绝对路径或客户数据。
