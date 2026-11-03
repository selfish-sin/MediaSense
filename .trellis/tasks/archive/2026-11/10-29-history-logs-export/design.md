# Design — 历史详情页任务日志 + 历史批量导出升级

## 1. 日志：存储与写入

### 1.1 表

```sql
CREATE TABLE IF NOT EXISTS job_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    run_no INTEGER NOT NULL DEFAULT 1,
    msg TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_job_logs_job ON job_logs(job_id, id);
```

- `created_at` 沿用全库 UTC 口径（`CURRENT_TIMESTAMP`），前端按 `+Z` 解析成本地时间。
- `run_no` 区分重试轮次：`begin_run(job_id)` 在 `process_job` 入口调用，取
  `MAX(run_no)+1`（一次查询/任务），结果缓存在进程内 dict；`append()` 无记录时按 1 兜底。

### 1.2 仓储 `backend/db/job_log_repo.py`

| 函数 | 职责 |
|---|---|
| `begin_run(job_id) -> int` | 新轮次号；顺手 `prune`（覆盖崩溃后未裁剪的旧数据） |
| `append(job_id, msg)` | best-effort 写入：空串跳过、单条截断 2000 字符、异常只 `logger.warning`（每进程最多打 5 条，避免刷屏） |
| `get_logs(job_id, limit, before_id)` | `ORDER BY id DESC LIMIT n` 后翻转；返回 `lines/total/has_more/keep_limit` |
| `prune(job_id, keep=1000)` | 超出上限时删最旧（`DELETE ... id NOT IN (SELECT id ... ORDER BY id DESC LIMIT keep)`） |

上限 `JOB_LOG_KEEP` 由 `config.py` 读取 env `YT_JOB_LOG_KEEP`（默认 1000）。

### 1.3 接入点

- `socket_handlers.emit_log()`：先 `job_log_repo.append(job_id, msg)`，再 `_emit`。**顺序**：先落库再推送——推送失败（客户端全断）不影响留痕。
- `main.process_job()` 入口：`job_log_repo.begin_run(job_id)`。
- `main.process_job()` finally：`job_log_repo.prune(job_id)`（异常/取消路径同样经过）。
- `db/job_repo.delete_job()`：子表清单加 `job_logs`（批量/清空都走这条）。

### 1.4 读接口

`GET /api/jobs/{job_id}/logs?limit=200&before_id=`

```json
{
  "lines": [{"id": 12, "run": 1, "time": "2026-10-29 08:12:33", "msg": "✅ 下载完成 ..."}],
  "total": 42,
  "has_more": false,
  "keep_limit": 1000
}
```

- 任务不存在 → 404；老任务无日志 → 200 + 空数组（前端不渲染空卡）。
- 参数边界：`limit` 1..1000，`before_id` ≥1（否则 422）。

## 2. 导出

### 2.1 命名单点（`services/export_naming.py`，纯函数 + 单测）

- `summary_type_label(key)`：`config.SUMMARY_TYPES[key]['name']`，缺省原样。
- `platform_label(platform)`：`bilibili→B站`、`youtube→YouTube`、`douyin→抖音`，其余原样/本地。
- `job_dir_name(job, index)`：`{index:02d}_{YYYY-MM-DD}_{平台}_{标题≤30}_{类型}`，经 `safe_basename`。
- `archive_name(jobs)`：N=1 → `{标题≤40}_{YYYYMMDD}.zip`；N>1 → `{标题≤40}等{N}篇_{YYYYMMDD}.zip`。
- `single_export_name(job, ext, version)`：`{标题}_{类型}[_vN].{ext}`。
- 沿用 `services/naming.safe_basename / safe_filename`；不新写清洗规则。

### 2.2 批量导出接口

- `POST /api/export/batch/preview`（新增）
  body `{job_ids, contents, format}` → `{job_count, total_bytes, total_size_desc, counts, skipped[], samples[], limit_bytes}`。
- `POST /api/export/batch`（改造，返回 JSON）
  body `{job_ids, contents[], format, confirm_large}`
  → `{download_url, filename, size, included, skipped[], contents}`。
  - 旧行为（仅 `job_ids`）默认 `contents=["result"], format="md"`，但 ZIP 结构改为文件夹形态（这是有意的破坏性调整，前端同批更新，测试同步重写）。
  - 媒体总量 > `BATCH_EXPORT_MEDIA_LIMIT_MB`（默认 2048，env `YT_BATCH_EXPORT_MEDIA_LIMIT_MB`）且 `confirm_large=false` → 413，detail 带实际体积与「缩小范围或确认后重试」。
  - `contents` 白名单：`result/transcript/clean/raw/subtitle/audio/video/meta`；`format` 白名单：`md/docx/pdf/html/txt`；空内容列表 → 400。
  - 全部任务都没有任何可导内容 → 400（文案可行动）。
- `GET /api/export/archive?path=&name=`：只允许 `EXPORT_DIR` 内文件（resolve + `is_relative_to`），`name` 经 `safe_filename`；`FileResponse` 用可读名。
- ZIP 落盘名 `batch_{YYYYmmdd-HHMMSS}_{uuid6}.zip`，由存储清理 TTL 回收。

### 2.3 ZIP 结构

```
{archive}.zip
├── 清单.md
├── 01_2026-10-29_B站_量子力学导论_深度解读/
│   ├── AI总结.md
│   ├── 字幕.srt
│   ├── 转录文本.txt
│   ├── 纯音频.m4a
│   └── 任务信息.md
└── 02_...
```

