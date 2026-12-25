# 科研数据可视化 Skill：从原始表到可核验图件

## 好任务

科研绘图的常见失误不是“不会调用画图库”，而是图形仍漂亮、数据口径却已经改变：单位靠猜、缺失值被静默填补、重复记录被无意删除、无序样本被连线、对数轴截掉非正值、误差线没有定义、类别被 top-k 隐去，最后又缺少从图元回到源行的证据。

本作品聚焦一个清晰且高频的问题：**让 Agent 用一份显式计划，把 CSV/SQLite 科研表转成带单位、清洗记录、统计定义、独立图注、PNG/SVG 和真实哈希的可复核图件。** 它适合 UCI Concrete、Iris、Wine 这类连续测量与分类字段混合的数据，也覆盖观测—预测 parity 和多变量相关分析；正式任务仍须以实际数据字典和案例文本为准，不能根据数据集名称猜答案。

价值不在于图的数量，而在于防止静默改变数据、让每一处编码可解释，并使他人能够重跑和核对。

## 好作品

### 组成

- `SKILL.md`：Agent 触发条件、强制工作流、输入输出、异常处理和边界。
- `viz_engine.py`：可执行引擎，提供 `inspect`、`init-result`、`run`、`verify` 四个子命令。
- `PLAN_GUIDE.md`：完整计划格式、图型决策、字段/单位映射、清洗规则、误差公式、轴/对数检查、配色和导出规范。
- `examples/`：固定随机种子的合成 CSV、合成 case contract、八图计划与复现说明；不是正式案例或答案。
- 相邻 `validation/`：合成运行产物、失败测试、机器可读报告和测试脚本；不把运行二进制放入提交 Skill。

### 调用

在安装后的 Skill 环境中：

```bash
python /skills/weekly-skill/viz_engine.py inspect \
  --input-dir /input --output /app/work/inspection.json

python /skills/weekly-skill/viz_engine.py init-result \
  --case /input/case.json --output /app/output

# Agent 阅读实际任务/数据字典后编写 /app/work/plan.json
python /skills/weekly-skill/viz_engine.py run \
  --case /input/case.json --task /input/task.md \
  --plan /app/work/plan.json --output /app/output

python /skills/weekly-skill/viz_engine.py verify --output /app/output
```

只依赖已有 Python、NumPy、Matplotlib、Pillow 和标准库 SQLite；无安装步骤、无网络服务、无凭证。SQLite 以只读模式打开并限制为单条 SELECT/WITH。计划必须声明字段角色、原列名、显示名、单位、缺失/重复/异常值策略、图形映射和导出规格。

### 实现能力

- 图型：scatter、line、bar、box、violin、hist、parity、correlation。
- 数据诚信：原值快照和源哈希；缺失/非法/非有限值分字段计数；按图排除且从不插补；重复策略可选 `error/keep/drop` 并记录源行；IQR 异常仅标记、不自动删除。
- 视觉编码：Okabe–Ito 色盲友好色板配合形状/线型/纹理冗余；类别上限默认 8，超限失败而不 top-k；分类折线必须显式排序。相关矩阵按实际单元格背景亮度选择黑/白标注，避免深色单元格内黑字不可读。
- 统计定义：SD、SE、正态近似 95% CI（均值 ±1.96 SE），聚合单元 n；parity 的 MAE/RMSE/bias/R2；Pearson/Spearman 的 pairwise complete n，常量或小样本相关系数保持未定义。
- 轴安全：对数轴遇到非正值直接失败，不裁剪；柱状图强制零基线并拒绝对数轴；parity 使用同单位、同尺度、同范围和 1:1 线；直方图记录 FD/固定分箱及真实边界。
- 输出：每图真实 PNG（至少 300 dpi）+ SVG 矢量、绘图源行 CSV、适用统计 CSV、独立图注；PNG 解码/尺寸/DPI 和 SVG 结构自动预检；全文件 SHA-256 manifest 可独立复核。
- 合同：`result.json` 保留原 `case_id`、嵌入原 `output_contract`、填充所有声明字段，并显式列出未映射字段；支持在任何分析前写入 honest partial。

### 输入、输出和适用条件

输入为实际 `case.json/task.md`、CSV 或 SQLite 和一份案例专属 JSON 计划。输出为 `result.json`、质量/来源/清洗证据、图件、绘图数据、统计表、图注、日志及 manifest。字段语义和单位必须能够从提供材料确认；没有预测数据时不生成 parity，没有有序关系时不生成折线。

不适用或需额外工作：自动实验设计/模型拟合、显著性检验、精确 t/bootstrap 区间、自动分面、连续散点色标、双轴、地图比例尺、期刊专用 PDF 字体嵌入。SVG 是矢量交付，不生成 PDF。自动预检不等于人工视觉或科学审查。

## 好效果

已实际运行确定性合成示例，而非只提供建议文本：

- 一次完整执行生成 8/8 图型的 PNG + SVG，61 个原始行在显式重复策略后为 60 行；响应缺失在相关图中明确排除 1 行，无插补。
- 相关矩阵验证 pairwise n：剂量—预测为 60，涉及缺失响应的对应项为 59；柱图 control 组的 n、均值、样本 SD 和正态近似 CI 已用 NumPy 从清洗表独立重算一致。
- 自动测试 **10/10 组通过**，覆盖真实源/引擎/图件/manifest 哈希、PNG/SVG 预检、SQLite 读取与写入拒绝、非正对数值 honest partial、重复 error 策略、非法数值原值保留、9 组超限拒绝、对数柱图/parity 单位冲突/重复 x 折线拒绝、早期 partial 与原合同字段、文件篡改检测。
- 证据见相邻 `validation/VALIDATION.md`、`validation/validation_report.json`、`validation/artifacts/synthetic/output/result.json` 和 `validation/artifacts/test_processes.json`。
- v1.0.1 对实际打开的相关矩阵 PNG 发现深红底黑字对比不足后，改为按背景亮度选择黑/白标注；重跑上述 10/10 组回归全部通过，16 个合成单元格的文字/背景对比度最低实测为 4.709955:1，均不低于 4.5:1，并已打开新 PNG 复核。该检查仅限相关矩阵合成例，不是对所有图件或正式案例的全面视觉评审。

没有进行基础 Agent 与 Skill Agent 的公平对照实验，因此不声称相对增益数值或分数。上述测试证明的是本合成接口上的执行、数值一致性和失败防护，不是正式案例效果。未把开发中打开 PNG 的简易检查当作正式视觉评审；**没有实际人工视觉/出版评审、官方案例运行或科学结论验证，效果证据在这一维度仍是部分完成。**

未提供已核验的公开 GitHub 地址，因此不编造链接；`GITHUB_URL.txt` 明确标记为未提供。
