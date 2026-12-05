# synth m4-r4（MiniMax-M4，Aura nightly 588e2fde8，部分轮，behavior-v3）

- 教师：`MiniMax-M4`。宿主：`pins/aura-host.json`（nightly 588e2fde8）。fill 行为门禁 behavior-v3（含 `shape` 块）。
- 候选池：同 19 个公开仓库 HEAD；剔除与 batch1 / pilot1 / m4-r1 / m4-r2 / m4-r3 重复的 172 个、池内重复 13 个之后，
  剩 382 个候选（`pool_candidates` 是去重后的数字），取前 360 个（seed 31 冻结，与前三轮零重叠）。池里还剩 22 个没入选。
  （m4-r1..r3 的 report 把 `pool_candidates` 写成了去重前的数字，实际也是去重后的；数据文件本身没问题，不改。）
- **只跑完了 85 / 360 个 define**：08:22（UTC+8）MiniMax Token Plan 返回 2056「用量上限」（05:00–10:00 窗口用完，周额度剩约 69%）。
  用 `--write-partial` 写出已完成部分；冻结的 360 个里还有 275 个没跑，另有 22 个池内候选未入选。本轮出现在 15 个仓库。
- 耗时约 27 分钟，340 次调用，265,980 prompt + 974,762 completion tokens（按行统计）。

| 任务 | n | 通过 | 通过率 | 标签 |
|---|---|---|---|---|
| locate | 85 | 72 | 0.85 | KEEP 72 / ROLLBACK 13 |
| deps | 85 | 62 | 0.73 | KEEP 62 / ROLLBACK 23 |
| fill | 85 | 49 | 0.58 | KEEP 23 / KEEP_WEAK 26 / ROLLBACK 36 |

- 255 条轨迹：KEEP 157、KEEP_WEAK 26、ROLLBACK 72；accepted 183 条。
- 失败原因：locate schema 11、not-rebind 1、body-changed 1；deps schema 16、body-changed 4、deps-mismatch 2、not-rebind 1；
  fill behavior-diff 24、host-reject 8、truncated 2、schema 1、not-rebind 1。
- fill KEEP_WEAK 26：无可比信号（全部调用报错 13、原函数输出恒定 13）。7 条 fill 与原实现等价（`kind: exact`）。
- 抽查：
  - 183 条 accepted 在同一宿主上全部重放 apply 通过；id 无重复；与 m4-r1..r3 的 define 零重叠。
  - 用 `scripts/rejudge_behavior.py` 以 behavior-v3 重放 73 条已 apply 的 fill：判定全部不变（`data/synth/rejudge/behavior-v3/m4-r4/`）。
  - 不含 API key、机器绝对路径或客户数据。
  - 人工看了 3 条 KEEP fill：`bench-kernel`（aura-perf）与原实现等价（原实现的 `+ x x -x` 化简）；`pp:goto!`（aura-pad）把按键名换成字符码，
    每个调用都比较一致但只能说明在探针里行为相同；`replay`（aura-memory）信号偏弱（有效比较 2 / 1 / 1 次），KEEP 对它偏乐观。
- 修了一个工具问题：某个原函数会回显自己的 `aura` 路径，重判输出里带宿主路径被绝对路径门禁拒收；
  `rejudge_behavior.py` 现在写出前像 `synth.py` 一样把宿主路径换成 `<aura-host>`。

展开为自包含样本（默认叠加最新重判）：`python3 scripts/synth_store.py expand data/synth/m4-r4`。
