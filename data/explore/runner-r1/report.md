# runner-r1 生成式探索试验报告（#101）

## 配置

- 目标仓库：`aura-runner` 最新 main，commit `858a9acb1a43544efd201612160d1b70cedf4d9d`
- 宿主：Aura nightly `352ffdd77af5312f7a7b42a1d83a509af14de9cf`（linux-arm64）
- 教师模型：MiniMax-M4，端点 `https://api.minimaxi.com/v1`，system prompt sha256 `f2b81584537226c35e75fcbc0521fcf115197e7d0bc1e9bae6748c5bd11afe74`
- 试验规模：20 个意图 × 每个 2 个温度（0.2 / 0.8）= 40 条轨迹
- 判定：host strict apply + behavior-v5 差分探针 + `aura test`（48/48）+ `scripts/play-review.aura` + `scripts/check-boot.sh`（10 tick 冒烟）
- 去重：选取目标 define 时按 (define name, normalized body) 排除冻结 eval v1/v2（440 keys）和已有 `data/synth` 历史；validation 中意图目标与轨迹答案目标对 eval / training 的交集均为 0。

## 结果

| 指标 | 数值 |
|---|---|
| 意图数 / 采样数 | 20 / 40 |
| schema 合法率 | 0.750（30/40） |
| strict apply 通过率 | 0.525（21/40） |
| behavior 符合意图率 | 0.250（10/40） |
| runner 测试通过率（在 behavior 符合的样本中） | 1.000（10/10，全部 48/48） |
| play-review 通过率 | 0.225（9/40；10 个中 1 个 play-smoke 失败） |
| play/tick 冒烟通过率 | 0.250（10/10 在 behavior 符合样本中 tick 通过） |
| keep_strong（SFT 可收） | 8/40 = 0.200 |
| 标签分布 | KEEP 8 / KEEP_SUSPECT 1 / KEEP_WEAK 10 / ROLLBACK 21 |
| SFT / DPO / 保留负样本 | 8 / 0 / 32（所有 40 条轨迹都保留在 trajectories.jsonl） |
| 失败原因 | schema 10、apply 8、behavior-no-signal 10、play-smoke 1、behavior-not-changed 1、wrong-target 1、static-audit-suspect 1 |

DPO 为 0：4 个产生 keep_strong 的意图在两个温度下都给出了 keep_strong，其余意图两个温度都是非强样本，因此没有同 prompt 的“好/坏”混合对；配对导出逻辑由单元测试覆盖，后续探索轮会提高采样温度数/采样数以产生同 prompt 混合对。

## 成本

- API 调用：20 次 proposer + 40 次 solver = 60 次（api failures 0）
- Tokens：proposer 55,047；solver prompt 53,020 + completion 331,441；合计 439,508
- 每意图平均：21,975.4 tokens；每 keep_strong 样本平均 solver tokens：48,057.6
- wall time：1925.8 s（约 32.1 分钟，平均 96.3 s/意图；含 40 条轨迹的沙箱测试与冒烟）

## 校验（validation.json）

- ID 唯一：20 个 intent、40 条 trajectory；每个 intent 恰有 2 条温度 0.2/0.8 采样
- SFT：8 条全部 `KEEP`/`keep_strong`；SFT target 在 context 上 host strict apply 重放 8/8 通过
- DPO：pairs 为空；unit test 覆盖 chosen 必为 keep_strong、同 prompt 分组、rejected 非 strong
- 去重：意图目标 define 对 eval 0 / training 0；轨迹答案目标 define 对 eval 0 / training 0（context 中的既有 helper 有 11 个与历史 training 重合，属于上下文代码，不是生成意图/答案目标）
- 泄漏扫描：无 API key、无宿主或临时目录的绝对路径；结果文件仅保留相对路径与仓库名
- 失败轨迹全部保留，API failures 单列为 0

## 抽样检查（12 条）

| 轨迹 | define / kind | 温度 | 结论 | 证据 |
|---|---|---|---|---|
| e69645f040c8-s0 | edsl-deutan-y / bugfix | 0.2 | KEEP keep_strong | RGB clamp；behavior-v5 确定性差异；aura test 48/48、play、tick 全绿 |
| e69645f040c8-s1 | edsl-deutan-y / bugfix | 0.8 | KEEP keep_strong | 同上，两温度都修复 |
| b19c1b07bf2e-s0 | model-pool-last / bugfix | 0.2 | KEEP keep_strong | 改为按完整 pool 归一化做 key；差分改变、tests/play/tick 全绿 |
| b19c1b07bf2e-s1 | model-pool-last / bugfix | 0.8 | KEEP keep_strong | 语义相同（map model-str），两温度都通过 |
| d76993068144-s0 | param-pieces / bugfix | 0.2 | KEEP keep_strong | 非 list/improper rows 返回 #f；差分改变、全检查通过 |
| d76993068144-s1 | param-pieces / bugfix | 0.8 | KEEP keep_strong | 同上，边界更简洁；全检查通过 |
| 331cad2441ab-s0 | coin-risk-count / bugfix | 0.2 | KEEP keep_strong | non-pair tail 停止（pair? 而非 cdr 崩）；差分改变、全检查通过 |
| 331cad2441ab-s1 | coin-risk-count / bugfix | 0.8 | KEEP keep_strong | 同上 |
| 084557462e89-s1 | style-primary / perf | 0.8 | KEEP_SUSPECT | 行为保持、tests/play/tick 通过；static audit suspect（常量提升）按规则降级 |
| cebe575e8120-s0 | model-world-start / bugfix | 0.2 | ROLLBACK | schema 失败，保留负样本 |
| 9f63a718e3b2-s0 | voice-biome-name / bugfix | 0.2 | ROLLBACK | apply 被 host 拒绝，保留负样本 |
| f99121bec2ab-s0 | chase-keep / refactor | 0.2 | KEEP_WEAK | 差分探针 no-signal，行为无信号，降为 weak |

整体观察：8 条 keep_strong 都是围绕真实 define 的有效修复，全部通过行为差分与三套 runner 检查；模型失败主要在 schema/apply（18/40）和 refactor/perf 探针无信号（10/40），说明下一步应加强可测试的意图描述和模板化探针。
