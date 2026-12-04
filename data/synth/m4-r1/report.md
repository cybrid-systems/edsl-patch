# synth m4-r1（MiniMax-M4，Aura nightly 588e2fde8，部分轮）

- 教师：`MiniMax-M4`（`https://api.minimaxi.com/v1`）。宿主：`pins/aura-host-synth-nightly.json`，selftest 3/3。
- 候选池：19 个公开 cybrid-systems Aura 仓库的 HEAD（见 `summary.json` 的 `pool_repos`），每仓上限 40，
  闭合候选 436 个；与 batch1 / pilot1 重复的 90 个、池内重复的 23 个已剔除；按 seed 17 冻结 360 个。
- **只跑完了 46 / 360 个 define**：17:40（UTC+8）MiniMax Token Plan 返回 2056「用量上限」（5 小时窗口用完，
  周额度还剩约 89%）。用 `--write-partial` 写出已完成的 define；含 INFRA 的 define 不写入，留给下一轮。
  本轮实际出现在 14 个仓库。
- 耗时约 18.5 分钟（两段运行，墙钟按日志记），178 次调用，135,666 prompt + 446,779 completion tokens。

| 任务 | n | 判定 n | 通过 | 通过率（判定内） | 标签 |
|---|---|---|---|---|---|
| locate | 46 | 44 | 40 | 0.91 | KEEP 40 / ROLLBACK 4 / DROP 2 |
| deps | 46 | 44 | 39 | 0.89 | KEEP 39 / ROLLBACK 5 / DROP 2 |
| fill | 46 | 44 | 27 | 0.61 | KEEP 11 / KEEP_WEAK 16 / ROLLBACK 17 / DROP 2 |

- 138 条轨迹：KEEP 90、KEEP_WEAK 16、ROLLBACK 26、DROP 6（2 个 define 的 describe 被 8k token 截断，没有出题；
  之后的轮次 describe 上限已调到 16k）。accepted 106 条。
- 失败原因（ROLLBACK 26）：behavior-diff 11、schema 8（7 条是 rebind body 不是单个 lambda）、host-reject 4
  （parse-error 3、typecheck 未绑定 `ormap` 1）、body-changed 2、not-rebind 1。每条都带 `verify.detail`。
- fill 行为门禁加了「原函数在所有探针上输出同一个值就不算信号」：用 `--rejudge-behavior` 重判后，
  原本判 pass 的 12 条 fill 降为 KEEP_WEAK（例如 `store-list-len` 的 M4 实现与原实现语义不同，但探针下都返回 0）。
- 抽查：106 条 accepted 在同一宿主上全部重放 apply 通过；id 无重复；46 个 define 与 batch1 无重叠；
  数据里不含 API key；没有机器绝对路径。

展开为自包含样本：`python3 scripts/synth_store.py expand data/synth/m4-r1`。
