# 批量提速 + 主页面流式 + 去标签 + 详情页下载素材

> 风险等级：M2（全栈 / 多模块 / 需切片）
> 创建：2026-11-01

## 需求

用户 4 项诉求 + 1 项调查中发现的缺陷：

1. **批量太慢**，要设计并发：
   a. 字幕获取（转录与直接取字幕）并发，且怀疑「字幕接口 Cookie 有问题」；
   b. 模型并发（用户选：**分块并行**——切 2-3 块并行调同一模型后按序合并）；
   c. 其他可优化参数一并考虑。
2. **每个进行中的批量任务，流式输出要显示在主页面**，而不是只有历史详情页能看到成品。
3. **打标签功能已取消**，取消相关打标签行为（用户选：**只删自动行为**，端点与 tags 字段保留）。
4. **历史详情页没有下载素材按钮**，需要能下载字幕/转录/音频等。

## 调查证据（已坐实，非推测）

### 批量慢
- 真实批次 `7e9c5973`（9 个 B站哲学课，严格串行）：前 8 个跑完 **2602s ≈ 43 分钟**。
- 单任务 `3ebc7168`（60 分钟视频，总 362s）拆解：字幕探测 3s / 下载音频 22s / 云端转录 121 片 118s / **AI 总结 ~219s（60%）** / 自动打标签 ~5s。
- `jobs_batch._run_batch_sequential` 严格串行 await → 9 个视频 = 9 倍。
- `ai_process` 分批阈值 80000 字，20k 字转写永不触发分批 → 永远单路串行吐字。
- `correct_transcript` 8000 字/块逐个 await（串行）。

### 字幕 / Cookie
- `nav` 接口实测 `isLogin: true` → **Cookie 是有效的**。
- `x/player/v2`（legacy）+ Cookie 实测 200 且 `ai-zh` 轨**有合法 subtitle_url**。
- `x/player/wbi/v2` + Cookie 实测 **412 request was banned**。
- 匿名 200 但轨列表为空（AI 字幕必须登录）。
- 任务日志 `⚠ 字幕轨 ai-zh 无下载地址，换下一条候选轨` → 转全量转录。根因：`downloader.py:969-972` 在 `subtitle_url` 为空时**一次就放弃，零重试**，而该 URL 是瞬时签发的。
- `bilibili_cookies._parse_sessdata_expiry` 判 `len(parts) == 2`，真实 SESSDATA 是 3 段 → 恒返回 None，过期检测从未生效。
- `_bili_headers` 把 `refresh_token` 当 Cookie 发送。
- `_ensure_buvid` 用随机 UUID 冒充 buvid3/buvid4，不是官方 `x/frontend/finger/spi` 签发。

### 批量流式
- `HomeView.onAiToken` 只认 `job_id === jobStore.currentJobId`，批量子任务不匹配。
- `BatchResultPanel` 只渲染 progress + log（`JobProgressDetail`），无正文区。
- `ResultView` 也订阅 `onAiToken` → 只有点进详情页才看得到流。

### 打标签
- 前端 `api.js` 的 `generateTags`/`updateTags` **零调用方**。
- 后端自动行为 2 处：`main.py:1403`（任务收尾）、`routers/jobs_ai.py:151`（重新总结后）。

### 详情页下载素材
- `HomeResultPanel.vue:379-390` 有「下载素材」dropdown；`ResultView.vue` **完全没有**。
- 后端 `GET /api/download/file?path=&job_id=&label=` 已支持可读文件名，能力现成。

### 追问失败（调查中额外发现）
- `11-01 14:43:16` `[chat] 全部候选失败 ... {'type': 'unprocessable_entity_error', 'message': 'output new_sensitive (1027)', 'http_code': '422'}`。
- 属追问回答生成环节，上游内容安全拒绝；8 个候选全试一遍（对内容安全拒绝基本无效）。
- 用户侧文案把 dict repr 直接拼进去，不可行动。

## 验收标准

- [ ] B站字幕：`subtitle_url` 为空时按退避重试轨列表（有上限），拿到 URL 即用；仍失败才转转录，且日志如实说明「重试 N 次仍无可用地址」
- [ ] Cookie：SESSDATA 过期能正确解析（3 段 + 秒/毫秒兼容）；`refresh_token` 不进 Cookie 头；buvid 优先取官方 finger/spi
- [ ] 批量 URL 并发默认 2（`BATCH_CONCURRENCY` env 可调，设 1 回退旧行为），9 个视频总耗时显著下降（目标 ≥1.7x）
- [ ] AI 总结：转录超阈值时按块并行调用（`AI_BATCH_CONCURRENCY`，默认 2），输出合并顺序与串行一致
- [ ] AI 校正分块并行（同上限），输出顺序不变、stats 计数不变
- [ ] 去掉任务收尾自动打标签与重新总结后重打标签；`/generate-tags`、`PUT /tags` 端点保留可用
- [ ] 工作台批量面板显示**当前子任务的流式正文**（实时追加，子任务切换即切流）
- [ ] 历史详情页新增「下载素材」（结果 md / 字幕 / 转录 / 纯净 / 音频 / 视频），可与首页共用同一份 label 映射
- [ ] 追问 422 内容安全：给出可行动文案（不再拼 dict repr），且不再对同类错误把全部候选试一遍
- [ ] `verify.py all` 全绿；7001 真机走一遍批量 + 详情页下载 + 追问失败场景

## 不做项

- 不做双模型投机（用户已否决）
- 不删 `/generate-tags`、`PUT /tags` 端点，不动 `tags` 列与导出件「标签」行
- 不改提示词正文与拼装段序（用户资产）
- 不改 `MAX_CONCURRENT_JOBS` 默认值（仍 2）

## 影响范围

- `backend/services/downloader.py`（字幕轨重试、412 冷却消费）
- `backend/services/bilibili_cookies.py`（SESSDATA 解析）
- `backend/services/ai_processor.py`（分批并行、移除 generate_tags 调用点相关的收尾逻辑在 main）
- `backend/main.py`（去自动打标签）
- `backend/routers/jobs_ai.py`（去重新总结后打标签）
- `backend/routers/jobs_batch.py`（批量并发）
- `backend/routers/chat.py`（错误分类文案）
- `backend/config.example.py` / `config.py`（新 env）
- `frontend/src/components/BatchResultPanel.vue`（流式区）
- `frontend/src/views/ResultView.vue`（下载素材）
- 可能新增 `frontend/src/utils/jobFiles.js`（label 映射单点）

## 风险与回滚

- 不可逆操作：无（无 schema 变更）
- 风险：批量并发 2 会加大 B站风控压力 → 已有进程级共享冷却窗 + 匿名兜底 + yt-dlp 兜底；env 设 1 即回退
- 风险：AI 分块并行可能触发 provider 限流 → 并发上限可配，失败仍走既有兜底环；单块失败保持 fail-fast 语义
- 回滚：`BATCH_CONCURRENCY=1`、`AI_BATCH_CONCURRENCY=1` 即恢复串行行为
