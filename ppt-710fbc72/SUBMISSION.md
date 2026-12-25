# 学术 PPT 模板与格式适配 Skill 提交说明

## 好任务

本作品处理“论文/研究材料 + 指定模板或起始 deck → 可编辑 PPTX + 实际 PDF/PNG”的整册适配任务。适用输入包括具有真实母版、版式和占位符的模板，以及要求在既有演示文稿上修改的起始 deck；听众、语言、时长、页数、来源限制和文件名均以案例为准。

该任务针对整册模板继承不完整、内容溢出后过度缩字、图表拉伸或错引、页脚页码被遮挡、字体替换只在导出后暴露等问题。作品不负责生成新的科学结论，也不处理没有科研来源的纯装饰性改版。科学内容正确性与 Office 技术检查分别记录，技术通过不等于科学质量认证。

## 好作品

### 调用与输入

平台将 Skill 安装至 `/skills/weekly-skill` 后，Agent 按 `SKILL.md` 执行：

1. `scripts/bootstrap.py` 读取实际 `/input/case.json`、`task.md` 和资源清单，保存精确 `case_id`、原始 `output_contract`、输入哈希、环境报告及早期部分结果。
2. Agent 阅读原始论文/材料、模板和起始 deck，建立 `source_ledger.json` 与 `slide_plan.json`；逐页指定真实版式、证据定位、图表用途和讲稿备注。
3. `scripts/validate_plan.py` 检查页数、证据、块级引用、图表路径、备注和示例占位符。
4. `scripts/build_deck.py` 以实际模板/起始 deck 为底稿构建，不从空白主题重做；保留 master/layout/theme，生成可编辑文字、表格、图片和备注，同时记录整册变更、逐页语义 diff 与哈希绑定版本。
5. `scripts/render_deck.py` 调用实际可用的 Office 渲染器生成 PDF 和逐页 PNG，保存命令、返回码、版本、页数及文件哈希。
6. Agent 检查每页渲染后写入 `visual_review.json`，再由 `scripts/validate_output.py` 合并原始契约并验证当前产物。

### 模板适配规则

- **真实继承：**逐页映射实际 layout 和占位符角色，保留主题字体、主题色、页面尺寸、页脚和页码；缺少占位符时选择最近的既有版式或建立可编辑对齐文本框，并记录替代，不更换母版。
- **整册一致：**标题、正文、图注、页脚使用统一字号/间距阶梯；规则覆盖所有页面，不只处理封面和前几页。通过 OOXML 语义指纹检查非预期页面变化。
- **溢出处理：**优先删减次要信息、拆页或更换合适版式，不以不可读的小字号强塞内容。
- **图表适配：**默认等比 contain；只有裁切区域不含科学信息且已记录时才 crop，禁止拉伸坐标轴和图例。图号、表号与正文引用同步核对。
- **证据与讲解：**每页主张连接论文页码、章节、图表或公式定位；备注补充解释、过渡、限制和问答，不重复朗读页面。
- **渲染闭环：**实际 PDF/PNG 与当前 PPTX 哈希绑定；逐页检查溢出、遮挡、字体替换、图像丢失、比例失真和模板元素可见性。

默认输出包括 `presentation.pptx`、`slide_plan.json`、`slide_diff.json`、`version_record.json`、`evidence_map.*`、`speaker_notes.md`、真实 PDF/PNG、`build_record.json`、`render_record.json`、`run_record.json`、`validation.json` 和 `result.json`。案例指定其他路径时以原始契约为准，同时保留规范侧车用于一致性校验。

构建依赖运行时提供的 Python、`python-pptx` 和 Pillow；渲染使用可用的 LibreOffice 兼容工具、Poppler 或 PyMuPDF。清单、计划校验和提交自检仅依赖标准库，脚本不自行联网安装依赖。

## 好效果

本提交不包含正式案例答案、白板或预测分数，也未声称完成平台的基础 Agent/Skill Agent 对照。可复核的增益机制是：同一页级计划驱动内容、模板版式、证据映射和备注；逐页 OOXML diff 暴露整册适配中的意外改动；版本归档与重新构建维持可恢复性；真实渲染及逐页视觉复核发现结构检查无法识别的导出缺陷。

模板损坏、占位符不足、字体缺失、图表源失效或渲染器不可用均不会被写成成功。流程保留可编辑产物、证据和错误记录，将状态标为 `partial` 或 `failed`，不生成占位预览，不覆盖原始输入。
