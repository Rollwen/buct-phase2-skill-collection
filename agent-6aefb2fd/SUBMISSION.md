# 提交说明：可审计、可断点复跑的五阶段科研数据分析 Skill

## 好任务

科研表格分析最容易丢失的不是代码，而是“这个数字究竟从哪一行、哪条规则、哪一次运行产生”的证据。缺失值被静默填成零、相同数值行被误当重复导出、异常值被无说明删除、图形与正文使用不同样本、失败后只能全部重跑，都会让 Concrete、Iris、Wine 或 SQLite 表格的结论无法复核。

本作品解决一个明确问题：**把实际 CSV/只读 SQLite 从导入与字段盘点，经显式清洗、统计和可视化推进到数字同源报告，同时保留每一阶段的输入/输出哈希、真实子进程命令、返回码、日志和检查点。** 断点复跑不能仅凭“文件存在”跳过；只有 case、plan、task、源码、代码、上游输出和本阶段全部输出哈希均验证一致才允许跳过。任何失效都会重跑当前阶段并禁止本次尝试继续跳过下游。

## 好作品

### 组成与调用

- `SKILL.md`：Agent 触发条件、操作顺序、官方运行时路径、异常处理和交付检查单。
- `scripts/pipeline.py`：五阶段编排器/子进程 worker、检查点验证、恢复、运行历史、失败定位、原输出合同保持。
- `scripts/stages.py`：CSV/SQLite 导入盘点、无静默丢失清洗、可视化和报告回填。
- `scripts/analysis_stats.py`：仅标准库的描述统计、t/F/卡方分布计算、组间/配对/秩/相关分析、效应量和多重校正。
- `scripts/common.py`：严格 JSON、原子写入、CSV/JSONL、SHA-256、合同映射和事件日志。
- `references/analysis-plan.schema.json` 与 `pipeline-reference.md`：计划接口、方法、阶段产物、哈希/恢复算法和边界。
- `examples/`：完全合成的 12 行 CSV、case、task、冻结 plan 与调用说明；不是 UCI、官方案例或答案。
- `tests/test_pipeline.py`：可独立运行的合成集成/单元测试。
- `requirements.txt`：仅声明 Python>=3.10、numpy>=1.24、matplotlib>=3.7；脚本从不安装依赖，不需要 scipy/pandas/fitz。

Agent 先读取实际 `/input/task.md`、`case.json`、数据字典和 schema，生成 `/app/work/analysis-plan.json`，再执行：

```bash
python /skills/weekly-skill/scripts/pipeline.py validate --case /input/case.json --plan /app/work/analysis-plan.json
python /skills/weekly-skill/scripts/pipeline.py run --case /input/case.json --plan /app/work/analysis-plan.json --task /input/task.md --output /app/output
```

同一分析恢复时加 `--resume`。新科学问题或修改后的分析计划应使用新输出目录，不得借恢复机制替换原主要分析。

### 输入、输出与质量保证

输入支持显式编码/分隔符 CSV，以及本地 SQLite 的表名或单条 SELECT/WITH；SQLite 使用 `mode=ro` 与 `query_only`，拒绝写操作并核对读取前后文件哈希。数据字典必须覆盖全部源列，字段类型、角色、单位、语义、研究设计、清洗规则、假设、方向、图表和多重性均在计算前固定。

`import_profile` 保留原始 JSONL/CSV 快照；`clean` 保留每一行及源行号、缺失/无效/重复/异常/排除/纳入标志和理由，要求 `cleaned_output_rows == raw_rows` 且 `included + excluded == raw_rows`；`statistics` 只使用纳入行并明确变量/完整对/组样本量；`visualize` 从同一纳入总体生成 PNG 与轴、单位、n、哈希元数据；`report` 直接读取统计 JSON 填表，每行带 RFC 6901 来源指针。根 `result.json` 保留 `case_id` 和全部原 `output_contract` 字段，未映射字段在成功前拒绝计算、失败时显式标为 `not_completed`。

状态区分 `complete`、`partial`、`failed`。单项不可估计和单图失败不会伪报完整成功；阶段失败会记录阶段名、命令、返回码、异常、traceback 和 stdout/stderr 路径。历史 attempt 日志和 run manifest 均保留。

### 适用边界

支持描述统计、单样本/独立/配对 t、Welch/经典单因素 ANOVA、Mann-Whitney、Kruskal-Wallis、卡方、Pearson/Spearman，以及 none/Holm/Bonferroni/BH 校正和六类图。Mann-Whitney 与 Kruskal 使用渐近、 ties 校正方法；Spearman 当前只给描述性系数，不伪造推断 p；Hedges-g 区间为近似，所有 CI 均未做多重性调整。不包含混合效应、多变量回归、生存、等价检验、精确非参数、BCa bootstrap 或因果识别。哈希证明字节一致性，不证明科学来源或 WAL 外部状态。

## 好效果

没有提供或声称官方答案、基础 Agent 对照、平台分数、提升比例或 GitHub 链接。可核验证据仅为本地完全合成运行，位于 `../validation/`：

- `test-results.json` / `test-output.log`：**6 项测试全部通过，0 failure、0 error、0 skip**，包含完整 CSV 和 SQLite 五阶段运行、全跳过恢复、故障与恢复、hash-staleness、危险查询/合同拒绝、概率参考值和报告数字链接。
- `test-artifacts/failure-resume/run/`：先在 statistics 注入失败，`result.json.failure.stage=statistics`、返回码 2；恢复时 import_profile 与 clean 经完整哈希验证后跳过，statistics/visualize/report 实际重跑，旧失败 manifest 仍保存在 `runs/<attempt>/`。
- `test-artifacts/hash-staleness/run/`：人工篡改 `clean/cleaned.csv` 后，clean 因 `declared output hash mismatch` 重跑，所有下游也重跑；import_profile 仍经验证跳过，最终行账恢复一致。
- `test-artifacts/sqlite/run/`：临时 SQLite 完整跑通，读取前后 SHA-256 相同；数据库只存在于验证区，不随文本提交。
- `synthetic-run/result.json`、`report/report.md`、`run-manifest.json`：实际合成执行为 `complete`，12 个原始行、11 个纳入行、2 个计划分析、6 张运行生成图；报告数值带统计 JSON 指针，所有阶段命令和返回码可查。
- `dependency-report.json`：实测 Python 3.12.14、numpy 2.5.3、matplotlib 3.11.2，scipy/pandas/Pillow 在该执行解释器中不可用；完整合成链不需要它们。未安装任何软件。

这些证据只证明当前实现的可运行性、恢复机制与合成数值链，**不证明正式 UCI 案例上的统计正确率或相对基础 Agent 增益**。未在官方 Concrete/Iris/Wine 快照上运行，未进行平台提交，也未伪造公开 GitHub URL。
