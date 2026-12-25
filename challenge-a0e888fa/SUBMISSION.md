# Aggregate Transcription Cleaner

## 好任务

本题解决一个具体且高频的问题：**已发表科研汇总表在转录、存储和交换后，如何严格按清洗工单恢复为可下游使用、可逐字段复核的数据表**。对象不是原始实验记录，也不是用来推断总体的个体数据。

实际风险包括：同一指标在不同行使用不同单位；乱码使指标或单位无法匹配；空值、`NA`、`-999` 与真值 0 被混同；物理/QC 界限在单位换算前后用错；规范化后同键记录被漏掉或冲突记录被静默择一；质量报告数字与结果表不一致。这些问题会使即使很简单的后续汇总也失去依据。

因此作品把“实际工单 + 数据字典 + 每指标单位/QC 规则”作为唯一处置依据，重点保证：原始字节不丢、字段动作可查、缺失/无效值不被估算替代、重复取舍获授权、单位/QC 口径明确、报告数字可从输出重算。它不做总体推断、假设检验或原始个体数据重建。

## 好作品

### 组成

- `SKILL.md`：Agent 触发条件、标准流程、硬边界、输出要求和异常处理。
- `scripts/aggregate_cleaner.py`：Python 3.10+ 标准库引擎，无需安装依赖；支持严格解码的分隔文本和只读 SQLite 输入，CSV 输出及可选 SQLite 输出。
- `config/CONFIGURATION.md`：完整配置契约、字段规则、处理顺序、单位/QC、缺失/无效和重复语义。
- `reference/`：数据字典和工单模板；模板明确不可直接作为运行规则。
- `examples/synthetic/`：明确合成的最小输入、字典、工单、可执行配置、契约更新和实际示意输出。

### 调用

```bash
python3 /skills/weekly-skill/scripts/aggregate_cleaner.py inspect \
  --case /input/case.json --input-root /input --out /app/work/inspection.json

# Agent 阅读实际工单/字典后，生成 /app/work/config.json；不得套用合成配置。
python3 /skills/weekly-skill/scripts/aggregate_cleaner.py run \
  --case /input/case.json --config /app/work/config.json \
  --output /app/output --work /app/work

# 根据实际 output_contract 补齐案例要求的真实字段。
python3 /skills/weekly-skill/scripts/aggregate_cleaner.py finalize \
  --output /app/output --updates /app/work/final_updates.json
python3 /skills/weekly-skill/scripts/aggregate_cleaner.py verify --output /app/output
```

### 关键流程与新增价值

1. **事实盘点而非标签猜测**：列出实际文件、字节 hash、严格编码候选、表头和 SQLite schema；候选不是修复授权。
2. **显式存储修复**：表头和字段仅执行逐字 `text_repairs`，原 token、修复 token、规则和原因同时入审计；不做不可解释的自动乱码猜测。
3. **每指标规则**：长表用 `metric_field + by_metric`，宽表逐指标列配置；固定来源单位和单位列均可处理。以十进制公式 `source*factor+offset` 转换，QC 在 canonical unit 上执行，另有 `<field>__unit` 保证单位随结果交付。
4. **无填补的缺失/无效处置**：缺失 token 逐字段或逐指标精确授权；无效动作只可选择工单授权的 `fail/null/quarantine/flag`。置空总是伴随状态、原因和原值，绝不填入估计值。
5. **真实键和冲突感知去重**：键规范化仅用于比较；保留首/末行、保留全部或失败均须配置。非键内容、状态或原因冲突默认中止，不能把冲突记录冒充完全重复。
6. **双重审计与可逆定位**：每个输入行有最终去向；每次字段改变有原值/输出值/规则。raw snapshot、source row、audit 和映射表共同支持还原定位，单位映射记录逆公式。
7. **报告从实际产物回读**：报告生成器重新读取已写出的 cleaned、quarantine、audit 和 duplicate CSV 计算数字，并检查行守恒和源行唯一性，避免报告另算一套口径。
8. **结果契约保持**：`result.json` 保留 `case_id`、状态、来源、异常和变更，并递归保留原 `output_contract` 的已知、未知及嵌套字段。`finalize` 只允许真实更新，不允许改 case ID 或丢字段。
9. **安全失败**：源文件只读，运行前后检查 hash；严格解码、NUL、行宽错误、空表、未知单位/指标、主键问题等均可失败。失败写诚实状态和错误，不伪造 cleaned table；非空输出默认不覆盖。

适用条件是字段语义、单位、QC、缺失和重复处置能从实际材料明确获得。若材料缺失、语义无法判断或运行失败，应分别说明并给出部分/失败结果，而不是补造规则。

## 好效果

### 已实际执行的合成验证

提交外的 `../validation/test_aggregate_cleaner.py` 使用 Python `unittest` 和临时合成数据运行真实 CLI。最终一次运行结果为 **13 项测试全部通过（OK）**，不是评分或官方案例结果。覆盖：

- 完整 CSV 清洗、raw hash 不变、字段/行审计、SQLite 结果内容和 manifest 验证；
- 重复运行的核心文本产物 SHA-256 一致；
- 每指标单位/QC、精确十进制转换、真值 0 保留、授权缺失与无效置空；
- 宽表固定单位、显式损坏表头修复和 canonical unit 元数据；
- SQLite 只读输入；
- 未知单位按 `fail` 中止、冲突重复中止、未授权 `-999` 不作为通用缺失；
- 行宽错误、NUL、严格解码失败、空表失败，以及缺失指标键的授权隔离；
- 科学计数法规范化审计、逐字段缺失率和输出状态分布；
- 嵌套输出契约保持、契约更新后 hash 验证，以及非空输出默认保护。

最小合成案例实际得到 7 个输入行、6 个清洗行、1 个隔离重复行、2 个授权缺失单元格、1 个授权无效单元格、5 次单位转换；行守恒检查通过。上述数字仅证明合成样例的行为，不能替代平台固定案例效果。

### 对比与证据边界

未自行运行基础 Agent 对照，未声称质量提升比例、耗时提升、官方成绩或分数。平台固定案例的同输入对照才用于评价实际增益。本作品提供可核验的复跑、hash、审计和输出回读证据，使这种对照可以检查到具体字段和记录，而不是依赖文字自述。

### 限制

- 引擎不直接解析 PDF、图片或 XLSX；需要 Agent 使用环境已有工具真实提取并保留页/表定位和提取代码。
- 自动修复被有意限制为显式映射；未知编码/单位/指标/语义会失败或需要人工确认，而非追求表面的高通过率。
- 重复保留顺序目前按源行首/末；更复杂的版本优先级必须先在配置语义和代码中明确实现，不能借 `keep_first` 冒充。
- SQLite 输出统一以文本存储以保留十进制表示，适合复核和交换；不宣称完成数据库类型治理。
- 引擎生成的是通用契约结果；Agent 必须依据实际任务补齐专属字段，否则应标为部分完成。
- 未提供可核验的 GitHub 公开链接，因此没有虚构 `GITHUB_URL.txt` 或公开仓库声明。
