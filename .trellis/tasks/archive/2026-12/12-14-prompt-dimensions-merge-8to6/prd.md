# PRD：提示词维度 8→6 合并

## Goal
用户 2026-12-14 要求：8→6 维，role+mode 合并为「角色与认知」、depth+word_count 合并为「深度与篇幅」，内容也合并、去掉不必要项，历史键静默兼容。属于**轻微合并**，不是重写提示词体系。

## Requirements
1. 维度数 8→6，前端选择器与后端定义一一对应（6 键）。
2. 内容真合并：合并后的单个模块一次注入原两段正文（不是 UI 分组）；删去空模板（mode=general）与冗余档位（word_count=auto/unlimited）。
3. 历史兼容：历史任务／旧配方仍带 `mode`/`word_count` 键，须静默归一（不报错、不告警、不改变本来的拼装结果）。
4. 同步：后端定义/拼装/预检/分批、11 个配方、前端键集与 store、测试、文档。

## Acceptance Criteria
- [ ] `PROMPT_DIMENSIONS` 与前端 `DIMENSION_KEYS` 均为 6 键且一一对应。
- [ ] 11 个配方各写全 6 键；等价选择的拼装正文保留原有纪律段落（逐组合比对）。
- [ ] 历史 dimensions（含 mode/word_count/tone/language）构建不报错、不产生 unknown_dimension 告警。
- [ ] `verify.py backend` 全绿；前端 build 通过；7001 真实浏览器核对选择器 6 维、预览正常。
- [ ] `docs/prompt-architecture.md` 与 `CONTEXT.md` 索引同步。

## Non-goals
- 不改 rules/content_type/output/speech_fix 的档位与正文。
- 不保留 role 与 mode 的手工交叉组合（用户已认可此代价）。
- 不改余下各段的相对拼装顺序。
