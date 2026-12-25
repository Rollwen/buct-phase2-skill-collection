# 提交说明：Plan-first statistical analysis

## 好任务

科研表格中的缺失、非数值、极端观测和重复行，常常在不知不觉间改变样本量、估计与结论；只给一个 p 值又容易掩盖设计不匹配、效应方向、区间不确定性及多重比较。这个 Skill 解决的是一个可复跑的具体问题：**先把实际字段、单位、研究设计、清洗规则和统计方法固定成显式计划，再对真实 CSV/SQLite 数据计算，并把数字、图表、代码、哈希、日志与限制一起交付。**

它面向组织方实际提供的 UCI Concrete、Iris（含指定来源变体）和 Wine 类 CSV/SQLite 案例，但不内置这些案例的字段答案、样本量、检验选择或预期结果。Agent 必须读取当次数据字典和实际 schema 后编写计划。相同数值行可能是真实重复测量，因此不会仅因“看起来重复”就自动删除；缺失不会变成 0，异常默认只标记，数据库只读。

## 好作品

### 组成

- `SKILL.md`：触发条件、Agent 操作顺序、调用方式、输出与异常处理。
- `scripts/inspect_source.py`：仅用 Python 标准库的 CSV/SQLite 只读结构盘点，不做统计计算。
- `scripts/analyze.py`：计划语义校验、依赖检查、只读查询、清洗与质量记录、描述/推断统计、效应量与区间、多重校正、图形、日志、哈希和合同保持。v1.0.2 在 SciPy API 边界将冻结计划的 `two_sided` 转为 `two-sided`，并兼容 Matplotlib 的 `tick_labels`/`labels` 与多组 QQ 图坐标轴；Pearson/Spearman 调用同时传递预设 `alternative`，避免单尾假设被静默算成双侧，不改变原计划、系数或双侧结果。
- `references/analysis-plan.schema.json`：JSON Schema Draft 2020-12 接口；可执行脚本另有 fail-closed 语义校验。
- `references/plan-guide.md`：字段、清洗顺序、检验假设、效应方向、区间与多重性方法说明。
- `examples/synthetic-case.json`、`synthetic-plan.json`、`synthetic-data.csv`：**完全合成**的最小接口示例，含刻意设置的缺失、极端值和精确重复行，不是正式案例、预制答案或期望数值；`examples/README.md` 给出完整调用与明确标为非执行结果的示意输出结构。
- `requirements.txt`：完整执行依赖声明。

### 使用

1. 读取 `/input/task.md`、`case.json`、数据字典和真实源文件；用 `inspect_source.py` 盘点结构。
2. 在 `/app/work/analysis-plan.json` 写明来源、数据字典、设计、清洗、描述、固定主/敏感性分析、图形、多重性、随机种子及原输出合同映射。
3. 先运行 `--validate-only`，再用 `--output /app/output` 执行。
4. 检查 `result.json`、原始查询快照、清洗表、描述表、运行生成图形、执行计划/代码副本及 `analysis-log.jsonl`。

完整执行要求 Python >=3.10、numpy>=1.24、scipy>=1.10、pandas>=2.0、matplotlib>=3.7。脚本不自动安装包。源盘点、计划校验和依赖检查不需要科学计算包。支持 t 检验、Mann-Whitney、Wilcoxon、经典/Welch 单因素 ANOVA、Kruskal-Wallis、卡方、2x2 Fisher 精确检验及 Pearson/Spearman 相关；不在显著性驱动下自动换检验。

### 输出与边界

`result.json` 从当次 `case.json` 保留 `case_id` 和全部原 `output_contract` 字段；不认识的合同字段必须在计算前映射。运行状态区分 `complete`、`partial`、`failed`，单项分析区分 `ok`、`not_estimable`。来源/计划/代码/产物保留 SHA-256，清洗保留行号、规则、计数与原因，推断保留 n、统计量、自由度（适用时）、原始/校正 p、效应量、置信区间、假设诊断和谨慎解释。

本作品不是混合效应、生存、多变量回归、等价检验或调查加权工具。Bootstrap 为 percentile 而非 BCa；Hedges-g 区间使用正态近似，Fisher 的 log-Wald 区间不是条件精确区间。多重校正后的 p 与未校正 CI 会明确区分，观察性关联不写成因果。

## 好效果

本提交没有伪造基础 Agent 对照、正式案例输出、白板、分数或提升比例；正式对比应由平台在相同输入和权限下生成。可核验的本地证据在 `../validation/`：

- 8 项标准库/接口测试全部通过：UTF-8 与语法、显式计划校验、原合同字段保持、Holm/BH 校正、SQLite 危险查询拒绝、临时 SQLite 只读快照及结构盘点、缺依赖失败合同、确定性随机种子与严格 JSON。
- 合成计划 `--validate-only` 通过，明确没有进行科学计算。
- 临时 SQLite 测试验证了真实表读取、SELECT 过滤、schema 盘点、写入语句拒绝和读取前后文件哈希不变；临时数据库在测试后删除，不随文本提交。
- 原 v1 在只有 numpy/matplotlib 的环境中如实报告缺依赖并保留失败合同。本轮在提交包外的独立环境安装 scipy 1.18.1 与 pandas 3.1.2 后，首次完整执行暴露了 v1 的 SciPy `alternative` 和 Matplotlib `boxplot`/多组 QQ 图兼容性问题：2 项分析均不可估计且图形失败。
- 修复后的 v1.0.1 完整合成运行状态为 `complete`，2/2 预定分析完成，3 张 PNG 实际生成并打开。独立从清洗表重算确认 Welch 与 Mann–Whitney 的样本量、统计量、自由度和 P 值一致；Welch 均值差 -9.25535714285714，95% CI [-37.0943723961208, 18.583658110406517]，P=0.44703542627851517；Mann–Whitney P=0.020512820512820513，Holm 后 P=0.041025641025641026，500 次 bootstrap 成功记录保留。上述数字全部来自本地合成数据，不是正式科研结论。
- v1.0.1 同时重跑原有 8 项标准库/接口测试，仍全部通过；完整依赖只安装在验证环境，脚本不会自行安装，提交包运行要求不变。

- v1.0.2 新增方向性相关分析 A/B，连续两次通过：60 个 Pearson/Spearman 本地模拟场景中，v1.0.1 有 40 个单尾 P 值仍等于双侧参考值；候选 60/60 与 SciPy 1.18.1 对应 alternative 完全一致，双侧 P 值和系数不变。完整流水线仍为 complete，2/2 分析、500 次 bootstrap 和 3 张 PNG 保留，Welch/Mann–Whitney/Holm 独立重算一致，原 8 项接口回归通过；箱线图和双组 QQ 图已打开复核。

因此，目前可证明的是接口、失败处理、只读访问和复现证据机制的本地可执行性，而不是正式数据上的统计正确率或相对增益。未提供可核验的公开 GitHub URL，故没有编造 `GITHUB_URL.txt`。
