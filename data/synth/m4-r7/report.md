# synth m4-r7（MiniMax-M4，Aura nightly 588e2fde8，部分轮，behavior-v3）

- 教师：`MiniMax-M4`。宿主：`pins/aura-host.json`（nightly 588e2fde8）。fill 行为门禁 behavior-v3。
- 候选池：同 19 个公开仓库 HEAD；剔除与 batch1 / pilot1 / m4-r1..r6 重复的 275 个、池内重复 7 个之后，剩 285 个候选
  （`pool_candidates` 是去重后的数字），全部冻结（seed 43，与前六轮零重叠）。比 NOTES 里估的 225 个多，是因为冻结时 r6 没跑的部分之外
  还有 r6 池子里没入选的候选。
- **只跑完了 70 / 285 个 define**：22:26（UTC+8）MiniMax Token Plan 返回 2056「用量上限」（20:00–00:00 窗口用完）。
  脚本等在途调用收尾，总墙钟约 63 分钟；另有 2 个 define 只写了中间状态（INFRA，不进本轮），和其余未跑的一起留给下一轮。
  用 `--write-partial` 写出已完成部分；还有 215 个 define 未跑。本轮出现在 14 个仓库。
- 280 次调用，245,848 prompt + 721,418 completion tokens（按行统计）。

| 任务 | n | 通过 | 通过率 | 标签 |
|---|---|---|---|---|
| locate | 70 | 53 | 0.76 | KEEP 53 / ROLLBACK 17 |
| deps | 70 | 54 | 0.77 | KEEP 54 / ROLLBACK 16 |
| fill | 70 | 49 | 0.70 | KEEP 18 / KEEP_WEAK 31 / ROLLBACK 21 |

- 210 条轨迹：KEEP 125、KEEP_WEAK 31、ROLLBACK 54；accepted 156 条；没有 DROP。
- 失败原因：locate schema 17；deps schema 8、deps-mismatch 6、body-changed 2；fill behavior-diff 13、host-reject 7、schema 1。
- fill KEEP_WEAK 31：无可比信号（全部调用报错 19、原函数输出恒定 12）。4 条 fill 与原实现等价（`kind: exact`）。
- 抽查：
  - 156 条 accepted 在同一宿主上全部重放 apply 通过；attempt id 无重复；与 m4-r1..r6 的 define 零重叠。
  - behavior-v3 重放 62 条已 apply 的 fill：判定全部不变（`data/synth/rejudge/behavior-v3/m4-r7/`）。
  - 不含 API key、机器绝对路径或客户、恒东数据。
  - 人工看了 3 条 KEEP fill：`perf:say-each`（改成非尾递归，但探针里行为一致）、`perf:report-cct-rows`（shape 块 24 次一致）没问题；
    `pad:vi-quit-name`（aura-pad）把 `let` 里的变量内联，多调用一次 `pad:em-other-dirty`，是否有副作用门禁看不到，有效比较较少（typed 1 / callsite 1），信号偏弱。

展开为自包含样本（默认叠加最新重判）：`python3 scripts/synth_store.py expand data/synth/m4-r7`。
