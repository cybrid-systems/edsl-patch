# synth m4-r6（MiniMax-M4，Aura nightly 588e2fde8，部分轮，behavior-v3）

- 教师：`MiniMax-M4`。宿主：`pins/aura-host.json`（nightly 588e2fde8）。fill 行为门禁 behavior-v3。
- 候选池：同 19 个公开仓库 HEAD；剔除与 batch1 / pilot1 / m4-r1..r5 重复的 242 个、池内重复 4 个之后，剩 321 个候选
  （`pool_candidates` 是去重后的数字），全部冻结（seed 41，与前五轮零重叠）。这是候选池里剩下的全部。
- **只跑完了 96 / 321 个 define**：15:33（UTC+8）MiniMax Token Plan 返回 2056「用量上限」（15:00–20:00 窗口用完，周额度剩约 56%）。
  用 `--write-partial` 写出已完成部分；还有 225 个 define 未跑。本轮出现在 14 个仓库。
- 耗时约 26 分钟，384 次调用，319,464 prompt + 1,023,673 completion tokens（按行统计）。

| 任务 | n | 通过 | 通过率 | 标签 |
|---|---|---|---|---|
| locate | 96 | 76 | 0.79 | KEEP 76 / ROLLBACK 20 |
| deps | 96 | 80 | 0.83 | KEEP 80 / ROLLBACK 16 |
| fill | 96 | 63 | 0.66 | KEEP 27 / KEEP_WEAK 36 / ROLLBACK 33 |

- 288 条轨迹：KEEP 183、KEEP_WEAK 36、ROLLBACK 69；accepted 219 条；没有 DROP。
- 失败原因：locate schema 17、body-changed 3；deps schema 11、body-changed 3、deps-mismatch 2；
  fill behavior-diff 14、host-reject 12、schema 4、truncated 2、not-rebind 1。
- fill KEEP_WEAK 36：无可比信号（全部调用报错 21、原函数输出恒定 14、变参函数 1）。10 条 fill 与原实现等价（`kind: exact`）。
- 抽查：
  - 219 条 accepted 在同一宿主上全部重放 apply 通过；attempt id 无重复；与 m4-r1..r5 的 define 零重叠。
  - behavior-v3 重放 77 条已 apply 的 fill：判定全部不变（`data/synth/rejudge/behavior-v3/m4-r6/`）。
  - 不含 API key、机器绝对路径或客户、恒东数据。
  - 人工看了 3 条 KEEP fill：`sort-rows`（aura-insight）只改了变量名；`perf:profile-fingerprint`（aura-perf）多读了一个符号键 `'nodes`，shape 块 12 次有效比较一致；
    `show-v`（aura-rl-sutton）是只打印的函数，门禁只比较返回值而不比较标准输出，有效比较仅 5 次，KEEP 对这类纯副作用 fill 偏乐观。

展开为自包含样本（默认叠加最新重判）：`python3 scripts/synth_store.py expand data/synth/m4-r6`。
