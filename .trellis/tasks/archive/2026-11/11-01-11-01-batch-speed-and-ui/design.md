# Design — 批量提速 + 主页面流式 + 去标签 + 详情页下载素材

## 架构与切片

核心价值 = 数据流/编排速度 → **后端先行**，前端切片随后。

| 切片 | 范围 | 依赖 | 可独立验证 |
|---|---|---|---|
| S1 | 字幕链：空 URL 重试 + cookie 三修 | 无 | 真网单 BV 探测 |
| S2 | 批量 URL 并发 | S1（先降风控压力再并发） | 提交 N 条看队列/耗时 |
| S3 | AI 分块并行（总结 + 校正） | 无 | 单测 + 真实任务耗时对比 |
| S4 | 移除自动打标签 | 无 | 单测 |
| S5 | 追问 422 内容安全文案与短路 | 无 | 单测 |
| S6 | 前端：批量面板流式 + 详情页下载素材 | 无 | 7001 真机 |

## S1 字幕链

### 1.1 空 subtitle_url 重试（`downloader._acquire_bilibili_subtitle`）

现状：`if not urls: continue`（零重试）。B站 AI 字幕 URL 瞬时签发，重发一次即可拿到。

改法：空 URL 不立刻跳过，改为**重新请求轨列表最多 N 次**（N = `BILI_SUBTITLE_URL_RETRY`，默认 2），
每次经 `_throttle_bili_api`（含 412 冷却）；用 `_refresh_subtitle_urls(aid, cid, bvid, lan)` 复用既有单点。
N 次仍空 → 记可行动日志（点名「重试 N 次仍无下载地址」）再换下一条候选轨。

### 1.2 SESSDATA 过期解析（`bilibili_cookies._parse_sessdata_expiry`）

现状：`len(parts) == 2` 才解析，真实 SESSDATA 是 3 段 → 恒 None。

改法：按**段数不敏感**取最后一个纯数字段；秒/毫秒自动判别（值 > 1e11 视作毫秒）。
失败仍返回 None（视为未过期）。

### 1.3 Cookie 头与指纹（`downloader._bili_headers` / `_ensure_buvid`）

- `_bili_headers`：Cookie 头剔除非 cookie 键（至少 `refresh_token`），白名单外的一律不发。
- `_ensure_buvid`：先请求 `https://api.bilibili.com/x/frontend/finger/spi` 取官方 `b_3`/`b_4`，
  成功则用之（缓存），失败回退随机 UUID（保持可用性，不硬失败）。

## S2 批量并发（`routers/jobs_batch._run_batch_sequential`）

改成**有界并发** worker 池：

```
sem = asyncio.Semaphore(BATCH_CONCURRENCY)   # 默认 2，env BATCH_CONCURRENCY，钳制 1..4
async def _worker(job_id): async with sem: await start_job(job_id)
await asyncio.gather(*[_worker(j) for j in job_ids])
```

- 语义不变：仍是「建好全部子任务再统一编排」，只是不再一个接一个等。
- 全局 `MAX_CONCURRENT_JOBS`（2）仍是最终上限，跨批量/单任务共享。
- `BATCH_CONCURRENCY=1` 逐字节恢复旧行为（严格串行），用于回滚。
- 失败隔离：单个 job 异常 continue，不影响其余（保留既有 `except` 语义）。
- 取消：`CancelledError` 上抛（保留）。

## S3 AI 分块并行（`services/ai_processor.py`）

### 3.1 总结分批

现状：`for i, chunk in enumerate(chunks): await _call_ai_with_fallback(...)` 串行。

改法：
- 新增 `AI_BATCH_CONCURRENCY`（默认 2，钳制 1..4）。`=1` 时走原串行路径（逐字节等价）。
- 并行时每块并发调用，结果写入 `results[i]`（**保序**），token 累加用锁或汇总后相加。
- `preferred_model` 跨批次记忆语义降级：并行下无法「前一批成功后后续从它起步」——
  改为**每批独立从候选环头开始**，并记录首块成功模型；
  为此在并行分支里显式注释（串行分支保持原记忆行为）。
