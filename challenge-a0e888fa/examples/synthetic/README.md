# 明确合成的最小调用示例

**本目录全部数据、单位界限、损坏 token 和输出数字均为 SYNTHETIC / 合成示例，不是正式案例、真实科研结论、白板或预置答案。**

文件：`case.json`（含一个额外必需契约字段）、`aggregate.csv`（7 行合成转录）、`dictionary.csv`、`workorder.json`、`config.json`（可执行规则）、`updates.json`（补齐示例契约字段）。示例包含：授权的乱码 token 映射、Glucose/Sodium 各自单位与 QC、`-999`/`NA` 的逐指标缺失授权、真值 0、一个超界限值，以及一组经规范化后同键且无冲突的重复行。

在 Skill 安装目录执行（Windows 可将 `python3` 换为 `python`，将路径换为实际绝对路径）：

```bash
python3 /skills/weekly-skill/scripts/aggregate_cleaner.py inspect \
  --case /skills/weekly-skill/examples/synthetic/case.json \
  --input-root /skills/weekly-skill/examples/synthetic \
  --out /app/work/synthetic-inspection.json

python3 /skills/weekly-skill/scripts/aggregate_cleaner.py run \
  --case /skills/weekly-skill/examples/synthetic/case.json \
  --config /skills/weekly-skill/examples/synthetic/config.json \
  --output /app/output --work /app/work

python3 /skills/weekly-skill/scripts/aggregate_cleaner.py finalize \
  --output /app/output \
  --updates /skills/weekly-skill/examples/synthetic/updates.json

python3 /skills/weekly-skill/scripts/aggregate_cleaner.py verify \
  --output /app/output
```

本次提交版本实际运行该合成输入得到的示意结果（仅示例）：`input_rows=7`、`cleaned_rows=6`、`quarantined_rows=1`、`missing_cells=2`、`invalid_cells=1`、`unit_conversions=5`，所有行守恒检查通过。`cleaned_aggregate.csv` 的关键行如下，完整字段状态和原因以实际输出为准：

```csv
__source_row,Study,Metric,Unit,Value,Value__status,Value__reason,Value__unit
2,S-001,Glucose,mmol/L,4.99590,converted,,mmol/L
4,S-002,Glucose,mg/dL,,missing,not_reported_sentinel,mmol/L
5,S-003,Glucose,mmol/L,0,converted,,mmol/L
6,S-004,Glucose,mmol/L,,invalid,canonical value 27.75500 violates maximum 13.8775 (inclusive=True),mmol/L
7,S-005,Sodium,mmol/L,140,converted,,mmol/L
8,S-006,Sodium,mmol/L,,missing,not_reported,mmol/L
```

源第 3 行是第 2 行的授权重复，进入 quarantine。`Value=0` 未变为缺失；空白的 Value 均伴有原因且可由 audit 和 raw snapshot 回查，未进行任何填补。`required_case_note` 由合成 `updates.json` 补齐，说明契约合并且不丢字段。
