# Design：提示词维度 8→6 合并

## 合并映射（单一事实源 = prompt_builder.py）
| 旧 role | 旧 mode | 新 role 模块（人设+认知一段注入） |
|---|---|---|
| general | general（空） | `general`（原 role 文案，无认知附加） |
| appreciator | general | `appreciator`（原 role 文案） |
| recorder | general | `recorder`（原 role 文案） |
| editor | general | `editor`（原 role 文案） |
| academic | social_science | `academic`（role 身份 + 社科四层认知/置信度/思想史） |
| tcm | tcm | `tcm`（role 身份 + 中医引文分级/辨证链等纪律） |
| analyst | reality | `analyst`（role 身份 + 现实研判纪律） |
| none | general | `none`（空） |

`mode` 维度删除；`mode=general` 空模板随之消失。

| 旧 depth | 旧 word_count | 新 depth 模块（深度与篇幅一段注入） |
|---|---|---|
| quick | auto→brief | `quick`（快速浏览 + 篇幅≤500 字） |
| standard | auto/normal | `standard`（标准总结 + 3000–5000 字） |
| deep | auto/full | `deep`（深度拆解 + ≥12000 字） |
| none | none | `none`（空，不注入篇幅约束） |

`word_count` 维度删除；`auto` 跟随语义并入各档，`unlimited`（0 配方）删除。**不再在末尾单独拼【篇幅】说明段**：字数描述并入 depth 模块正文。

## 拼装顺序（删段不换序）
role(含认知) → content_type → rules → speech_fix → depth(含篇幅) → 【输出纪律】 → output → 自定义 → 输出语言 → 内容。
- 原【社科深度特化·认知模式】等标题并入 role 段；role 段本无标题，合并后以认知标题开头。
- 公共块「篇幅按『篇幅』档…」整句措辞改为指向「深度与篇幅」；`none` 替换常量同步改词（保留只在 none 档替换、其余逐字不变）。
- `_WORD_COUNT_DISCIPLINE`/`_WORD_COUNT_DISCIPLINE_NONE` 常量改名或保留内容但改触发条件为 `depth=none`。

## 历史键归一（兼容出口）
`build_modular_prompt` / `run_precheck` / `ai_processor` 读取前调用 `_normalize_dimensions(dims)`：
- `mode` 键：若 role 已是合并档（general/academic/tcm/analyst/recorder/appreciator/editor/none），忽略 mode（等价组合本就一致）；手工交叉组合按上表就近映射，`mode=general` 忽略。绝不因多余键报错。
- `word_count` 键：仅用于 `effective_word_count` 的分批阈值与预检展示；depth 存在时以 depth 为准，忽略 word_count；`word_count=auto` 按 depth 映射；无 depth 才回落旧数字档。
- `tone`/`language` 仍静默忽略（测试锁定）。

## 契约不变
- 输出语言固定简体中文，纪律仍在末尾拼。
- `full_override` 仍跳过一切维度。
- 自带纪律形态（case_review）的 standalone 判定移除 mode/word_count 参与。
- 8→6 后 `dimensions_to_legacy_summary_type` 仍按 depth/output 映射，不受影响。

## 变更清单
- 后端：`prompt_builder.py`（_DIMENSION_DEFS、DIMENSION_ORDER、build、归一化、公共块措辞）、`precheck.py`、`ai_processor.py`、`batch_whole_once.py`（仅输出形态，不变）。
- 前端：`utils/recipes.js`（DIMENSION_KEYS）、`stores/settingsStore.js`（默认值/配方应用/兼容字段）。
- 测试：`test_prompt_builder.py`（8→6 锁、配方键数、各测试 dimensions 字典）、`test_precheck.py`/`test_ai_processor.py`（若含 mode/word_count）。
- 文档：`docs/prompt-architecture.md`、`CONTEXT.md`。

## 回滚
每逻辑单元单独 commit；回滚按单元 `git revert`。最后一并提交留作整体回退点。
