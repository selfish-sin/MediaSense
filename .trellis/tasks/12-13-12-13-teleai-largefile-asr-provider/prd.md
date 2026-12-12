# 天翼星辰 largeFileTrans 异步 ASR provider - PRD

## Goal
把天翼星辰 MaaS 的「音频文件转写（算法 2202034）」接入为云端 ASR provider，
供用户在模型管理页显式选用。该接口只收公网 HTTP `file_link`，异步返回 `requestId` + `resultUrl`，拉模式轮询取 `result.sentences[]`。

## Requirements / 依据（2026-12-13 真实探活，Key 未落盘）
- 提交 `POST https://api-maas.teleai.com.cn/aipaas/voice/v1/tts/largeFileTrans`：
  `{"req_id","file_link","enable_callback":true,"return_mode":1}` → `code:"10000"`，
  返回 `requestId`（= 传入 req_id）+ `resultUrl`（`https://openapi.teleagi.cn/aipaas/lm/v1/asyncResult/query`），**无 `task_id`**。
- 轮询 `GET resultUrl?requestId=<id>`：**只需 `Authorization: Bearer <key>`**；带 `X-APP-ID` 反遭 401。
  成功体 `{"code":10000,"status":10000,"result":{"sentences":[{"texts":...}]}}`。
- 文档未给上传接口 → 本地音频须先置于公网可访问目录（本机 http.server + cloudflared 隧道，用户自管）。

## Acceptance Criteria
- [ ] 新增 `teleai_async` 请求姿势：提交 →（用响应里的 `resultUrl`）轮询 → 拼 `sentences[].texts`。
- [ ] `cfg.extra_json` 提供 `file_link_base`（公网基址）+ `serve_dir`（本地被托管目录）；本地音频复制为 UUID 文件名到 `serve_dir`，轮询结束（含异常）删除副本。
- [ ] 生成字段 `req_id/file_link/enable_callback/return_mode` 永远覆盖 `extra_json` 里的同名字段；非法 JSON 在任何网络请求前抛可行动 `CloudASRConfigError`。
- [ ] 结果解析与限流（`rate_limit_qps=5` 由管理页填）复用现有管线；`VALID_APIS` 接受该姿势；管理页预设一键填入端点/说明。
- [ ] 不触网单测覆盖：三步链路、`resultUrl` 动态取值、结果拼接、字段覆盖、非法/缺参报错、副本清理；真实 Key 只由用户填管理页。
- [ ] `verify.py all` 相关门通过；前端 build 通过。

## Notes / 不做项
- 不写死 Key / 不把 Key 放进 config.py、文档或提交（project 红线）。
- 不内置上传/隧道逻辑（cloudflared 非代码依赖；托管由用户自行配置）。
- 不改 `asr_providers` 表结构（复用 `extra_json`），不自动播种该 provider（走管理页新建）。
- 不改字幕优先/回退链/分段/总结任何环节。
- 风险：M1（跨模块、方案清晰、无切片编排）。回滚：逐单元 revert；provider 行可停用/删除，无表迁移。
