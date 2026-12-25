# 配置契约（schema 1.0）

配置是实际工单/字典的可执行转写，不是额外的事实来源。JSON 必须是 UTF-8；路径相对于配置文件目录、case 目录或 `/input` 依次解析。完整可运行示例见 `../examples/synthetic/config.json`。

## 顶层

| 键 | 必需 | 含义 |
|---|---|---|
| `schema_version` | 是 | 固定为 `"1.0"`。 |
| `expected_case_id` | 建议 | 与实际 `case.json` 的 `case_id`/`id` 不符即失败。 |
| `tables` | 是 | 一个或多个表定义；每个 `id` 只能含字母、数字、`_`、`-`。 |
| `allow_shared_source` | 否 | 多表定义读取同一文件时须显式设为 `true`。 |
| `output.sqlite` | 否 | `true` 时额外生成 SQLite 结果；默认 `false`。 |

## 表定义

```json
{
  "id": "aggregate",
  "path": "actual.csv",
  "format": "csv",
  "encoding": "utf-8-sig",
  "delimiter": ",",
  "header_repairs": {"实际损坏表头": "字典表头"},
  "metric_field": "Metric",
  "key": ["Study", "Metric"],
  "duplicates": {
    "action": "keep_first",
    "conflict_action": "fail",
    "missing_key_action": "fail",
    "normalize": {"Study": ["trim", "casefold"]}
  },
  "unmapped_columns": "preserve",
  "fields": {}
}
```

### 存储读取

- CSV `format` 可省略，默认 `csv`。`encoding` 必需且严格解码；不要用 `errors=ignore`。支持 Python 标准编码名，如 `utf-8-sig`、`utf-16`、`gb18030`、`cp1252`。实际选择必须能由 BOM、材料说明或严格检查支持。
- `delimiter` 为 `,`、`\t`、`;`、`|` 或 `auto`。自动嗅探失败即中止；重要结果建议显式指定。
- NUL、行列数不一致、引号错误、重复/空表头、缺少配置列均失败。默认拒绝只有表头没有数据的表；确实允许时设 `allow_empty=true`。
- `header_repairs` 是原表头到字典表头的精确映射。不会自动尝试乱码逆编码。
- SQLite 用 `"format":"sqlite"`，并二选一：`"table":"source_table"`，或 `"query":"SELECT ..."`。查询只允许一条 `SELECT`/`WITH`，连接为只读且有 authorizer。表名不是简单标识符时使用明确查询。源为 `NULL` 的单元读成空字符串，之后仍须命中明确缺失规则，不能自动当缺失。
- `unmapped_columns`：`preserve`（默认，原样保留）、`fail`（存在未映射列即失败）、`drop_authorized`（明确授权删列）。不授权时不丢数据列。

## 字段定义

`fields` 是对象，键为清洗表的 canonical field，值至少含来源表头：

```json
"Value": {
  "source": "Result",
  "type": "decimal",
  "trim": true,
  "decimal_separator": ".",
  "text_repairs": [
    {"from": "实际损坏token", "to": "字典token", "mode": "exact"}
  ],
  "unicode_normalization": "NFC",
  "missing_tokens": {"-999": "not_reported_sentinel", "NA": "not_reported"},
  "invalid_action": "null",
  "units": {},
  "qc": {},
  "allowed_values": ["A", "B"]
}
```

- `type`：`text`（默认）、`decimal`、`integer`、`date`。十进制使用 `Decimal`，不使用二进制浮点；拒绝 NaN/Infinity，不隐式去千分位。`decimal_separator=","` 时仅替换小数逗号。
- `trim`、`casefold`、`unicode_normalization` 只有显式给出才改变输出。Unicode 支持 `NFC/NFKC/NFD/NFKD`。`casefold` 会改变展示值；若仅用于重复比较，应放在 `duplicates.normalize` 而非字段上。
- `text_repairs` 在 trim/Unicode/casefold 前执行，逐条审计。`mode` 默认 `exact`；`substring` 会替换每个出现位置，因此必须格外谨慎。
- `missing_tokens` 的键是完成上述显式规范化后需**完全相等**的 token，值是缺失原因。输出为空字符串，状态为 `missing`；原 token 保留在 audit。没有通用缺失词表。
- `emit_status=true` 可强制为纯文本字段输出状态/原因；含类型、缺失、单位、QC 或修复规则的字段会自动输出。
- `date` 必须提供 `date_formats`（`datetime.strptime` 格式列表）；`output_format` 默认 `%Y-%m-%d`。不处理也不猜测时区。

### 无效动作

解析、单位或 QC 失败时由 `invalid_action` 决定：