- 文本类 `ZIP_DEFLATED`；音视频 `ZIP_STORED`（已压缩，省 CPU）。
- `docx/pdf` 经 `md_render` 渲染到 `TemporaryDirectory` 再 `write` 进 ZIP；`md/html/txt` 直接 `writestr`。
- 每个任务实际产出文件清单进入该任务的 `任务信息.md`，同时汇入根 `清单.md` 表格（序号/标题/平台/创建时间/类型/产出/链接；跳过原因单列）。
- `job.files` 路径读取前统一走 `routers.download.resolve_data_file()`（新增公开包装），越界或不存在 → 跳过并记入 `skipped`。

### 2.4 单篇导出

只改文件名：`services/naming` 保持不动，`routers/export._paths()` 改为
`export_naming.single_export_name(job, ext, version)`；磁盘名仍带 `job_id[:8]` 防覆盖。

## 3. 前端

### 3.1 `JobLogPanel.vue`（新组件）

- props：`jobId`、`status`；内部状态 `lines/total/hasMore/loading/expanded/autoScroll`。
- 初次/`jobId` 变化拉 `GET /jobs/{id}/logs?limit=200`；`status` 进入终态时再拉一次。
- socket：`onLog` 只追加 `data.job_id === props.jobId` 且任务未终态的行（时间用 `new Date().toLocaleTimeString()`，与工作台一致）。
- 有日志才渲染卡片；失败/取消默认展开，完成默认收起。
- 交互：加载更早（`before_id` 取当前首行 id）、复制全部（`copyText`）、自动滚动开关。
- 卸载时逐个调用解绑函数（`socketUnsubs`）。

### 3.2 `ResultView`

- 在「AI 调用链」卡之后插入 `<JobLogPanel :job-id="job?.id" :status="job?.status" />`。
- 沿用 `ownJobId` 快照纪律；组件内部只比较自己的 prop，不读全局 `route`。

### 3.3 `BatchExportDialog.vue`（新组件）+ `utils/exportOptions.js`

- props `modelValue`（显隐）、`jobs`（选中行）；`emit update:modelValue`。
- 内容多选 + 结果格式单选；切换内容/格式时防抖调用 `preview`，展示：
  - `已选 N 项 · 预计 X`
  - 各类可用数量与跳过数
  - 前 3 个文件夹名示例（后端返回，避免前后端命名两套）
- 超过 `limit_bytes` → 黄色告警；提交时 `ElMessageBox.confirm` 二次确认并带 `confirm_large=true`。
- 提交成功 → `window.location.href = download_url`；提示 `filename` 与跳过数。
- 纯函数（内容勾选 → 请求体、体积文案、按钮态）放 `utils/exportOptions.js` 并单测。

### 3.4 HistoryView

- 工具栏按钮改为「批量导出（N）」→ 打开弹窗（`exportJobs` = `activeSelection`）。
- 行内「更多」菜单加「导出本篇」→ 同一弹窗，`jobs=[row]`。
- 保留「关键词变更后全选集合失效」守卫。

### 3.5 `utils/api.js`

```js
exportApi.batchPreview(body)   // POST /export/batch/preview
exportApi.batch(body)          // POST /export/batch -> JSON
exportApi.archiveUrl(path, name) // GET /export/archive
jobsApi.logs(jobId, params)    // GET /jobs/{id}/logs
```

## 4. 切片与提交

| 切片 | 内容 | 验证 |
|---|---|---|
| S1 | `job_logs` 表 + 仓储 + `emit_log` 接入 + 删除清理 + `begin_run/prune` | `pytest backend/tests/test_job_logs.py` |
| S2 | `GET /jobs/{id}/logs` + 契约导出 | 同上 + openapi 重导 |
| S3 | `JobLogPanel` + ResultView 接入 + 前端测试 | vitest |
| S4 | 导出命名纯函数 + 单测 | `pytest tests/test_export_naming.py` |
| S5 | preview / batch 改造 / archive 端点 + 重写 `test_export_batch.py` | pytest |
| S6 | `BatchExportDialog` + `utils/exportOptions.js` + HistoryView/api 接入 + 测试 | vitest + build |
| S7 | 真实浏览器验收 + CONTEXT.md 更新 | 人工 |

每个切片独立 commit（COMMIT-DISCIPLINE）。

## 5. 风险

- **日志写放大**：每行一次 SQLite 写（WAL，亚毫秒级）；单任务典型 40–120 行，可接受。上限 + 裁剪兜底。
- **导出耗时**：2000 任务 × PDF 会长时间占用请求；预览阶段显示数量，体积闸只拦媒体；文字类打包仍在请求内完成（与现行为一致）。
- **中文 ZIP 文件名**：`zipfile` 写 UTF-8 flag，Windows 资源管理器正常；老解压工具可能乱码，与现状一致。
- **路径安全**：`files` 路径必须过 `DATA_DIR` 边界；`archive` 端点只读 `EXPORT_DIR`。
- **keep-alive**：结果页缓存实例的日志拉取由 `jobId` prop 驱动，不用全局 route；socket 解绑在卸载时执行。

## 6. 明确不做

- 思维导图批量导出（按需生成、无落库）。
- 平铺 ZIP 结构选项（文件夹结构即目标形态）。
- 单篇「打包下载全部素材」按钮（结果页已有逐个下载，后续需要再加）。
