# 提示词输出形态统一与口误纠错精简 - PRD

## 需求
2026-10-17 用户口述（整理后）：

1. 「口误与转写纠错」纪律**简写**，并把散在各处的同一套说法**集中到一处**；简写不等于削弱判断力——模型仍要能分辨哪些是误写。
2. 重点在**章节分析**的输出格式；输出形态那里**统一**一下，只改常用的几个。
3. 先定方案再动手。

## 现状问题（证据）
- `speech_fix` 模板 4 条约 300 字，且模板内留手工断行（`术语还原必须\n  符合…`），模型读到的是碎句。
- 纠错/保真话术散三处：`speech_fix`、`mode=reality` 第 8 条、`output=chapters`「分章与引用纪律」，措辞各异、互不引用。
- 定位符/引述纪律只有 `chapters` 自带，换形态即丢失；`process_ledger` 与 `viewpoints` 同一栏目两种叫法。
- `chapters` 写死「300-600 字整体综述」「200-400 字整体评价」，与「字数」「深度」维度冲突（同类 bug 2026-10-11 在 depth 修过一次）。

## 验收标准
- [x] 新增 `_output_discipline()`【输出纪律】公共块，由 `build_modular_prompt` 在输出形态之前注入且只注入一次
- [x] 公共块含：定位符单点/时段写法、引述与转述区分、标签让位（认知模式已有标签体系时以模式为准）、`##`/`###` 两级、命中才写且形态不写死字数
- [x] `speech_fix` 压到 3 条，保留「学科术语体系 + 上下文语境」「缺一不改」「通行写法」「不通顺化」「逐字保留」
- [x] summary / bullets / chapters / process_ledger / viewpoints / dialogue 删除与公共块重复的句子
- [x] `chapters` 去掉写死字数，保留话题归并、非时间序、跨片段多时间戳三条章节特有规则
- [x] `process_ledger` 与 `viewpoints` 栏目名统一为「凭什么这么说」
- [x] `mode=reality` 第 8 条改为引用公共块，不再自带一套定位/纠错说法
- [x] 回归测试：公共块位置与唯一性、chapters 无写死字数、形态不重复时间戳指引、speech_fix 三条无断行

## 不做项
- 不动 `qa / timeline / comparison / freeform`（无配方引用，不在「常用」范围）
- 不动 `ai_processor._CORRECTION_PROMPTS`（转录校正链，用户明确本次只改总结侧）
- 不改各形态的信息结构，不合并模块，不动拼装段序

## 影响范围
- `backend/services/prompt_builder.py`（speech_fix、output 六档、mode=reality、新增公共块与注入点）
- `backend/tests/test_prompt_builder.py`（回退锁文档 + 新增 TestOutputDiscipline）

## 补充（同日第二、三批：体检 1-9 项）

用户追加「修吧 1-7，按推荐」→「全修，公共块你要想好怎么在前端管理」：

- 第二批（1-4、6、7）：字数四档改区间软约束；公共块补「依据」「不确定」「占位符」「结构优先于字数」；chapters 章节标题实指；`rules=descriptive/affirmative` 存疑写法引用公共块。
- 第二批（5）：`role` 的 academic/tcm/analyst/appreciator 只留身份与文风，重复纪律归 `mode`/`rules`；中医能力锁改为锁拼装结果。
- 第三批（8）：删除「语气」维度（9→8），旧 `tone` 键静默忽略；前端 `DIMENSION_KEYS`/默认值/配方同步。
- 第三批（9）：公共输出纪律可在模板中心整段覆盖——保留 key `__global__`/`output_discipline` 复用覆盖表，独立 `GET/PUT/DELETE /api/summary/output-discipline`，模板页新增「公共输出纪律」标签页（默认/已自定义标记、填入默认、保存、恢复默认）。

## 风险与回滚
- 风险等级：M1（提示词正文属用户资产，改动跨「提示词正文 + 测试锁」两处，方案清晰无需切片）
- 不可逆操作：无（纯文本模板）
- 回滚方式：`git revert 31b2e2f`
