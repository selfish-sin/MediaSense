# 阅读类配方 - Design

## 架构

沿用「8 维度模块 + 一条公共输出纪律 + 待处理内容」的拼装结构，只做三处**纯增量**：

1. **跳过档位**：在 `_DIMENSION_DEFS` 的 `role` / `rules` / `depth` / `word_count` / `speech_fix` 末尾各加一个 `none` 模块，模板为空串。`_get_module_template` 命中空模板后 `build_modular_prompt` 自然跳过该段，不需要新的分支逻辑。
   - `mode` / `content_type` 已有空模板的 `general` 档，不再加 `none`，避免同一语义两种写法。
   - `output` 不加 `none`：`freeform` 已覆盖「不固定结构」，且公共输出纪律只在 output 段非空时注入——加 `none` 会连公共纪律一起跳过。
   - `word_count` 不是模块模板：`prompts.WORD_COUNT_DESCS` 增 `none: ""`，`_get_word_count_desc` 返回空串即不拼篇幅段。另在 `build_modular_prompt` 内做一条语义保护：`word_count=auto` 且 `depth=none` 时按 `none` 处理，避免篇幅描述引用一个不存在的「深度」档。
2. **两种阅读形态**：新增 `role=editor`、`output=close_reading`、`output=case_review`，各自只写本题材的骨架与写法，不复制公共纪律（定位符/引述/层级仍在公共块）。
   - `close_reading`：三块——追问什么 / 跟着原片展开（`###` 按实际先后）/ 前后照应（可选）。
   - `case_review`：四块——这一案的关键 / 病程与判断（`###` 按病程节点，容器标题固定）/ 讲者事后的复盘（可选）/ 未确定之处。
   - 两条配方均用 `rules=descriptive` 收住评价与外部补充，用 `none` 跳过 `mode/content_type/depth/word_count`，只保留 `speech_fix=balanced`。
3. **分批声明**：`prompt_builder.OUTPUT_BATCH_SPEC` 成为合批的唯一事实源：

```python
OUTPUT_BATCH_SPEC = {
  "chapters": {"whole": [("## 整体综述", True, ""), ("## 整体评价", True, "evaluation")],
               "container": "", "numbering": "chapter"},
  "study_chapters": {...},
  "tcm_chapters": {...},
  "briefing_report": {...},
  "close_reading": {"whole": [("## 这段内容在追问什么", True, ""), ("## 前后照应", False, "")],
                    "container": "## 跟着原片展开", "numbering": "ordinal"},
  "case_review": {"whole": [("## 这一案的关键", True, ""), ("## 讲者事后的复盘", False, ""),
                            ("## 未确定之处", True, "")],
                  "container": "## 病程与判断", "numbering": "ordinal"},
}
```

`output_batch_plan(dimensions)` 过滤掉禁评立场（`rules=descriptive` / `role=recorder`）下的 `evaluation` 栏目，返回 `{titles, optional, container, numbering}`；非分章形态返回 `None`。

## 契约

- `GET /api/summary/dimensions|recipes|deep-config` 结构不变，只在数组里多出模块/配方；前端选择器与配方条自动消费，不需要改组件。
- 配方仍含全部 8 个维度键（`test_each_recipe_has_dimensions` 锁 8），跳过用 `none` 表达，`matchRecipeKey` 的精确比对语义不变。
- `precheck`：`none` 视为合法档位，不再触发 `empty_template`；`effective_word_count` 映射 `none → none`。
- 分批路径：`ai_processor` 不再从模板抓 `##` 行，改用 `output_batch_plan`；`_assemble_batched` 新增可选参数 `container` 与 `optional_titles`（默认值保持旧调用兼容），`_renumber_chapters` 新增 `numbering` 参数（`chapter` / `ordinal`）。
- `batch_whole_once.py` 的 3 参调用与 `CHAPTER_FORMS` 保持可用；该开关默认关闭，不在本轮扩展。

## 数据模型

无数据库/Schema 变更。新增内容全部是代码常量：
`PROMPT_DIMENSIONS` 模块、`RECIPES` 条目、`WORD_COUNT_DESCS['none']`、`OUTPUT_BATCH_SPEC`。
历史任务存的维度值不含 `none`，读取路径不需要迁移。

## 分批语义（新增形态）

长素材（`word_count=none` 时仍按 80000 字切批）：

1. 各批提示词追加「本批只写 `###` 正文，不写任何 `##` 行」；
2. 合并时 `ordinal` 风格统一编号（`### 1. 标题`），`chapter` 风格仍为 `### 第一章 标题`；
3. 一次汇总调用只补全篇栏目；
4. 装配时按声明顺序插入：首个栏目 → 容器标题 + 章节正文 → 其余栏目；可选栏目缺失不写占位，必写栏目缺失保留「（本栏目未生成）」并可见。

## 回滚形态

删除 5 个 `none` 档、`editor` 角色、两个形态、两条配方与 `OUTPUT_BATCH_SPEC`；把 `ai_processor` 恢复为从模板解析 `##` 的旧实现。既有提示词正文与配方未动，回滚后旧输出逐字节不变。

## 协作模式

后端先行（核心是提示词内容与拼装规则），前端只做真实浏览器验收，不改代码。

## 验证计划

- `pytest backend/tests/test_prompt_builder.py backend/tests/test_precheck.py backend/tests/test_ai_processor.py backend/tests/test_batch_digest.py`
- 新增回归：`none` 段落消失、`auto+none` 无篇幅段、两个新配方拼装内容、示例大章标题不进全篇栏目、可选栏目不误报、容器与序号风格。
- `python verify.py backend`；前端 `npm run lint` + `npm test` + `npm run build`（确认无代码改动也未被新数据打破）。
- 7001 真实页面：配方下拉、维度「不注入」、预览正文、console。
- **不**发起真实模型调用；新旧成稿质量对比留给用户按评审方法试跑。
