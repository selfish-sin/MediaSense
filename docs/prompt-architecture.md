# 提示词架构与相互关系

> 单一事实来源：`backend/services/prompt_builder.py`。本文是它的地图与裁决表，**不复制正文措辞**（措辞随时会变，规则以代码为准）。
>
> 维护约定（强制）：改动 `prompt_builder.py` 的任何维度、模块、公共块、拼装段序，必须在同一个提交里更新本文档与 `CONTEXT.md` 的索引行。文档过期 = 下次排障被误导。

## 1. 一句话结构

一次总结的提示词 = **8 个维度的模块正文**按**固定段序**拼起来 + **一段可在模板中心覆盖的公共输出纪律** + **字数/语言** + **待处理内容**。维度选择只决定「选哪个模块」，不决定「段落在哪」。

## 2. 八个维度

| 顺序 | key | 展示名 | 模块数 | 默认 | 在提示词里管什么 |
|---|---|---|---|---|---|
| 1 | `role` | 角色 | 9 | `general` | 人设与视角（通用/鉴赏/记录员/学者/技术/记者/创意/中医/智库分析师） |
| 2 | `content_type` | 内容类型 | 10 | `general` | 按体裁给关注点清单（教程/新闻/访谈/讲座/娱乐/学术/论述/事件/故事） |
| 3 | `mode` | 认知模式 | 4 | `general` | 最高层认知框架：通用（空）/社科深度特化/中医特化/现实研判 |
| 4 | `rules` | 分析立场 | 6 | `standard` | 忠实提炼 / 只描述不评述 / 深度分析 / 批判审视 / 理论审视 / 肯定为主 |
| 5 | `depth` | 深度 | 4 | `standard` | 分析粒度（快速浏览/标准/深度拆解/深度研究） |
| 6 | `output` | 输出形态 | 11 | `summary` | 结构与骨架（见 §5） |
| 7 | `word_count` | 字数 | 6 | `3000` | 篇幅区间（`prompts.WORD_COUNT_DESCS`，全部软约束） |
| 8 | `speech_fix` | 口误与转写纠错 | 1 | `balanced` | 转录误写与口误的判定纪律 |

`tone`（语气）已于 2026-10-17 删除：5 档各只有一句措辞描述，与 `role` 的文风、`rules` 的判断尺度重叠。历史任务与旧自定义配方里的 `tone` 键会被静默忽略（不报错、不影响拼装）；`prompts.TONE_DESCS` 只保留给旧 `summary_type` 提示词路径。

两点容易记错：

- **`DIMENSION_ORDER` 只决定 UI 展示顺序**（与前端 `utils/recipes.js` 的 `DIMENSION_KEYS` 一一对应），不影响提示词段序。
- 维度展示名与正文段落标题必须同词（`【分析立场】`/`【输出形态】`/`【口误与转写纠错】`…），有测试锁 `TestSectionTitleMatchesDimensionLabel`。
- **人设与纪律分工**（2026-10-17）：`role` 只写身份、视角与文风；具体纪律归 `mode`（认知框架）、`rules`（分析立场）与公共块。同一套纪律在两处各写一版，模型注意力会被稀释。

## 3. 拼装段序（代码实际顺序）

```
角色 role
认知模式 mode
内容类型 content_type
分析立场 rules
口误与转写纠错 speech_fix
深度 depth
【输出纪律】            ← 公共块，代码注入；模板中心可整段覆盖
输出形态 output
【自定义指引】           ← 仅当传了 custom_prompt
字数 + 输出语言
【待处理内容】
```

段间用 `\n\n---\n\n` 分隔。`full_override` 非空时**上述全部跳过**，只做 `{{CONTENT}}` 注入。

**为什么输出纪律夹在深度与形态之间**：它是所有形态共用的呈现约定（定位符、引述、记号、层级、篇幅取舍），必须先于具体骨架被读到；放进任一形态模板里都会变成"只有那个形态遵守"。

## 4. 冲突裁决表

