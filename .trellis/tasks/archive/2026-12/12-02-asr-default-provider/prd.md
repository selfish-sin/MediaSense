# ASR 默认服务商 + 退役阶跃 - PRD

## 需求（用户 2026-12-02 确认的收紧范围）
模型管理页「ASR 模型 → 默认转录引擎」下拉是硬编码的五项（自动免费优先 / 云端免费 / 云端收费 / 本地 FireRedASR / 本地 Whisper），用户新加的 ASR 服务商不会出现在里面，而且不能把某一家直接设为长期默认；工作台每次都要重新选。要让这个管理页下拉动态跟随已配置服务商，并且能选一家作为那唯一的默认。

同时把阶跃星辰两家 ASR（`stepfun` / `stepfun3`）从 provider 表里删掉：服务器重启后不再出现、不再被补齐。

## 具体例子
在管理页「默认转录引擎」选「云知声-asr（cloud::uasr）」→ 保存 → 之后新任务的工作台转录引擎默认就是 `cloud::uasr`。选「自动（免费优先）」则恢复按可用性自动选。

## 验收标准
- [ ] 管理页下拉动态列出所有「已启用 + 端点/密钥齐全」的云端 provider（`mimo` / `uasr` / `xingchen` / `groq` 等），显示当前生效者；停用/未配置的不列。
- [ ] `POST /api/asr/settings` 接受 `default_engine: "cloud::uasr"` / `"cloud_free::groq"`；provider 必须存在、槽位匹配、已启用、端点与密钥齐全，否则 400 且零字段写入。
- [ ] `GET /api/asr/status` 与 `/api/asr/overview` 的 `settings.default_engine` 原样回显复合值；`recommended_engine` 在该 provider 可用时返回复合值，不可用时只降不升（付费→免费→本地，免费→本地），绝不静默换成同槽位的另一家。
- [ ] 「自动（免费优先）」保持原语义并在页面写清：免费云端可用则用它，否则本地 Whisper，绝不自动付费。
- [ ] `stepfun` / `stepfun3` 移出 `BUILTIN_PROVIDERS`、加入 `RETIRED_PROVIDERS`，`init_db()` 启动时清行；管理页快捷模板与下拉不再列出它们；后端请求姿势代码与测试保留（自建 provider 仍可复用）。
- [ ] 旧值（空串、四种基础引擎）行为逐字节不变；不新增表/列。
- [ ] 定向 pytest 全绿，frontend lint/build 通过，7001 真实页面核对动态下拉与保存（环境可用时）。

## 不做项
- 不改 `_FALLBACK_CHAINS` 回退链与 `sort_order` 槽位首选语义。
- 删掉的阶跃只清 ASR provider 行；不删 LLM 模型、不动用户密钥文件。
- 不改 LLM 模型页的「默认模型 / 兜底环」。
- 不做额外抽象层、组件拆分或 E2E 套件（个人自用项目）。

## 影响范围
`backend/db/asr_repo.py`、`backend/routers/asr_admin.py`、`backend/routers/asr.py`、`backend/models/schemas.py`、`backend/tests/test_asr_management.py`、`frontend/src/components/models/AsrCloudPanel.vue`、`backend/static/`（构建产物）、`CONTEXT.md`、`.trellis/spec/backend/transcription-chain.md`。

## 风险与回滚
- 风险等级：M1（跨模块但方案清晰；不改表结构）。
- 不可逆操作：阶跃两行 ASR provider 会在下次服务启动时删除（用户明确要求）。
- 回滚方式：管理页清除默认引擎设置；若要恢复阶跃，重新添加 provider 即可。代码 `git revert` 对应提交。
