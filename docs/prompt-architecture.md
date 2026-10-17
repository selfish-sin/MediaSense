# 提示词架构与相互关系

> 单一事实来源：`backend/services/prompt_builder.py`。本文是它的地图与裁决表，**不复制正文措辞**（措辞随时会变，规则以代码为准）。
>
> 维护约定（强制）：改动 `prompt_builder.py` 的任何维度、模块、公共块、拼装段序，必须在同一个提交里更新本文档与 `CONTEXT.md` 的索引行。文档过期 = 下次排障被误导。

## 1. 一句话结构

一次总结的提示词 = **9 个维度的模块正文**按**固定段序**拼起来 + **一个不可覆盖的公共输出纪律块** + **语气/字数/语言** + **待处理内容**。维度选择只决定「选哪个模块」，不决定「段落在哪」。

## 2. 九个维度

| 顺序 | key | 展示名 | 模块数 | 默认 | 在提示词里管什么 |
|---|---|---|---|---|---|
| 1 | `role` | 角色 | 9 | `general` | 人设与视角（通用/鉴赏/记录员/学者/技术/记者/创意/中医/智库分析师） |
| 2 | `content_type` | 内容类型 | 10 | `general` | 按体裁给关注点清单（教程/新闻/访谈/讲座/娱乐/学术/论述/事件/故事） |
| 3 | `mode` | 认知模式 | 4 | `general` | 最高层认知框架：通用（空）/社科深度特化/中医特化/现实研判 |
| 4 | `rules` | 分析立场 | 6 | `standard` | 忠实提炼 / 只描述不评述 / 深度分析 / 批判审视 / 理论审视 / 肯定为主 |
| 5 | `depth` | 深度 | 4 | `standard` | 分析粒度（快速浏览/标准/深度拆解/深度研究） |
| 6 | `output` | 输出形态 | 11 | `summary` | 结构与骨架（见 §5） |
| 7 | `tone` | 语气 | 5 | `学术严谨` | 只有一句措辞描述（`prompts.TONE_DESCS`） |
| 8 | `word_count` | 字数 | 6 | `3000` | 篇幅下限/区间（`prompts.WORD_COUNT_DESCS`） |
| 9 | `speech_fix` | 口误与转写纠错 | 1 | `balanced` | 转录误写与口误的判定纪律 |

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
【输出纪律】            ← 公共块，代码注入，不可被模板中心覆盖
输出形态 output
【自定义指引】           ← 仅当传了 custom_prompt
语气 + 字数 + 输出语言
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
| 模型想用 LaTeX 表达结构 | 禁止（`$…$`/`\text{}`/`\frac{}`），改用箭头/冒号/斜杠/括号/表格 | 公共块「记号」 |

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
| 维度模块覆盖 | 模板页 → 模块编辑器（`prompt_module_overrides` 表） | 单个维度的单个模块正文 | 否（公共块是代码注入） |
| 维度级追加指引 | 选择器「+ 自定义」/ `custom_prompt` | 追加一段【自定义指引】 | 否 |
| 完全自定义 | 模板页 `full_override` | 接管整个提示词，跳过全部维度 | 是（整段替换） |

## 8. 已知坑

1. **提示词正文是用户资产**：没有明确需求不得改措辞；确认要改时同步更新 `tests/test_prompt_builder.py::TestPromptTextRestored` 的授权记录。
2. **别把规则抄进形态模板**：定位符/引述/层级/篇幅都在公共块，形态模板只留骨架。抄第二份 → 改一处忘一处。
3. **字数档已全部区间化（2026-10-17）**：此前 `3000/5000/10000/20000` 是"绝对不允许少于"的硬下限，配 `bullets`/`steps` 这类短形态时模型只能靠排比与重复凑数。现在四档都写成区间 + "按内容密度取舍，不靠排比与重复凑数"，未知/历史自定义档位也走软兜底。别再把硬下限加回来。
4. **LaTeX 会在四处同时坏**：网页预览、txt、docx、pdf 都只显示源码。所以禁在提示词层，靠前端渲染只修一处。
5. **分批模式**：`ai_processor` 按字数自适应切块，每块各调一次 `build_modular_prompt`（同一套维度、不同片段）；`full_override` 不分块。
6. **导出件只消费渲染后的块结构**：提示词里加表格/标题要保证 `services/md_render` 能解析，否则 docx/pdf 丢结构。

## 9. 怎么观察、怎么验证

- **观察**：工作台维度选择器底部「提示词预览」→ 右上角「下载 .md」，得到带维度选择表的完整拼装结果；分批模式下"待处理内容"每批不同。
- **验证**：`python verify.py backend`（ruff + pytest；提示词改动必须跑）。若 IDE 注入了 `PYTHONPATH=...\vendor\shim`，它的删除拦截会让 pytest 假报失败，先 `$env:PYTHONPATH=''`。
- **结构锁**：`TestSectionTitleMatchesDimensionLabel`（标题同词）、`TestOutputDiscipline`（公共块位置/唯一/时间戳/LaTeX）、`TestSpeechFix`（纠错三要素）。

## 10. 变更记录

- 2026-10-17（第一批）：新增【输出纪律】公共块；`speech_fix` 精简为三条；七个常用形态删重复句；chapters 去掉写死字数；时间戳收敛到标题与原文复述；禁用 LaTeX。
- 2026-10-17（第二批）：字数四档改区间软约束（含未知档兜底）；公共块补「依据」「不确定」「占位符」「结构优先于字数」；chapters 加章节标题实指要求；`role` 的 academic/tcm/analyst/appreciator 只留身份与姿态（纪律归 `mode`/`rules`），`rules=descriptive/affirmative` 的存疑写法改为引用公共块。
- 待定：语气维度是否降维（9→8）；公共块是否做成可在模板中心覆盖。