| 冲突 | 谁优先 | 落地位置 |
|---|---|---|
| 公共块标签 vs 认知模式标签体系（reality 四层归属、tcm 五级引文、rules=deep 确定性标注） | 认知模式 | 公共块「标注让位」 |
| 口误纠错 vs 直接引语/经典条文 | 引语逐字保留 | `speech_fix` 第三条 |
| 字数 vs 形态骨架/深度 | 结构与要点完整优先；字数档全部是区间软约束，不注水 | 公共块「取舍」+ `prompts.WORD_COUNT_DESCS` |
| 「有依据」vs「只是说了」 | 依据只算素材里实际给出的理由/数据/引文/案例；没给就写「未给出依据」 | 公共块「依据」 |
| 各维度都想标「存疑」 | 只按公共块「不确定」一种标法，模式另有体系时让位 | 公共块「不确定」 |
| 模板占位符 | `<…>`、`（依此类推）`、`……` 不写进输出 | 公共块「结构」 |
| 时间戳放哪 | 章节/环节标题 + 原文复述引用处；正文要点与评价不逐条加 | 公共块「定位」＋ chapters 骨架 |
| 源文本没有时间轴 | 章节/页码/顺序号，不臆造 | 公共块「定位」 |
| 数学表达式怎么写 | **必须**写在 `$…$`（行内）/ `$$…$$`（独占块）里，给出完整表达式、不许只写公式名称，定界符成对 | 公共块「记号」 |
| 模型想用 LaTeX 表达结构关系 | 禁止（`\text{}`/`\frac{}` 只许出现在公式里），改用箭头/冒号/斜杠/括号/表格 | 公共块「记号」 |
| 公式要不要配一句文字说法 | 要：txt/docx/pdf 导出会把公式降级成可读文本，同一层关系不能只靠公式承载 | 公共块「记号」 |
| 形态自带的评价栏目 vs 明令不褒贬的立场/角色（`rules=descriptive`、`role=recorder`） | 立场/角色优先，评价类栏目整节不写、不换个说法补回来 | 公共块「取舍」 |
| `mode=reality` 第 8 条「不另设每章固定栏目」 vs `chapters` 骨架 | 形态明确要求的每章栏目（原文复述/本章要点/核心观点）照写，此外不另设、不分配额 | `mode=reality` 第 8 条 |

★ 裁决必须落在模型读得到的正文里：本表是给人看的备忘，**模型只能读到拼装后的 prompt**，所以每条裁决都要同时在 prompt_builder 的对应段落有同一个说法（2026-10-17 补的三条都在公共块/mode 正文里）。

## 5. 输出形态对照

★ = 配方在用（"常用"集合，改结构时优先照顾）；其余四个无配方引用。

| key | 名称 | 骨架 | 定位符 |
|---|---|---|---|
| ★ `summary` | 综合摘要 | 核心主题 / 主要内容 / 关键细节 / 一句话总结 | 公共块 |
| ★ `chapters` | 章节分析 | 整体综述 / 分章（原文复述·本章要点·核心观点）/ 整体评价 | 章标题 + 原文复述 |
| ★ `bullets` | 要点列表 | 一句概括 + 关键要点 + 值得记住的一句话 | 公共块 |
| ★ `process_ledger` | 过程盘点表 | 发生了什么 / 过程盘点（讲了什么·凭什么这么说·用到的材料·产出变化）/ 未能确定 | 环节标题（时段） |
| ★ `viewpoints` | 观点梳理 | 核心主张 / 逐观点（讲了什么·凭什么这么说·值得取·用时留意）/ 内容线索 / 一句话收获 | 公共块 |
| ★ `steps` | 操作步骤 | 目标与适用场景 / 前置准备 / 操作步骤 / 验证与常见问题 | 不需要 |
| ★ `dialogue` | 对话梳理 | 对话概况 / 议题交锋（按发言者）/ 分歧与共识 / 值得记住的话 | 公共块 |
| `qa` | 问答对 | 6-10 组 Q/A | 不需要 |
| `timeline` | 时间线 | 内容走向 / 时间表格 / 关键转折 | 表格为主 |
| `comparison` | 对比表格 | 维度表格 + 补充说明 | 不需要 |
| `freeform` | 自由格式 | 自行决定 | 公共块 |

## 6. 配方矩阵（11 个预设）

