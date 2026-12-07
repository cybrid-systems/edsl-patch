# synth m4-r14（MiniMax-M4，Aura nightly 588e2fde8，部分轮，behavior-v4）

- 教师：`MiniMax-M4`。宿主：`pins/aura-host.json`（nightly 588e2fde8）。fill 行为门禁 behavior-v4。
- 候选池：同 19 个公开仓库 HEAD，`--per-repo-cap 120`，seed 67；冻结 476 个候选，去掉已做过的 813（r1–r13 的 attempts、batch1、pilot1）和 13 个重复。与 r1–r13 零重叠。
- **只跑完了 77 / 360 个 define**：约 10:56（UTC+8）MiniMax Token Plan 返回 2056「用量上限」（10:00 窗口约 45 分钟用完）。
  没有中间状态的 define。用 `--write-partial` 写出已完成部分，本轮出现在 10 个仓库。下一轮用新输出目录（本目录 write-once），窗口重置后再跑。
- 以 nice 15、8 个并发运行（跑过 2 次，墙钟约 40 分钟）；308 次调用，259,492 prompt + 724,531 completion tokens。

| 任务 | n | 判定内 | 通过 | 通过率 | 标签 |
|---|---|---|---|---|---|
| locate | 77 | 77 | 62 | 0.81 | KEEP 62 / ROLLBACK 15 |
| deps | 77 | 77 | 69 | 0.90 | KEEP 69 / ROLLBACK 8 |
| fill | 77 | 77 | 49 | 0.64 | KEEP 22 / KEEP_WEAK 27 / ROLLBACK 28 |

- 231 条轨迹：KEEP 153、KEEP_WEAK 27、ROLLBACK 51；accepted 180 条（KEEP 153 + KEEP_WEAK 27）。没有 DROP。
- accepted 按仓库：aura-runner 38、aura-pad 31、aura-rl-sutton 26、aura-agents 25、aura-perf 22、aura-rocks 13、aura-memory 8、aura-insight 7、aura-redis 7、aura-harness 3。
- fill 通过数（判定内）按仓库：aura-runner 12/16、aura-perf 8/9、aura-agents 7/11、aura-rl-sutton 7/11、aura-pad 6/14、aura-rocks 2/6、aura-memory 2/3、aura-insight 2/3、aura-redis 2/3、aura-harness 1/1。
- fill 通过率逐轮（判定内；r1–r9 为 v3，r10–r14 为 v4）：0.61、0.59、0.56、0.58、0.65、0.66、0.70、0.57、0.62、0.56、0.61、0.65、0.62、**0.64**。
- 失败原因：locate schema 15；deps schema 4、deps-mismatch 3、body-changed 1；fill behavior-diff 20、host-reject 6、schema 2。
- fill KEEP_WEAK 27：无可比信号（全部调用报错 14、原函数输出恒定 12、可变参数 1）。8 条 fill 与原实现等价（`kind: exact`）。
- 抽查：
  - 180 条 accepted 在同一宿主上全部重放 apply 通过；attempt id 无重复；与 m4-r1..r13 的 accepted 零重叠。
  - behavior-v4 重放已 apply 的 69 条 fill：判定全部不变（KEEP 22、KEEP_WEAK 27、ROLLBACK 20）。
  - 不含 API key、机器绝对路径或客户数据。
