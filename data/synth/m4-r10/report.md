# synth m4-r10（MiniMax-M4，Aura nightly 588e2fde8，部分轮，behavior-v4）

- 教师：`MiniMax-M4`。宿主：`pins/aura-host.json`（nightly 588e2fde8）。fill 行为门禁 **behavior-v4**（含 `limits` 边界/超长输入探针，PR #75）。
- 候选池：同 19 个公开仓库 HEAD，**`--per-repo-cap 120`**（前几轮是 40）；冻结 612 个候选（seed 59），去掉已做过的 674（r1–r9 的 attempts、batch1、pilot1）和 16 个重复。与 r1–r9 零重叠。
- **只跑完了 85 / 360 个 define**：15:38（UTC+8）MiniMax Token Plan 再次返回 2056「用量上限」（15:00–20:00 窗口约 38 分钟用完，20:00 重置）。
  另有 1 个 define 只有中间状态（INFRA，不进本轮）。用 `--write-partial` 写出已完成部分。本轮出现在 12 个仓库；`.partial` 状态目录保留在运行机上，下一个窗口重跑同一条命令即可续跑。
- 为了和同机的 Aura 构建任务共用机器，以 nice 15、8 个并发运行（跑过 2 次，墙钟约 38 分钟）；337 次调用，307,613 prompt + 1,000,321 completion tokens。

| 任务 | n | 判定内 | 通过 | 通过率 | 标签 |
|---|---|---|---|---|---|
| locate | 85 | 84 | 71 | 0.85 | KEEP 71 / ROLLBACK 13 / DROP 1 |
| deps | 85 | 84 | 63 | 0.75 | KEEP 63 / ROLLBACK 21 / DROP 1 |
| fill | 85 | 84 | 47 | 0.56 | KEEP 24 / KEEP_WEAK 23 / ROLLBACK 37 / DROP 1 |

- 255 条轨迹：KEEP 158、KEEP_WEAK 23、ROLLBACK 71、DROP 3；accepted 181 条（KEEP 158 + KEEP_WEAK 23）。
- accepted 按仓库：aura-runner 44、aura-pad 31、aura-perf 26、aura-agents 25、aura-rl-sutton 17、aura-rocks 17、aura-harness 7、aura-redis 3、aura-starter-kits 3、aura-kernel-sink 3、aura-memory 3、aura-scm-agents 2。
- fill 通过数（判定内）按仓库：aura-runner 12/21、aura-pad 9/13、aura-agents 4/12、aura-perf 6/12、aura-rl-sutton 6/8、aura-rocks 6/8、aura-harness 0/4、aura-redis 1/2、aura-memory 1/2、aura-starter-kits 1/1、aura-kernel-sink 1/1、aura-scm-agents 0/1。
- fill 通过率逐轮（判定内；r1–r9 为 v3，本轮为 v4）：0.61、0.59、0.56、0.58、0.65、0.66、0.70、0.57、0.62、**0.56**。
  本轮略低于前几轮，样本只有 85 个且 per-repo-cap 变大后仓库构成变了；v4 的 limits 探针在本轮没有额外降级任何 fill（见下）。
- 失败原因：locate schema 12、body-changed 1；deps schema 13、deps-mismatch 6、body-changed 2；fill behavior-diff 19、host-reject 12、truncated 3、schema 2、not-rebind 1。
- fill KEEP_WEAK 23：无可比信号（全部调用报错 11、原函数输出恒定 11、可变参数 1）。8 条 fill 与原实现等价（`kind: exact`）。
- 抽查：
  - 181 条 accepted 在同一宿主上全部重放 apply 通过；attempt id 无重复；与 m4-r1..r9 的 accepted 零重叠。
  - behavior-v4 重放已 apply 的 66 条 fill：判定全部不变（KEEP 24、KEEP_WEAK 23、ROLLBACK 19）。
  - 不含 API key、机器绝对路径或客户、恒东数据。
- 更正（r9 报告里的一个说法）：`m4-r9/report.md` 把 `rk-entry-encode` 说成「漏掉了超长 key/value 抛错的检查」。用 behavior-v4 重判后它仍是 KEEP：该 fill 把长度交给 `rk-pad`，
  `rk-pad` 在长度超过 4/6 位时同样 `error`，超限时与原函数一样报错（仅报错文案不同），行为等价，所以 r9 的这条说法不准确。已提交的 r9 文件不改，在此更正。