| key | 名称 | role | mode | rules | output | depth | word_count |
|---|---|---|---|---|---|---|---|
| `general_summary` | 📄 通用总结 | general | general | standard | summary | standard | 3000 |
| `deep_research` | 🧠 理论深度研究 | academic | social_science | theoretical | chapters | deep | 10000 |
| `tcm_lecture` | 🌿 中医讲堂精编 | tcm | tcm | deep | chapters | deep | 10000 |
| `course_notes` | 📝 课程深度笔记 | academic | social_science | deep | chapters | deep | 10000 |
| `quick_watch` | 📺 速看提要 | general | general | standard | bullets | quick | 500 |
| `process_inventory` | 📋 过程盘点（不评价） | recorder | general | descriptive | process_ledger | standard | 3000 |
| `insight_digest` | 💡 观点提炼（正面为主） | appreciator | general | affirmative | viewpoints | standard | 3000 |
| `news_brief` | 📰 新闻要点 | journalist | general | standard | summary | standard | 3000 |
| `tutorial_steps` | 🔧 教程步骤拆解 | tech | general | standard | steps | standard | 3000 |
| `talk_digest` | 🎙️ 对话观点整理 | general | general | standard | dialogue | standard | 3000 |
| `reality_briefing` | 🎯 现实研判 | analyst | reality | deep | chapters | deep | 10000 |

配方只定义它用到的维度；前端 `matchRecipeKey` 只比较配方定义过的键，所以新增维度不会让老配方失效。

## 7. 覆盖与自定义的三条通道

| 通道 | 入口 | 作用范围 | 是否覆盖公共块 |
|---|---|---|---|
| 公共输出纪律覆盖 | 模板页 → **公共输出纪律**标签页（`GET/PUT/DELETE /api/summary/output-discipline`） | 公共块整段正文 | 是（默认 + 已自定义标记 + 恢复默认） |
| 维度模块覆盖 | 模板页 → 模块编辑器（`prompt_module_overrides` 表） | 单个维度的单个模块正文 | 否 |
| 维度级追加指引 | 选择器「+ 自定义」/ `custom_prompt` | 追加一段【自定义指引】 | 否 |
| 完全自定义 | 模板页 `full_override` | 接管整个提示词，跳过全部维度 | 是（整段替换，连公共块一起顶掉） |

公共块的覆盖文本与模块覆盖共用 `prompt_module_overrides` 表，但用保留 key `__global__` / `output_discipline` 存放——它们不在 `PROMPT_DIMENSIONS` 里，所以不会出现在维度选择器与模块树里；删除该行即恢复代码默认。

## 8. 已知坑

1. **提示词正文是用户资产**：没有明确需求不得改措辞；确认要改时同步更新 `tests/test_prompt_builder.py::TestPromptTextRestored` 的授权记录。
2. **别把规则抄进形态模板**：定位符/引述/层级/篇幅都在公共块，形态模板只留骨架。抄第二份 → 改一处忘一处。
3. **字数档已全部区间化（2026-10-17）**：此前 `3000/5000/10000/20000` 是"绝对不允许少于"的硬下限，配 `bullets`/`steps` 这类短形态时模型只能靠排比与重复凑数。现在四档都写成区间 + "按内容密度取舍，不靠排比与重复凑数"，未知/历史自定义档位也走软兜底。别再把硬下限加回来。
4. **LaTeX 的渲染边界（2026-10-17 更新）**：界面（结果区/追问）用 KaTeX、导出 HTML 用 MathML，两者能正常排版；但 **txt/docx/pdf 只做纯文本降级**（`\frac{a}{b}`→`(a)/(b)`）。所以公式只许写在 `$…$`/`$$…$$` 里且定界符成对——把结构关系写成公式，导出件就会退化成 `(a)/(b)` 式文本；公共块「记号」因此也要求「同一层关系不要只靠公式表达，正文也要能用话说清」。改这条要连 `md_render._latex_to_plain` 一起想。
5. **分批模式**：`ai_processor` 按字数自适应切块，每块各调一次 `build_modular_prompt`（同一套维度、不同片段）；`full_override` 不分块。
6. **导出件只消费渲染后的块结构**：提示词里加表格/标题要保证 `services/md_render` 能解析，否则 docx/pdf 丢结构。
7. **删维度要留兼容出口**：`tone` 删除后，历史任务/旧自定义配方仍带该键——`build_modular_prompt` 只读已知键，多余键静默忽略；`get_default_dimensions()` 不再返回它，前端 `DIMENSION_KEYS` 必须同步删，否则选择器会渲染一个后端不认识的维度。
8. **覆盖公共块时保留标题**：`rules=descriptive/affirmative`、`mode=reality` 里有「按【输出纪律】执行」的交叉引用；用户漏写 `【输出纪律】` 时 `_output_discipline()` 会自动补一行，但别在模板里主动删这个标题。

