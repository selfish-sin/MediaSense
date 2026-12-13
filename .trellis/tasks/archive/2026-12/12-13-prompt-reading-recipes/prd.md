# 阅读类配方：可跳过维度 + 原片精读 + 医案思维复盘 - PRD

## 需求

在不改动任何既有提示词正文、不改变既有配方默认行为的前提下，给模块化提示词系统补两种「阅读」配方，并让配方可以显式跳过某些维度：

1. **维度可跳过**：`role` / `rules` / `depth` / `word_count` / `speech_fix` 各增加一个 `none`（不注入）档位。配方可以显式把某维度设为 `none`，拼装时整段不写；`mode=general` / `content_type=general` 已经是空模板，不重复加 `none`；`output` 仍必选（无固定结构用现有 `freeform`）。
2. **📖 原片精读**（`close_reading`）：按原片先后还原每一次转折、例子、限定与前后照应；不评价、不补外部知识、不另起「启示/应用」。面向讲座、访谈、创作过程，长片可用。
3. **🩺 医案思维复盘**（`tcm_case_review`）：中医医案专用，按「情况出现 → 最初判断 → 哪一步改变 → 受什么约束 → 处置与结果」还原讲者的临床判断过程；分清患者自述、前医处置、讲者推测、实际处置与已观察结果；不生成新诊疗方案、不把反问写成建议。
4. **合批修复（落地前置）**：新配方必须能处理长素材。现行 `_output_whole_titles` 把模板里的示例大章标题（`## 第一部分 [MM:SS]…`）当成真实全篇栏目，合批时装配出「…（本栏目未生成）」而任务仍标 complete。改为在 `prompt_builder` 显式声明每种分章形态的全篇栏目（必写/可选/评价类）、章节容器与编号方式，分批指令与最终装配共用这一份声明。

## 具体例子

- 工作台「配方」下拉新增「📖 原片精读」「🩺 医案思维复盘」；选中后维度选择器显示若干维度为「不注入」，提示词预览里确实没有对应段落。
- 选「📖 原片精读」跑一条 40 分钟访谈：成稿只有「这段内容在追问什么 / 跟着原片展开 / 前后照应」，没有「整体评价」「应讲而未讲」「现实启示」；每次转折前后说法都在，时间定位能回查。
- 选「🩺 医案思维复盘」跑一条医案串讲：能看出「最初判断 → 哪条线索改变了它 → 还受什么约束」，谁说的、什么时候说的分得开；没有开方的小节不出现空方药栏，转录疑字标 `[听辨待核]`，不新增处方。
- 用现有「🌿 中医讲堂精编」跑同一条医案：行为与改动前逐字节一致（旧配方不动）。
- 一条 8 万字以上的长访谈走「原片精读」：分批后仍只有一份「这段内容在追问什么」，章节连续，不再出现「第一部分 [MM:SS]…（本栏目未生成）」。

## 验收标准

- [ ] `PROMPT_DIMENSIONS` 中 `role/rules/depth/word_count/speech_fix` 各有 `none` 档，模板为空；拼装后对应段落整段消失，且不影响未选 `none` 的任何既有配方。
- [ ] 新增 `editor` 角色、`close_reading` / `case_review` 两个输出形态，`RECIPES` 新增 `close_reading` / `tcm_case_review` 两条，均含全部 8 个维度键（跳过的维度写 `none`）。
- [ ] 新形态的提示词正文不含评价栏、不设最低字数/章数，不与既有形态共用措辞；既有配方与既有形态正文零改动。
- [ ] `word_count=none` 不拼篇幅段；`depth=none` + `word_count=auto` 同样不拼篇幅段（避免引用不存在的深度档）。
- [ ] `precheck` 接受 `none`（不再按「正文为空」拦截），`tcm×standard` 冲突登记保持原样。
- [ ] 分批声明：`chapters/study_chapters/tcm_chapters/briefing_report` 的全篇栏目不再包含示例大章标题；可选栏目缺失时不写「（本栏目未生成）」；`close_reading` / `case_review` 长素材走「各批只写章节 → 一次汇总全篇栏目 → 按声明装配」，章节容器与顺序正确。
- [ ] 定向 pytest（prompt_builder / precheck / ai_processor / batch_digest）全绿；`verify.py backend` 全绿；前端无代码改动，vitest 与 build 仍绿。
- [ ] 7001 真实浏览器核对：配方下拉出现两条新配方，选中后预览显示「不注入」且正文无对应段落，console 无 error。

## 不做项

- 不修改任何既有提示词正文（`CONTEXT.md:7` 用户资产条款），不改既有配方的维度组合。
- 不重写「🌿 中医讲堂精编」「🧠 理论深度研究」为试读版，不新增「原片精读」以外的通用阅读配方。
- 不实现评审 P1-1「截断被当成成功并写缓存」、P2 手改阅读版/历史版本快照/事务收尾，只登记到任务 backlog（见 `backlog.md`）。
- 不做数据库迁移，不改 API 端点形状，不 git push。

## 影响范围

- `backend/services/prompt_builder.py`（none 档、editor 角色、两个输出形态、两条配方、分批声明）
- `backend/services/prompts.py`（`WORD_COUNT_DESCS['none']`）
- `backend/services/ai_processor.py`（分批声明消费、序号风格、容器装配、可选栏目）
- `backend/services/precheck.py`（`none` 放行、auto+none 篇幅判定）
- `backend/tests/test_prompt_builder.py`、`test_precheck.py`、`test_ai_processor.py`、`test_batch_digest.py`
- `docs/prompt-architecture.md`、`CONTEXT.md`
- `.trellis/tasks/12-13-prompt-reading-recipes/`（prd/design/research/backlog）

## 风险与回滚

- 风险等级：M1（跨 3 个后端模块 + 文档，方案清晰、无需切片；无 schema/API 形状变化）。
- 主要风险：分批装配路径影响既有四个分章形态。用显式声明替代模板正则解析，新增回归用例锁「示例标题不参与装配」「可选栏目不误报」。
- 回滚：删除新增 `none` 档、`editor` 角色、两个形态与两条配方，恢复 `_output_whole_titles` 原实现即可；既有配方的维度组合与正文未改，回滚后行为与改动前一致。
- 不做真实模型调用（不消耗用户额度）；真实成稿效果需用户拿代表性视频试跑后判断。
