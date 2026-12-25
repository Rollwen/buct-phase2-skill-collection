---
name: aggregate-transcription-cleaner
description: Clean published aggregate-table transcriptions under an explicit workorder, data dictionary, per-metric unit/QC rules, and storage/encoding repair map. Use for CSV/TSV or read-only SQLite cleaning with missing/invalid values, authorized duplicate resolution, reversible audit mappings, raw snapshots, output-derived QC counts, and result-contract preservation. Not for raw-experiment inference, imputation, population statistics, or unsupervised anomaly deletion.
---

# Aggregate transcription cleaning

## 目标与硬边界

把**已发表汇总表的转录数据**按工单清洗成可复核表，而不是推测原始实验或总体。先读实际材料，再执行规则。原始字节、原始值、规则、字段动作和行去向都必须保留。

- 不得用均值、中位数、模型、0 或邻值填补缺失/无效值；不得把未报告、低于检出限、缺失和真值 0 合并。
- 不得做总体推断、假设检验、外推或由汇总值反推个体数据。仅计算工单要求的描述性计数/汇总，并注明有效记录口径。
- 不得自动把 `-999`、`NA`、空字符串等当作全表通用缺失；只有相应字段或指标的 `missing_tokens` 明示授权才可映射。
- 不得仅凭分布极端就删除或盖帽。QC 只使用工单/字典给出的物理或逻辑界限，在单位换算后的 canonical value 上判断。
- 不得猜测乱码、单位、主键、日期时区或重复记录取舍。无法解释时保持失败/部分完成并说明，不静默“修复”。
- 示例全部合成，绝不是正式案例答案。正式运行必须重新读取 `/input` 的实际文件并生成规则。

## 输入、输出与运行位置

运行时读取 `/input/case.json`、`/input/task.md` 及实际材料。先检查 `case_id` 和完整 `output_contract`。所有中间配置、检查结果和更新文件放 `/app/work`；最终可编辑结果放 `/app/output`。不要改动 `/input`。

每个成功案例至少产生：

- `cleaned_<table>.csv`：保留行；含 `__source_table`、`__source_row`，以及有规则字段的 `__status`/`__reason`。有单位规则的字段另有 `__unit`，即使来源是宽表固定单位也明确标出 canonical unit。
- `quarantine_<table>.csv`：经授权隔离的行及原因；不是无声删除。
- `value_audit_<table>.csv`：字段级原值、输出值、动作、规则和原因。
- `row_audit_<table>.csv`、`duplicate_groups_<table>.csv`：每一输入行的去向和重复组证据。
- `mappings_<table>.csv`：编码/表头/单位/缺失/无效等映射及还原定位。
- `quality_report.json`：**重新读取已写出的 CSV 后计算**的数字及行守恒检查；`field_quality` 逐字段给出缺失数/缺失率、无效数、转换数、存储/格式变更数、非空数和状态分布。
- `raw_snapshot/`、`rules_used.json`、`manifest.json`、`run.log`：原始快照、实际规则、SHA-256 和运行口径。
- `result.json`：`case_id`、诚实状态、主结果、来源、变更、异常和不确定性；保留原 `output_contract` 的每个字段，包括未知字段和嵌套字段。
- 配置 `output.sqlite=true` 时另产生 `cleaned.sqlite`。这是运行产物，不是提交包中的二进制。

失败运行返回非零，写 `result.json(status="failed")` 和 `error.json`，不声称存在清洗表。非空输出目录默认不覆盖；只有确认其为本次生成物后才用 `--overwrite`。

## 标准流程

以下 `python3` 可用当前环境的 Python 3 替代；脚本只用标准库，无需安装。

### 1. 读任务与盘点事实

完整读取 case、任务、清洗工单、数据字典、单位/QC 规则和材料。不要根据文件名或领域标签猜内容。记录材料缺失、材料无法判断、运行失败三者的区别。

```bash
mkdir -p /app/work /app/output
python3 /skills/weekly-skill/scripts/aggregate_cleaner.py inspect \
  --case /input/case.json --input-root /input \
  --out /app/work/inspection.json
```

`inspect` 的编码候选和分隔符猜测只用于调查，不是修复授权。实际读取字节、表头、字典和工单后，在运行配置中明示 `encoding`；需要时用 `header_repairs` 或字段 `text_repairs` 做**逐字映射**。优先 `exact`，只有工单明确授权才用 `substring`。