## 9. 怎么观察、怎么验证

- **观察**：工作台维度选择器底部「提示词预览」→ 右上角「下载 .md」，得到带维度选择表的完整拼装结果；分批模式下"待处理内容"每批不同。
- **改公共块**：模板页 →「公共输出纪律」标签页（默认/已自定义两种状态、可填入默认文本、恢复默认）。改完立刻影响之后的每次总结，老结果不变。
- **改单个模块**：模板页 → 维度模块编辑器，按维度/模块定位，保存后选择器与预览同步。
- **验证**：`python verify.py backend`（ruff + pytest；提示词改动必须跑）。若 IDE 注入了 `PYTHONPATH=...\vendor\shim`，它的删除拦截会让 pytest 假报失败，先 `$env:PYTHONPATH=''`。
- **结构锁**：`TestSectionTitleMatchesDimensionLabel`（标题同词）、`TestOutputDiscipline`（公共块位置/唯一/时间戳/公式定界符）、`TestSpeechFix`（纠错三要素）。

## 10. 变更记录

- 2026-10-17（第一批）：新增【输出纪律】公共块；`speech_fix` 精简为三条；七个常用形态删重复句；chapters 去掉写死字数；时间戳收敛到标题与原文复述；禁用 LaTeX。
- 2026-10-17（第二批）：字数四档改区间软约束（含未知档兜底）；公共块补「依据」「不确定」「占位符」「结构优先于字数」；chapters 加章节标题实指要求；`role` 的 academic/tcm/analyst/appreciator 只留身份与姿态（纪律归 `mode`/`rules`），`rules=descriptive/affirmative` 的存疑写法改为引用公共块。
- 2026-10-17（第三批）：删除「语气」维度（9→8，风格归 `role`，旧 `tone` 键静默忽略）；公共输出纪律改为可在模板中心整段覆盖（保留 key `__global__` / `output_discipline`，独立 GET/PUT/DELETE 端点，恢复默认仅本机可发起）。
- 2026-10-17（第四批，用户授权改公共块一处措辞）：公共块「记号」由**全禁 LaTeX** 改为**数学表达式允许写在 `$…$`/`$$…$$` 内**（定界符成对），结构关系仍禁用 LaTeX；配套前端 KaTeX 渲染与 HTML 导出 MathML（见 `CONTEXT.md` 数学公式条目），txt/docx/pdf 走纯文本降级。
- 2026-10-17（第五批，同一条纪律收紧，用户授权）：实测发现「**允许** ≠ 模型会写」——同一份纯数学素材，默认模型产出 5168 字、`$` 计数 **0**（只写「质能等价公式」这类名称）；在素材里明确要求后才产出 244 个 `$`。故措辞改为「写出公式时**必须**用 `$…$`/`$$…$$`，给出完整表达式、**不许只写公式名称**」。回归：`TestOutputDiscipline.test_math_only_inside_dollar_delimiters`。
- 2026-10-17（第六批，复查结论，用户「按推荐全做」）：①公共块「取舍」补裁决半句——所选立场/角色明令不褒贬时，形态自带的评价类栏目（如 chapters「整体评价」）整节不写，解决 `rules=descriptive` / `role=recorder` 配 chapters 的硬冲突；②公共块「记号」补「同一层关系不要只靠公式表达」（txt/docx/pdf 会降级）与「金额照常写不转义」；③`mode=reality` 第 8 条由「除原文复述外不另设每章固定栏目」改为「形态要求的每章栏目照写，此外不另设」——它引用的 chapters 骨架本来就写死了原文复述/本章要点/核心观点，原措辞让这条纪律在唯一引用它的 `reality_briefing` 配方里自我架空。回归：`TestCrossDimensionArbitration`。
