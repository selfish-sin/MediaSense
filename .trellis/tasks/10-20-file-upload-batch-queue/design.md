# 设计：文件上传多选批量 + 队列（M1）

> 2026-10-20 | 依据：`prd.md`（需求/验收/非目标/风险）

## 1. 现状与复用边界

后端已具备、本任务**只做复用不重造**的能力：

| 能力 | 位置 | 本任务怎么用 |
|---|---|---|
| 全局处理槽位（并发 2） | `backend/config.py:78` + `main.get_job_semaphore` | 文件批量子任务直接走它：2 个在跑，其余 pending 排队 |
| 队列快照 | `GET /api/jobs/queue`（`routers/jobs.py:343`） | 既有 `JobQueueList` 继续显示 running/pending，文件批量不新增队列 UI |
| 批次聚合 | `create_job(batch_id=...)` + `get_batch_summary` | 文件批量复用同一套，批量面板零改动 |
| 暂存上传 | `POST /api/jobs/upload` → `data/downloads/uploads/<8hex>_原名` | 前端多选后逐个调用，拿到 `file_path` |
| 暂存文件归属 | `routers/jobs.py` 的 `_resolve_staged_upload` + move/claim | 抽出公共函数，单任务与批量共用一份实现 |

**要新写的只有**：一个后端端点、一个前端上传队列、文件列表 UI。

## 2. 后端

### 2.1 `services/naming.py` 新增 `staged_original_name(name)`

暂存名是 `<8位hex>_原名.ext`（`jobs.py:211`）。新增唯一实现剥掉前缀：

```
staged_original_name('a1b2c3d4_第01讲.mp4') -> '第01讲.mp4'
```

### 2.2 `routers/jobs.py`：抽出 `attach_staged_upload(job_id, staged) -> Path`

把 `submit_job` 里「把暂存文件 move 进任务目录 + 改写 job.input_file」这段（`jobs.py:299-314`）抽成模块级公共函数，**单任务提交与批量提交共用一份**，避免出现第二份实现：

```
def attach_staged_upload(job_id: str, staged: Path) -> Path:
    job_dir = DOWNLOAD_DIR / job_id
    canonical = job_dir / safe_basename(staged_original_name(staged.name))
    job_dir.mkdir(parents=True, exist_ok=False)
    staged.rename(canonical)
    if not claim_staged_upload(job_id, str(staged), str(canonical.resolve())):
        raise RuntimeError('job no longer owns the staged upload')
    return canonical
```

**顺带修掉标题带随机前缀的缺陷**：任务目录里用**原名**（不再是 `a1b2c3d4_原名`），
`handle_file_upload` / `_handle_text_input` / `_handle_subtitle_file` 取的 `stem` 自然就是干净原名，
历史页与批量面板都能认出文件。命名清洗统一走 `naming.safe_basename`（既有唯一实现）。

回滚语义不变：失败时把 canonical 搬回暂存位置并删掉 job。

### 2.3 `routers/jobs_batch.py` 新增 `POST /api/jobs/batch-files`

请求（与 `/api/jobs/batch` 同构，字段换 `file_paths`）：

```json
{ "file_paths": ["<暂存绝对路径>", ...],
  "options": {...}, "model": "...", "summary_type": "summary",
  "dimensions": {...}, "do_summary": true }
```

处理顺序（**先全量校验、再全量建任务**，避免建一半失败留下野任务）：

1. `file_paths` 必须是非空数组，长度 ≤ `MAX_BATCH_FILES = 30`；
2. 路径去重（同一暂存文件不能被两个任务认领）→ 重复直接 400；
3. 逐个过 `_resolve_staged_upload`（必须是服务端创建的暂存文件、扩展名在白名单内、位于 `uploads/` 直属）；
4. 模型校验（无模型 → `NO_MODEL_HINT`）；
5. 生成 `batch_id`，逐个 `create_job(input_type='file', batch_id=..., preview_before_summary=False)`；
6. 逐个 `attach_staged_upload`；任一失败 → 回滚：已建 job 全删（带文件）、暂存文件搬回 → 409；
7. 全部 `start_job()`（各自抢全局槽位）；
8. 返回 `{batch_id, job_ids, count, message}`。

