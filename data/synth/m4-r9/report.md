# synth m4-r9（MiniMax-M4，Aura nightly 588e2fde8，部分轮，behavior-v3）

- 教师：`MiniMax-M4`。宿主：`pins/aura-host.json`（nightly 588e2fde8）。fill 行为门禁 behavior-v3。
- 候选池：同 19 个公开仓库 HEAD。**每轮的候选池大小是 567 − prior − dup**：每个仓库按本轮种子随机取最多 40 个「闭合」候选
  （19 个仓库合计固定 567 个），**之后**才减去已做过的。本轮 567 − 317 − 1 = 249，全部冻结（seed 53，与前八轮零重叠）。
  r5–r9 的候选数 333 / 321 / 285 / 261 / 249 都是这个公式，波动只是每轮随机样本里「已做过」的个数不同，
  不是 nightly 或源码变了，也不是失败的 define 被重新加入。真正的剩余总量远大于任何一轮的池：符合筛选条件的 define 共 6340 个
  （aura-runner 1318、aura-pad 1270、aura-agents 796、aura-perf 563、aura-memory 534 …），已做约 644（r1–r8）+ 60（本轮）+ batch1 286 + pilot1 18。
  下一轮应把 `--per-repo-cap` 调大（如 120）。
- **只跑完了 60 / 249 个 define**：10:50（UTC+8）MiniMax Token Plan 返回 2056「用量上限」（10:00–15:00 窗口用完）。
  另有 2 个 define 只有中间状态（INFRA，不进本轮）。用 `--write-partial` 写出已完成部分。本池里还有 189 个 define 未跑。本轮出现在 14 个仓库。
- 为了和同机的 Aura 构建任务共用机器，以 nice 15、8 个并发运行；240 次调用，206,815 prompt + 676,486 completion tokens（按行统计），墙钟约 44 分钟。

| 任务 | n | 通过 | 通过率 | 标签 |
|---|---|---|---|---|
| locate | 60 | 54 | 0.90 | KEEP 54 / ROLLBACK 6 |
| deps | 60 | 50 | 0.83 | KEEP 50 / ROLLBACK 10 |
| fill | 60 | 37 | 0.62 | KEEP 20 / KEEP_WEAK 17 / ROLLBACK 23 |

- 180 条轨迹：KEEP 124、KEEP_WEAK 17、ROLLBACK 39；accepted 141 条；没有 DROP。
- fill 通过率逐轮（判定内）：r1 0.61、r2 0.59、r3 0.56、r4 0.58、r5 0.65、r6 0.66、r7 0.70、r8 0.57、r9 0.62，在 0.56–0.70 之间波动，没有持续下降。
- 失败原因：locate schema 5、body-changed 1；deps body-changed 4、schema 5、deps-mismatch 1；fill behavior-diff 13、host-reject 7、truncated 1、not-rebind 1、schema 1。
- fill KEEP_WEAK 17：无可比信号（全部调用报错 3、原函数输出恒定 12、没跑出结果 2）。11 条 fill 与原实现等价（`kind: exact`）。
- 抽查：
  - 141 条 accepted 在同一宿主上全部重放 apply 通过；attempt id 无重复；与 m4-r1..r8 的 define 零重叠。
  - behavior-v3 重放 50 条已 apply 的 fill：判定全部不变（`data/synth/rejudge/behavior-v3/m4-r9/`）。
  - 不含 API key、机器绝对路径或客户、恒东数据。
  - 人工看了 3 条 KEEP fill：`cc-acc`、`per-m`（aura-rl-sutton）只是把条件分支对调，有效比较很少（typed 2 / boundary 3；per-m 的 typed、callsite 为 0），信号偏弱；
    `rk-entry-encode`（aura-rocks）漏掉了原实现对超长 key（>9999）、超长 value（>999999）抛错的检查，门禁没有构造这么长的字符串，所以判了 KEEP，这是偏乐观的误判。

展开为自包含样本（默认叠加最新重判）：`python3 scripts/synth_store.py expand data/synth/m4-r9`。
