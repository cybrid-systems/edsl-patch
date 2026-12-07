# synth m4-r16（MiniMax-M4，Aura nightly 588e2fde8，部分轮，behavior-v4）

- 教师：`MiniMax-M4`。宿主：`pins/aura-host.json`（nightly 588e2fde8）。fill 行为门禁 behavior-v4。
- 候选池：同 19 个公开仓库 HEAD，`--per-repo-cap 120`，seed 71；冻结 401 个候选，去掉已做过的 891（r1–r15 的 attempts、batch1、pilot1）和 10 个重复。与 r1–r15 零重叠。
- **只跑完了 55 / 360 个 define**：约 20:58（UTC+8）MiniMax Token Plan 返回 2056「用量上限」（20:00 窗口约 46 分钟用完）。
  另有 2 个 define 只有中间状态（INFRA，不进本轮）。用 `--write-partial` 写出已完成部分，本轮出现在 10 个仓库。下一轮用新输出目录（本目录 write-once），窗口重置后再跑。
- 以 nice 15、8 个并发运行（跑过 2 次，墙钟约 40 分钟）；220 次调用，186,822 prompt + 653,854 completion tokens。

| 任务 | n | 判定内 | 通过 | 通过率 | 标签 |
|---|---|---|---|---|---|
| locate | 55 | 55 | 45 | 0.82 | KEEP 45 / ROLLBACK 10 |
| deps | 55 | 55 | 48 | 0.87 | KEEP 48 / ROLLBACK 7 |
| fill | 55 | 55 | 30 | 0.55 | KEEP 17 / KEEP_WEAK 13 / ROLLBACK 25 |

- 165 条轨迹：KEEP 110、KEEP_WEAK 13、ROLLBACK 42；accepted 123 条（KEEP 110 + KEEP_WEAK 13）。没有 DROP。
- accepted 按仓库：aura-pad 29、aura-runner 27、aura-agents 22、aura-perf 19、aura-kernel-sink 6、aura-rl-sutton 5、aura-rocks 5、aura-memory 4、aura-starter-kits 3、aura-redis 3。
- fill 通过数（判定内）按仓库：aura-pad 7/14、aura-runner 6/11、aura-perf 6/8、aura-agents 4/10、aura-rl-sutton 2/2、aura-rocks 2/2、aura-memory 1/2、aura-starter-kits 1/1、aura-redis 1/1、aura-kernel-sink 0/4。
- fill 通过率逐轮（判定内；r1–r9 为 v3，r10–r16 为 v4）：0.61、0.59、0.56、0.58、0.65、0.66、0.70、0.57、0.62、0.56、0.61、0.65、0.62、0.64、0.81、**0.55**。本轮样本只有 55 个 define，0.55 略低于近期区间，不宜单独当作趋势。
- 失败原因：locate schema 9、body-changed 1；deps schema 4、deps-mismatch 2、body-changed 1；fill behavior-diff 17、host-reject 7、schema 1。
- fill KEEP_WEAK 13：无可比信号（全部调用报错 7、原函数输出恒定 5、可变参数 1）。7 条 fill 与原实现等价（`kind: exact`）。
- 抽查：
  - 123 条 accepted 在同一宿主上全部重放 apply 通过；attempt id 无重复；与 m4-r1..r15 的 accepted 零重叠。
  - behavior-v4 重放已 apply 的 47 条 fill：判定全部不变（KEEP 17、KEEP_WEAK 13、ROLLBACK 17）。
  - 不含 API key、机器绝对路径或客户数据。
