# ASR 默认服务商 + 退役阶跃 - Design

## 数据流（不改的保持不变）
工作台转录引擎下拉 `HomeAdvancedOptions.vue` 已从 `/api/asr/status` 的 `providers` 动态列出 `cloud::key` / `cloud_free::key`，本次不动。问题只在管理页 `AsrCloudPanel.vue` 的 `ENGINE_OPTIONS` 是常量。

新增链路：
管理页下拉选定 `engine::provider` → `POST /api/asr/settings default_engine` → `asr_repo.default_engine_error()` 单点校验 → `app_settings.asr_default_engine` → `recommended_engine()` 判断该 provider 仍可用 → 工作台 `advancedOptions.transcribe_engine` 缺省值 → `main.resolve_asr_provider()` → `provider_for_engine()`。

## 后端
1. `asr_repo.py`
   - 新增 `DEFAULT_ENGINE_SEP = '::'`、`split_default_engine(value)`。
   - 新增 `default_engine_error(value) -> str`：空串与四种基础引擎合法；复合值只允许 `cloud` / `cloud_free`，provider 必须存在、槽位一致、`enabled=1`、端点与密钥齐全（含 `****` 视为污染，拒绝）。返回空串表示合法，否则返回可读原因。
   - `get_default_engine()` 改用同一校验函数判定旧值/复合值；`set_default_engine()` 复用，非法返回 False。
   - `BUILTIN_PROVIDERS` 移除 `stepfun` / `stepfun3`；`RETIRED_PROVIDERS` 增加这两项。`init_db()` 已有 `seed → ensure → purge` 顺序，重启后自动清行且不会复活。
2. `asr_admin.py`：`update_settings_api` 用 `default_engine_error()` 预校验，错误文案保留「默认引擎非法：」前缀（既有测试依赖）。
3. `routers/asr.py`：`recommended_engine()` 识别复合值：用 `resolve_provider_override()` 校验，通过则回复合值；不通过按该槽位降级（cloud → free → local；cloud_free → local），不换同槽位别家。`_settings()` 原样回显。
4. `models/schemas.py`：更新 `AsrSettingsUpdate.default_engine` 描述。
5. `services/cloud_asr.py`：保留 stepfun 的请求姿势与兜底 spec（自建 provider 仍可复用），只删日志标签里的两项（不影响功能）。

## 前端
`AsrCloudPanel.vue`：
- `ENGINE_OPTIONS` 改为 computed 分组：`自动（免费优先）` + 免费槽位具体 provider + 收费槽位具体 provider + 本地引擎（`local.engines` 注册表驱动）。
- 只列 `asrStore.providers` 中 `configured=true` 的项；未配置/停用的不列。
- `engineStatusText` 对复合值显示具体 provider 名称；若 `settings.default_engine` 与 `recommendedEngine` 不一致，显示「已降级」提示。
- 删除两条 StepAudio 快捷模板；顶部提示改为「自动=免费云端优先，否则本地 Whisper，绝不自动付费」。
- 保存失败仍回滚 `engineChoice`。

## 验证
- `pytest backend/tests/test_asr_management.py`：原有 Settings/Atomicity 用例 + 新增复合默认 4 例 + 退役 1 例。
- `npm run lint && npm run build`（产物输出到 `backend/static/`）。
- 7001 真实页面：动态下拉含 `uasr`，选它保存后 `default_engine` 回显 `cloud::uasr`，工作台默认同步；阶跃两项不再出现（需重启服务生效）。

## 契约变更
`POST /api/asr/settings` 的 `default_engine` 从四种基础值扩展为可接受 `engine::provider`；`GET /api/asr/status` 的 `recommended_engine` / `default_engine` 可为复合值。无新增表/列。

## 回滚
`git revert` 两个逻辑提交；管理页把默认引擎切回「自动（免费优先）」；需要阶跃时按原端点/模型/密钥重新添加 provider。