### 2. 把实际工单翻译成配置

参考 `config/CONFIGURATION.md` 和 `examples/synthetic/config.json`，新建 `/app/work/config.json`。每个字段的 `source` 必须来自真实表头；每个单位换算、缺失标记、QC 界限和重复键必须能定位到实际工单/字典。配置本身不能成为新事实的来源。

- 长表：设 `metric_field`，在值字段的 `by_metric` 中分别定义单位、缺失标记和 QC。未知指标默认失败。
- 宽表：每个指标列单独定义 `units` 和 `qc`；字典给定的固定来源单位用 `fixed_source_unit`，不能根据数值猜单位。
- 重复：只有真实键和保留顺序获授权时才设 `keep_first`/`keep_last`。默认冲突失败；不得把“键相同但非键值冲突”当作完全重复。`keep_all` 也必须由工单授权。
- 无效值：`null` 表示经授权置空并保留原因，不是填补；`quarantine` 表示整行隔离；`flag` 保留无效原值但明确标记，下游不得把它当有效数值；`fail` 中止。默认是 `fail`。
- 未映射列默认原样保留；`drop_authorized` 只能在工单允许删列时使用。

### 3. 执行并保留部分失败证据

若 `/app/output` 已有其他内容，先查明，不得直接覆盖。正常首次运行：

```bash
python3 /skills/weekly-skill/scripts/aggregate_cleaner.py run \
  --case /input/case.json \
  --config /app/work/config.json \
  --output /app/output --work /app/work
```

同一配置需要明确重跑时才增加 `--overwrite`。源文件始终以只读方式处理；运行前后核对 SHA-256。SQLite 输入使用 `mode=ro` 和只读 authorizer，且必须选 `table` 或一条只读 `query` 之一。

### 4. 完成案例自己的结果契约

引擎只填充能由实际清洗输出支持的通用字段；无法推断的契约字段保留 `null`，这不是完成。读取实际任务，把真实清洗路径、请求的描述性结果、来源定位、限制等写入 `/app/work/final_updates.json`，再合并：

```bash
python3 /skills/weekly-skill/scripts/aggregate_cleaner.py finalize \
  --output /app/output --updates /app/work/final_updates.json
```

`finalize` 不删除原契约字段，不允许改变 `case_id`，并刷新 manifest。若要求的工作只完成一部分，将 `status` 设为 `partial`，在 `errors`/`uncertainty` 中逐项说明；不得把缺失材料、查询失败或人工待确认包装成成功。

如果任务另外要求代码、描述性统计或图，应另外保存实际运行代码和输出，并只使用状态中有效的清洗值。不要用无效/缺失空单元格计算，不要把记录计数解释为总体结论。

### 5. 独立自查

```bash
python3 /skills/weekly-skill/scripts/aggregate_cleaner.py verify \
  --output /app/output
```

还必须人工/Agent 对照实际工单检查：

1. 所有原始输出契约字段均存在且有实际内容，或明确标为未完成及原因。
2. 清洗行数 + 隔离行数 = 输入行数；每个源行仅有一个最终去向。
3. 报告计数可由输出 CSV 重算；无效、缺失、转换、修复和重复数不凭叙述填写。
4. 真值 0 保留；未授权 sentinel 未变成缺失；无效值没有被估算替换。
5. 单位/QC 按指标匹配，QC 在 canonical unit 上执行；未做隐式四舍五入。
6. 重复冲突没有被静默择一；缺失/无效键按授权失败或隔离。
7. 原值可由 raw snapshot + source row + audit 找回；源文件 hash 未改变。
8. 正式结果中没有混入合成示例，也没有无证据的成功、分数或对照声明。

## 适用边界

适用于字段结构可由字典明确描述的 CSV/TSV/分隔文本和 SQLite 汇总转录表。脚本不直接解析 XLSX、PDF 或图片；若案例是这些格式，使用环境已有工具真实提取到 `/app/work`，保留提取代码、源页/表定位和原始材料，再将提取表作为配置输入。不得用“猜测文本层”代替读取实际 PDF。复杂加密、损坏数据库、权限不足、无法判定编码或语义不清时，交付诚实的失败/部分结果。

维护信息：引擎 `1.0.0`，配置 schema `1.0`，Python 3.10+，仅标准库。完整合成调用见 `examples/synthetic/README.md`。