| 动作 | 结果 |
|---|---|
| `fail` | 默认；整次运行失败，不输出清洗表。 |
| `null` | 经授权将该字段置空，状态 `invalid`，原值/原因进 audit；不是估算或填补。 |
| `quarantine` | 经授权将整行放入 quarantine，保留字段和原因。 |
| `flag` | 经授权保留无效原值并标 `invalid`；下游必须过滤，不能当有效值。 |

### 单位

```json
"units": {
  "source_field": "Unit",
  "canonical": "mmol/L",
  "conversions": {
    "mg/dL": {"factor": "0.05551", "offset": "0"},
    "mmol/L": {"factor": "1", "offset": "0"}
  }
}
```

公式是 `canonical = source * factor + offset`。因子不得为 0。使用足够精度的十进制运算，不做未授权 rounding；显示不使用二进制浮点。QC 在单位转换后执行。若字典说明某宽表列固定单位，用 `fixed_source_unit` 替代 `source_field`：

```json
"units": {
  "fixed_source_unit": "mg/dL",
  "canonical": "mmol/L",
  "conversions": {"mg/dL": {"factor": "0.05551", "offset": "0"}}
}
```

`source_field` 与 `fixed_source_unit` 都不存在会失败。未知单位不会猜测。任何单位规则字段都有 `<field>__unit`，即使缺失/无效值没有可转换数值，也记录其适用的 canonical unit。原单位列、转换前后值、factor/offset 和映射均留痕；映射中给出逆公式 `(cleaned-offset)/factor`，原始值始终可用于无歧义回查。

### QC

```json
"qc": {
  "minimum": "0",
  "maximum": "13.8775",
  "include_minimum": true,
  "include_maximum": true
}
```

界限是工单给定的 canonical-unit 物理/逻辑范围，默认含端点。`allowed_values` 是另一项精确允许值检查。脚本不做 IQR、z-score、正态性判断、盖帽或分布驱动剔除。

## 按指标规则（长表）

表设 `"metric_field":"Metric"`，值字段使用 `by_metric`：

```json
"Value": {
  "source": "Value",
  "type": "decimal",
  "unknown_metric_action": "fail",
  "by_metric": {
    "Glucose": {
      "missing_tokens": {"-999": "not_reported"},
      "invalid_action": "null",
      "units": {"source_field": "Unit", "canonical": "mmol/L",
                "conversions": {"mg/dL": {"factor": "0.05551"}}},
      "qc": {"minimum": "0", "maximum": "13.8775"}
    },
    "Sodium": {
      "missing_tokens": {"NA": "not_reported"},
      "invalid_action": "null",
      "units": {"source_field": "Unit", "canonical": "mmol/L",
                "conversions": {"mmol/L": {"factor": "1"}}},
      "qc": {"minimum": "120", "maximum": "160"}
    }
  }
}
```

指标名在字段修复/规范化后匹配。公共字段规则与对应指标规则合并，指标规则覆盖同名项。未列入 `by_metric` 的指标由 `unknown_metric_action` 处理，默认失败；不会跳过 QC。

## 重复与键

`key` 必须来自真实工单/字典。`duplicates.normalize` 仅影响键比较，支持 `trim`、`casefold` 和 Unicode 规范化；不自动改变输出键。

- `action=fail`：默认，任何重复键都失败。
- `keep_first` / `keep_last`：按源行顺序保留一条，其余进 quarantine。只有工单明确授权才能使用。
- `keep_all`：保留全部，仍写重复组；也须授权。
- `conflict_action=fail`：默认，同键但非键值、状态或原因不同即失败。`apply` 表示工单明确允许即使有冲突仍按 action 选择，并在行审计中标记冲突选择。
- `missing_key_action=fail`：默认；`quarantine` 仅在授权时隔离缺失/无效键行。
- 已因无效字段隔离的行不再参与重复取舍。非键冲突比较在单位转换和字段处置之后进行。

## 实际处理顺序

1. 严格存储解码、CSV 结构检查、授权表头映射。
2. 字段 exact/substring 文本修复，再执行授权的 trim/Unicode/casefold。
3. 按已清理指标选择字段规则；精确匹配授权缺失 token。
4. 类型/日期解析；显式单位转换。
5. canonical value QC / allowed values；执行授权 invalid action。
6. 缺失键处理、规范化真实键、冲突检查和授权重复取舍。
7. 写 CSV/SQLite/audit；重新读取输出计算报告；验证行守恒与 hash。

报告中的 `field_quality` 对每个 canonical field 给出 `input_rows_denominator`、`missing_cells`、`missing_rate`、`invalid_cells`、单位转换/单位标签变化数、存储或格式变化数、清洗表非空单元格数和输出状态分布。缺失率分母是该表全部输入行，不是“非缺失行”；这些数字由已写出的 CSV 回读计算。

该顺序使“原值”“存储修复”“单位转换”“QC 无效”和“重复隔离”可以分别复核，而不是混成一个清洗结论。