- fail-fast 语义保留：任一块哨兵失败即整份失败；并行下用 `asyncio.gather(return_exceptions=False)`
  前先让 worker 抛异常 → gather 第一个异常上抛，其余通过 `cancel` 收尾。
- `call_chain` 合并：并行时多个块各自产生链，取**首个失败链 + 成功模型去重**，仍落库。
- 分章合批（`batch_whole`）逻辑不变（合并阶段本来就串行）。

### 3.2 校正分块

现状：`correct_transcript` 逐块 await。

改法：同样用 `AI_BATCH_CONCURRENCY` 有界并发，`corrected_parts[i]` 保序；
`stats` 计数在校验后串行累加（把「调用」并行、「校验+统计」按块顺序串行做，避免统计错乱）。
进度推送按完成块数递增。

## S4 移除自动打标签

- `main.py`：删掉收尾 `generate_tags` 调用块（含 tags 写入与日志）；`update_job(..., tags=[])` 一并去掉。
- `routers/jobs_ai.py`：删掉重新总结后的 `generate_tags` 调用；保留端点 `POST /generate-tags`、`PUT /tags`。
- 保留 `services.ai_processor.generate_tags` 实现（端点仍可用）与其单测。
- `tags` 列、`JobResponse.tags`、导出件「标签」行全部不动（历史数据兼容）。

## S5 追问 422 内容安全

- 新增 `_moderation_message(reason)`：识别 `new_sensitive` / `sensitive` / `content_filter` /
  「内容安全」等关键词 → 返回「该回答被模型侧内容安全策略拒绝（不是网络或密钥问题）。
  可换一个模型重试，或调整提问措辞/关闭「思考」后重试」。
- `describe_http_response` 返回结构化 dict 时，取 `message` 而非 repr（对齐 `routers/models._classify_failure` 口径）。
- 短路：命中内容安全类错误时**不再继续试全部候选**（同一内容多家都会拒，白烧 token 与时间），
  直接以可行动文案 `error` 收尾。

## S6 前端

### 6.1 批量面板流式正文（`BatchResultPanel.vue`）

- 订阅 `onAiToken` / `onAiThinking`，`shouldTrack(job_id)` 通过的才写入 `activeStreamText`。
- `switchTo()` 时清空（与 activeLogs 同规则）。
- 模板：`JobProgressDetail` 下方新增「当前产出」块（`pre` + 最大高度 + 自动滚动到底），
  仅在有内容时渲染；终态后保留最后一屏（子任务点开详情仍可看完整成品）。
- 样式只用既有 `--app-*` token。

### 6.2 详情页下载素材（`ResultView.vue`）

- 抽 `frontend/src/utils/jobFiles.js`：
  `FILE_LABELS`、`buildJobFiles(files)`（path→{key,path,label,ext}）、`FILE_GROUP_KEYS`、
  `filterJobFiles(list, outputOptions)`。
- `HomeResultPanel.vue` 改为消费该工具（删掉内联 labelMap，避免两份）。
- `ResultView.vue` 工具栏加「下载素材」`el-dropdown`，数据源 `job.files`，
  下载走既有 `/api/download/file?path=&job_id=&label=`（`window.open`，与首页一致）。
- 详情页**不过滤 outputOptions**：历史任务要能看到当时真实产出的全部素材（用户诉求就是「下载等等内容」）。

## 契约

无新增/删除 HTTP 端点，无 schema 变更。OpenAPI 无需重导（若 `describe_http_response` 输出变化不影响 schema）。

## 新增环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `BATCH_CONCURRENCY` | 2 | 批量 URL 并发；1 = 旧串行行为 |
| `AI_BATCH_CONCURRENCY` | 2 | AI 总结/校正分块并发；1 = 旧串行行为 |
| `BILI_SUBTITLE_URL_RETRY` | 2 | 字幕轨无 URL 时重取次数 |

## 回滚形态

全部三个开关置 1 / 0 即恢复旧行为，无需回退代码。

## 协作模式

垂直切片，后端先行（S1-S5），前端随后（S6）。
