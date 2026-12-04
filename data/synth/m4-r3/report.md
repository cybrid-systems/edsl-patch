# synth m4-r3（MiniMax-M4，Aura nightly 588e2fde8，部分轮）

- 教师：`MiniMax-M4`。宿主：`pins/aura-host.json`（nightly 588e2fde8）。fill 行为门禁 behavior-v2。
- 候选池：同 19 个公开仓库 HEAD，与 batch1 / pilot1 / m4-r1 / m4-r2 重复的 134 个、池内重复 12 个已剔除；
  按 seed 29 冻结 360 个（与 m4-r1、m4-r2 的 define 零重叠）。
- **只跑完了 90 / 360 个 define**：00:45（UTC+8）MiniMax Token Plan 返回 2056「用量上限」（00:00–05:00 窗口用完，
  周额度剩约 75%）。用 `--write-partial` 写出已完成部分；剩余 270 个候选留给新的一轮。本轮出现在 15 个仓库。
- 耗时约 31 分钟，360 次调用，291,651 prompt + 1,061,361 completion tokens（按行统计）。

| 任务 | n | 通过 | 通过率 | 标签 |
|---|---|---|---|---|
| locate | 90 | 72 | 0.80 | KEEP 72 / ROLLBACK 18 |
| deps | 90 | 70 | 0.78 | KEEP 70 / ROLLBACK 20 |
| fill | 90 | 50 | 0.56 | KEEP 20 / KEEP_WEAK 30 / ROLLBACK 40 |

- 270 条轨迹：KEEP 162、KEEP_WEAK 30、ROLLBACK 78；accepted 192 条。
- 失败原因：locate schema 16、not-rebind 2；deps schema 15、deps-mismatch 4、body-changed 1；
  fill behavior-diff 17、host-reject 13、truncated 6、schema 2、not-rebind 2。
- fill KEEP_WEAK 30：behavior-v2 下无可比信号（全部调用报错 15、原函数输出恒定 15）。8 条 fill 与原实现等价（`kind: exact`）。
- 抽查：
  - 192 条 accepted 在同一宿主上全部重放 apply 通过；id 无重复。
  - behavior-v2 重放 67 条已 apply 的 fill：判定全部不变（`data/synth/rejudge/behavior-v2/m4-r3/`）。
  - 不含 API key、机器绝对路径或客户数据。
  - 人工看了 2 条 KEEP fill：`kg-sanitize` 与原实现等价；`window-events`（aura-memory）语义不同——
    先 `reverse` 再扫描，遇到早于 `from` 的事件就停，与原实现的遍历方向相反，但门禁判了 pass。
    原因：上下文里 `*events*` 是空表，全局扰动没有构造出「首元素为时间戳的记录列表」，所以两边输出一样。
    这是 behavior-v2 对「记录列表型全局变量」覆盖不足的已知缺口，KEEP 标签对这类 fill 偏乐观。

展开为自包含样本：`python3 scripts/synth_store.py expand data/synth/m4-r3`。