**为什么不做严格串行**：URL 批量的串行是 2026-09-08 为躲 B 站风控定的（`jobs_batch.py:18-22`），
本地文件不碰平台；本任务用「全局槽位 + 排队」语义，正是需求里的"排一个队列"。

### 2.4 `BatchResultPanel`：并行时不抢切

面板按"批量严格串行"设计，跟踪单个子任务（`shouldTrack` 收到谁的事件就切到谁）。
并行 2 时两个子任务的事件交错 → 详情块在两者间来回跳。收窄为
**"当前跟踪的任务未终态时不抢切"**（串行场景行为不变：只有一个未终态任务）。

## 3. 前端

### 3.1 `composables/useFileUploadQueue.js`（新增，附单测）

状态机：`queued → uploading → done | error`。

- `addFiles(fileList)`：逐个过 `uploadRejectReason`（超 8GB / 类型）→ 拒绝的弹明确原因并跳过；
  其余入队为 `queued`；
- **上传并发固定 2**（自实现简单池，不引依赖）：任一文件结束即补下一个；
- 每文件独立 `onUploadProgress` → 百分比；
- `retry(uid)` / `remove(uid)` / `clear()`；
- `getReadyFiles()` → `status === 'done'` 的 `{name, filePath}` 列表（供提交）。

**上传超时放开**：原代码写死 `timeout: 120000`，而单文件允许 8GB（8GB/120s 需 68MB/s 持续带宽，
实测 1GB 以上基本必超时）。改为 `timeout: 0`（不设客户端超时），上限由后端 `MAX_UPLOAD_SIZE` 兜底。

### 3.2 `components/HomeFileUploadList.vue`（新增，纯展示）

紧凑行：文件名 / 大小 / 状态 / 进度条 / 移除（失败行另有重试）。
样式只用既有 token（`--app-border`、`--app-text-secondary`、`--app-progress-meter-bg`、`--app-hover-bg`），
字号 12–13px，与上传区提示行同一层级。**不引入新色系、不新增卡片、不动全局主题变量。**

### 3.3 `components/HomeInputPanel.vue`

- `el-upload` 加 `multiple`；`show-file-list` 仍为 false（自绘列表）；
- `on-change` 改为把文件交给队列（不再自己发请求、不再只留最后一个路径）；
- 上传区下方渲染 `HomeFileUploadList`；
- `defineExpose({ getReadyFiles, removeSubmitted })` 供父组件提交时取用。

### 3.4 `views/HomeView.vue`

文件分支：

- 0 个就绪 → 提示「请先上传文件」；
- 1 个 → **走既有单任务路径**（`jobData.input_file_path`，行为与今天完全一致）；
- ≥2 个 → `jobsApi.batchFiles(...)` → 写入 `batchResult` → 复用既有 `BatchResultPanel` 显示整批进度；
  提交成功的文件从队列移除（失败的保留可重试）。

`showSingleProgress`：文件批次进行中时同样隐藏单任务进度卡（与 URL 批量一致，避免两处进度互相干扰）。

### 3.5 `utils/api.js` / `utils/uploadRules.js`

- `jobsApi.batchFiles(payload)`；
- `MAX_BATCH_FILES = 30`（与后端一致）、`formatSize()`（MB/GB 人类可读）。

## 4. 数据流

```
多选文件
  → useFileUploadQueue（并发 2，逐个 POST /api/jobs/upload）
  → 每文件拿到暂存 file_path
  → 提交：N ≥ 2 → POST /api/jobs/batch-files
            N = 1 → POST /api/jobs（既有单任务路径）
  → 后端建 N 个 job（共享 batch_id）→ move 暂存文件进各自任务目录 → start_job
  → 全局槽位（并发 2）→ 2 个在跑，其余 pending
  → 前端：BatchResultPanel（整批） + JobQueueList（running/pending）
```

## 5. 回滚

本任务无 schema 变更、无迁移。回滚 = revert 提交；已建的 job 与文件按既有删除流程处理。
新增端点 `/api/jobs/batch-files` 可独立下线（前端不调即失效）。
