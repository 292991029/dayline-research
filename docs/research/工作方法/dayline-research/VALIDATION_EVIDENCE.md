> [研究导读](../../README.md) · [全部文档](../../目录.md)　｜　历史研究 · 脱敏公开版 · 数据与本地附件未附

# 最终验证证据协议 v2（2026-11-08）

`daily_research.py` 从对应实验目录的 `validation_status.json` 读取最终证据。它不把 selection.json 的候选 eligible 当作通过。读状态不会训练、交易或替换模型；所有概率仍标为影子输出。

证据缺失、损坏、模型文件SHA-256不同、窗口不符、日期顺序异常、NaN/Infinity、指标缺失或范围不合法，都不能判为通过。`promotion_check()` 接收证据中的 metrics 并实际执行六项门槛；即使通过 automatic_promotion 仍为 false。

文件字段：schema_version=1；model_sha256 为完整 final_models.json 的 SHA-256；evaluations 按 stock/etf 分开。每项必须有 horizon、training_label_end、holdout_start、holdout_end、带时区的 evaluated_at，以及 metrics。

metrics 字段为 fresh_test_after_training（布尔）、matured_trades（非负整数）、brier、champion_brier（0至1）、max_drawdown、champion_max_drawdown（-1至0）、cost_stress_return（有限数）、unsupported_held、t1_violations（非负整数）。判据为新前向留出、至少100笔成熟交易、Brier严格改善、回撤恶化不超过2个百分点、压力收益正数、两个不变量计数为0。

时间必须满足 training_label_end < holdout_start <= holdout_end <= evaluated_at，评估时间不能在未来。字段与时间校验不能独立证明证据真实性、样本独立性或未重复使用已看过的数据，仍需保留实验清单、代码/数据版本及人工审阅记录。已看过的2025—2026测试期只能用于历史探索，不能据此生成“新留出通过”。

本轮没有生成通过证据，也没有改写旧 selection.json、模型或测试结果。现有模型缺少此协议的新留出验证文件，会明确显示缺少证据；首轮不升级的历史理由仍见策略审阅.md。


## v3修复：验证证据随观察留存

输入validation_status.json仍使用schema_version=1；输出增加evidence_sha256和evidence_snapshot。后者以base64保存一次读取取得的原始字节，能够无损还原整个验证文件，包含评估时间、留出日期与指标。无效文件也保留其字节快照与摘要；文件缺失时两字段为null，不伪造证据。

验证使用同一次读取的字节完成解析与摘要计算，避免快照与判定分属两次读取。指标、日期、排版等任意字节变更都会形成新证据版本，即使通过状态相同，也产生不同validation_id。此标识继续由完整验证结果的确定性序列化摘要生成，包含证据摘要及快照。

daily_research的记录命名空间升级为shadow_v3，formula_version为longonly_v1_shadow_v3；算法、模型权重和预测窗口不变。相同证据重复运行仍幂等，证据改变后新增记录，旧观察及旧证据快照保持原样。不同证据版本的同日预测不能相加当作独立样本。

这保证记录能够追溯到验证文件，不等同于证明文件中的指标真实或留出数据未被重复使用；研究设计与人工评价仍是必要环节。历史v2记录缺少的证据无法凭空补回，本轮没有改写旧预测。
