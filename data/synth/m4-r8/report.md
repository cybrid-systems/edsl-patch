# synth m4-r8（MiniMax-M4，Aura nightly 588e2fde8，部分轮，behavior-v3）

- 教师：`MiniMax-M4`。宿主：`pins/aura-host.json`（nightly 588e2fde8）。fill 行为门禁 behavior-v3。
- 候选池：同 19 个公开仓库 HEAD；剔除与 batch1 / pilot1 / m4-r1..r7 重复的 302 个、池内重复 4 个之后，剩 261 个候选
  （`pool_candidates` 是去重后的数字），全部冻结（seed 47，与前七轮零重叠）。含 m4-r7 留下的 2 个中间状态 define。
  比估计的 215 个多，原因未追查（候选池每轮重新构建）。
- 为了和同机的 Aura 构建任务共用机器，生成进程以 nice 15、8 个并发运行（前几轮是 12 个）。
- **只跑完了 74 / 261 个 define**：08:43（UTC+8）MiniMax Token Plan 返回 2056「用量上限」（05:00–10:00 窗口用完，周额度跑前剩 49%）。
  用 `--write-partial` 写出已完成部分；还有 187 个 define 未跑。本轮出现在 14 个仓库。
- 284 次调用，246,966 prompt + 911,304 completion tokens（按行统计），墙钟约 39 分钟。

| 任务 | n | 判定内 | 通过 | 通过率（判定内） | 标签 |
|---|---|---|---|---|---|
| locate | 74 | 70 | 62 | 0.89 | KEEP 62 / ROLLBACK 8 / DROP 4 |
| deps | 74 | 70 | 54 | 0.77 | KEEP 54 / ROLLBACK 16 / DROP 4 |
| fill | 74 | 70 | 40 | 0.57 | KEEP 15 / KEEP_WEAK 25 / ROLLBACK 30 / DROP 4 |

- 222 条轨迹：KEEP 131、KEEP_WEAK 25、ROLLBACK 54、DROP 12；accepted 156 条。
- DROP 来自 4 个 define 没有出题：2 个 describe 被 16k token 截断（模型思考过长）、2 个 describe 泄露了函数名。不是额度造成的。
- 失败原因：locate schema 6、body-changed 2；deps schema 9、deps-mismatch 5、body-changed 2；
  fill behavior-diff 17、host-reject 8、truncated 3、not-rebind 2。
- fill KEEP_WEAK 25：无可比信号（全部调用报错 14、原函数输出恒定 11）。6 条 fill 与原实现等价（`kind: exact`）。
- 抽查：
  - 156 条 accepted 在同一宿主上全部重放 apply 通过；attempt id 无重复；与 m4-r1..r7 的 define 零重叠。
  - behavior-v3 重放 57 条已 apply 的 fill：判定全部不变（`data/synth/rejudge/behavior-v3/m4-r8/`）。
  - 不含 API key、机器绝对路径或客户、恒东数据。
  - 人工看了 3 条 KEEP fill：`cs-params` 只改了变量名（有效比较 7 / 4 / 2）；`perf:cs-trim` 改成单循环两端收缩，typed / boundary / random 共 43 次有效比较一致；
    `perf:find-interpreter` 由具名 let 改成自递归，shape 块 24 次一致。三条都没发现行为差异。

展开为自包含样本（默认叠加最新重判）：`python3 scripts/synth_store.py expand data/synth/m4-r8`。
