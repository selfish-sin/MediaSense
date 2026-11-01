"""
YouTube Tool V2 - 任务批量域路由（批量提交 / 批量状态 / 转录全文搜索）

从 routers/jobs.py 按域拆出，全部挂 /api/jobs 前缀，对外路径零变化。
"""
import asyncio
import logging
import os
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Query

from db.job_repo import create_job, get_batch_summary, delete_job, get_job, update_job
from db.model_repo import get_default_model_key, NO_MODEL_HINT
from services.downloader import sanitize_input_url
from services.naming import staged_original_name
from routers.jobs import _resolve_staged_upload, attach_staged_upload

logger = logging.getLogger(__name__)
router = APIRouter()

# ★ 批量任务编排：一次只 spawn 一个编排任务，内部**有界并发**跑子任务。
#   历史：2026-09-08 为躲 B站风控改成严格串行（并发 2 时 player/v2 偶发降级），
#   代价是 9 个 60 分钟视频要跑 43 分钟（实测批次 7e9c5973）。2026-11-01 改为
#   「默认并发 2 + 保留串行开关」：风控压力由 downloader 的进程级共享冷却窗
#   （412 后整体减速）与匿名/yt-dlp 兜底吸收，而不是靠整批排队来吸收。
#   BATCH_CONCURRENCY=1 即逐字节恢复旧行为（严格串行），用于回滚。
_batch_seq_tasks: set = set()


def _batch_concurrency() -> int:
    """批量 URL 并发数（env BATCH_CONCURRENCY，默认 2，钳制 1~4）。

    上限 4：再高就是 B站风控的净伤害（冷却窗会把整批拖慢，且惩罚递增）。
    ★ 函数内读取而非模块常量：测试与本进程改 env 后立刻生效，不需要重载模块。
    """
    try:
        raw = int(os.environ.get('BATCH_CONCURRENCY', '2'))
    except (TypeError, ValueError):
        raw = 2
    return max(1, min(4, raw))


# ★ 批量文件一次最多提交多少个（2026-10-20）。比批量 URL（200）保守：
#   文件批量每个都要占一个处理槽位跑完整条链（转录+总结），且上传体积不受控。
MAX_BATCH_FILES = 30


async def _run_batch(job_ids):
    """有界并发执行批量子任务；`BATCH_CONCURRENCY=1` 时退化为严格串行。

    - 并发由局部信号量限制（全局 `MAX_CONCURRENT_JOBS` 仍是最终上限）；
    - 单个子任务异常不拖垮整批（保留既有「继续下一个」语义）；
    - `CancelledError` 一律上抛，交给 asyncio 取消编排本身。
    """
    from main import start_job

    limit = _batch_concurrency()
    if limit <= 1:
        # 旧路径逐字节保留：便于回滚与对照排查
        for job_id in job_ids:
            try:
                task = start_job(job_id)
                if task is not None:
                    await task
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.warning(f'批量任务 {job_id} 执行异常，继续下一个: {e}')
        return

    sem = asyncio.Semaphore(limit)

    async def _worker(job_id: str):
        async with sem:
            try:
                task = start_job(job_id)
                if task is not None:
                    await task
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.warning(f'批量任务 {job_id} 执行异常，继续下一个: {e}')

    logger.info(f'批量编排启动：{len(job_ids)} 个任务，并发 {limit}')
    await asyncio.gather(*(_worker(j) for j in job_ids))


@router.post("/batch")
async def batch_submit(request: Request):
    """批量提交URL
    body: {"urls": ["url1","url2",...], "options": {...}}  或直接 ["url1","url2",...]（兼容旧前端缓存）

    批量任务有界并发：创建全部子任务后只启动一个编排任务（_run_batch），
    默认并发 2（`BATCH_CONCURRENCY` 可调，设 1 回退严格串行）；全局信号量
    （MAX_CONCURRENT_JOBS）仍是跨批量/单个任务的最终上限。

    ★ 提交即全跑（2026-09-13 用户定稿）：批量=排队，提交几行就跑几个，不做任何
    URL 去重跳过（此前按 BV 号规范化去重，B站分P/合集多行链接被误判同一条静默
    跳过，用户明确反对）。只清洗 URL；非 URL 行不建任务，行号随响应返回由前端告警。
    """
    import uuid
    from typing import List

    # ★ 兼容两种 body 格式：旧前端传 list，新前端传 dict
    #   用 Request 直接拿原始 JSON，避免 FastAPI dict 类型校验拒绝 list
    body = await request.json()

    if not isinstance(body, (list, dict)):
        raise HTTPException(status_code=400, detail='批量请求必须是 URL 数组或对象')

    # 兼容两种格式
    if isinstance(body, list):
        urls: List[str] = body
        opts = {}
        model = get_default_model_key()
        summary_type = "summary"
        do_summary = True
        # ★ 批量固定不做转录预览确认：每任务直通总结，流程统一（用户要求批量不用确认）
        preview_before_summary = False
        dimensions = None
    else:
        urls = body.get("urls", [])
        opts = body.get("options", {}) or {}
        model = body.get("model") or get_default_model_key()
        summary_type = body.get("summary_type", "summary")
        do_summary = body.get("do_summary", True)
        # ★ 批量固定不做转录预览确认：即使前端传了 preview_before_summary 也忽略，
        #   批量串行与「等待人工确认」天然冲突，会卡住后续任务
        preview_before_summary = False
        # 旧客户端的 force_new 键已废弃（2026-09-13 起批量永不跳过），直接忽略

    if not isinstance(urls, list):
        raise HTTPException(status_code=400, detail='urls 必须是数组')
    if not isinstance(opts, dict):
        raise HTTPException(status_code=400, detail='options 必须是对象')
    if len(urls) > 200:
        raise HTTPException(status_code=413, detail='单次最多提交 200 个 URL')

    if not model:
        # 与单条提交同口径：没有可用模型就别建任务，免得每条都跑到 AI 步骤才失败
        raise HTTPException(status_code=400, detail=NO_MODEL_HINT)

    if isinstance(body, dict):
        # 模块化提示词：从顶层或 options.dimensions 提取
        dimensions = body.get("dimensions") or opts.get("dimensions")

    # ★ 只清洗不跳过（2026-09-13 用户定稿）：批量=排队，提交几行跑几行。
    #   sanitize_input_url 负责裸BV/短链/包裹符号/编号前缀等清洗，与单 URL 路径同源；
    #   注意它对纯文字行会原样返回（单任务路径让下游报错），批量这里以是否得到
    #   http(s) 链接判定有效性——非 URL 行不建任务，记行号返回前端告警（不静默吞）。
    clean_urls: List[str] = []
    invalid_lines: List[dict] = []  # 非有效 URL 的行（1-based 行号 + 原文）
    for idx, url in enumerate(urls, start=1):
        u = sanitize_input_url(url) if isinstance(url, str) else ''
        if u and u.startswith(('http://', 'https://')):
            clean_urls.append(u)
        else:
            invalid_lines.append({'line': idx, 'text': url if isinstance(url, str) else str(url)})

    if not clean_urls:
        raise HTTPException(status_code=400, detail="没有有效的URL（所有行都不是有效链接）")

    # 生成 batch_id 聚合所有子任务
    batch_id = str(uuid.uuid4())[:8]

    job_ids = []
    for url in clean_urls:
        job_id = create_job(
            input_type="url",
            input_url=url,
            model=model,
            summary_type=summary_type,
            options=opts,
            do_summary=do_summary,
            preview_before_summary=preview_before_summary,
            dimensions=dimensions,
            batch_id=batch_id,
        )
        job_ids.append(job_id)

    # ★ 批量有界并发：只启动一个编排任务，内部按 `BATCH_CONCURRENCY` 并发跑子任务。
    #   不把全部子任务一次性丢进全局队列（那会绕过批量自己的风控节流），也不退化成
    #   严格串行（9 个 60 分钟视频要 43 分钟，实测批次 7e9c5973）。
    _orchestrator = asyncio.create_task(_run_batch(job_ids))
    _batch_seq_tasks.add(_orchestrator)
    _orchestrator.add_done_callback(_batch_seq_tasks.discard)

    return {
        "batch_id": batch_id,
        "job_ids": job_ids,
        "count": len(job_ids),
        "skipped": len(invalid_lines),
        "invalid_lines": invalid_lines,
        "message": f"已提交 {len(job_ids)} 个批量任务，按顺序逐个执行"
                   + (f"（第 {', '.join(str(i['line']) for i in invalid_lines)} 行不是有效链接，未提交）" if invalid_lines else ""),
    }


@router.get("/batch/{batch_id}")
async def get_batch_status(batch_id: str):
    """查询批量任务整体进度"""
    summary = get_batch_summary(batch_id)
    if not summary:
        raise HTTPException(status_code=404, detail=f"批量任务 {batch_id} 不存在")
    return summary


def _rollback_batch_files(created_pairs):
    """回滚批量建任务：文件搬回暂存目录，再删 job 行。

    ★ 顺序很关键：先把已搬进任务目录的**文件搬回暂存目录**再删 job。
      直接 ``delete_job(delete_files=True)`` 会把用户的文件一起删掉——
      上传一个大文件却因为另一个文件出错而白传，用户还得重传。

    ★ 文件没搬回去时**不删任务目录**（删了就是删用户文件）；残留目录由
      存储清理的孤儿目录回收兜底（``orphan_ttl_days``）。
    """
    for job_id, staged in created_pairs:
        moved_back = False
        try:
            job = get_job(job_id)
            current = Path(job['input_file']) if (job and job.get('input_file')) else None
            if current and current.exists() and not staged.exists():
                current.rename(staged)
                moved_back = True
        except Exception:
            logger.exception('批量文件提交回滚：文件搬回暂存目录失败 %s', job_id)
        try:
            delete_job(job_id, delete_files=moved_back)
        except Exception:
            logger.exception('批量文件提交回滚：删除 job 失败 %s', job_id)


@router.post("/batch-files")
async def batch_submit_files(request: Request):
    """批量提交**已上传的本地文件**（多选上传后一次排进队列）。

    body: {"file_paths": ["/abs/staged/path", ...], "options": {...}, "model": ..., ...}
          file_paths 是 ``POST /api/jobs/upload`` 返回的 ``file_path``（服务端暂存文件）。

    与 ``POST /api/jobs/batch``（批量 URL）的三点区别：
      - 输入是**暂存文件**不是 URL：路径必须过 ``_resolve_staged_upload``
        （服务端创建的暂存文件、扩展名白名单、位于 uploads/ 直属）；
      - 走**全局处理槽位**（``MAX_CONCURRENT_JOBS``，默认 2），其余任务停在 pending 排队。
        URL 批量走自己的有界并发（`BATCH_CONCURRENCY`，同样默认 2，但可独立调小以
        躲 B站风控，见本文件顶部注释）；本地文件不碰平台，直接用全局槽位，
        这也正是"排一个队列"该有的样子；
      - 固定不做转录预览确认（与 URL 批量一致）：等人工确认会把整批堵在第一个任务上。

    ★ 失败必须回滚：已建的 job 全删（连文件），暂存文件搬回暂存目录，
      绝不留下"建了一半、文件也丢了"的野状态。
    """
    import uuid

    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail='批量文件请求必须是对象')

    file_paths = body.get('file_paths') or []
    if not isinstance(file_paths, list):
        raise HTTPException(status_code=400, detail='file_paths 必须是数组')
    if not file_paths:
        raise HTTPException(status_code=400, detail='没有待提交的文件')
    if len(file_paths) > MAX_BATCH_FILES:
        raise HTTPException(status_code=413, detail=f'单次最多提交 {MAX_BATCH_FILES} 个文件')

    opts = body.get('options') or {}
    if not isinstance(opts, dict):
        raise HTTPException(status_code=400, detail='options 必须是对象')
    model = body.get('model') or get_default_model_key()
    if not model:
        raise HTTPException(status_code=400, detail=NO_MODEL_HINT)
    summary_type = body.get('summary_type') or 'summary'
    do_summary = body.get('do_summary', True)
    dimensions = body.get('dimensions') or opts.get('dimensions')
    if not isinstance(dimensions, dict):
        dimensions = None

    # 解析 + 去重：认领暂存文件 = 把文件搬走，同一个文件不能被两个任务认领
    staged_list = []
    seen: set = set()
    for raw in file_paths:
        if not isinstance(raw, str) or not raw.strip():
            raise HTTPException(status_code=400, detail='file_paths 含空值')
        resolved = _resolve_staged_upload(raw)
        key = str(resolved).lower()
        if key in seen:
            raise HTTPException(status_code=400, detail=f'同一文件重复提交: {resolved.name}')
        seen.add(key)
        staged_list.append(resolved)

    batch_id = str(uuid.uuid4())[:8]
    created: list = []          # [(job_id, staged_path)] —— 回滚时要把文件搬回暂存目录
    try:
        for staged in staged_list:
            job_id = create_job(
                input_type='file',
                input_file=str(staged),
                model=model,
                summary_type=summary_type,
                options=opts,
                do_summary=do_summary,
                # ★ 批量固定不做转录预览确认（与 URL 批量一致）
                preview_before_summary=False,
                dimensions=dimensions,
                batch_id=batch_id,
            )
            created.append((job_id, staged))
            # 先把标题写上（原始文件名主干）：批量面板的子任务列表立刻能认出是哪个文件，
            # 不用等处理流程跑到取标题那一步（媒体文件要等抽完音频才有标题）
            title = Path(staged_original_name(staged.name)).stem
            if title:
                update_job(job_id, title=title)
            # 暂存文件归属到该任务（搬进任务目录 + 改写 input_file）
            attach_staged_upload(job_id, staged)
    except HTTPException:
        _rollback_batch_files(created)
        raise
    except Exception as exc:
        _rollback_batch_files(created)
        logger.exception('批量文件提交失败: %s', exc)
        raise HTTPException(status_code=500, detail=f'批量文件提交失败: {exc}')

    # 全部交给全局槽位：2 个在跑，其余排队（GET /api/jobs/queue 可见）
    from main import start_job
    for job_id, _staged in created:
        start_job(job_id)

    logger.info(f'批量文件任务已提交: batch={batch_id} count={len(created)}')
    return {
        'batch_id': batch_id,
        'job_ids': [job_id for job_id, _ in created],
        'count': len(created),
        'message': f'已提交 {len(created)} 个文件任务，进入处理队列',
    }


# ============ 转录文本全文搜索 ============
@router.get("/search/transcript")
async def search_transcripts(
    q: str = Query(..., min_length=1, description="搜索关键词"),
    limit: int = Query(50, ge=1, le=200, description="最多返回任务数"),
    max_matches_per_job: int = Query(5, ge=1, le=20, description="每个任务最多返回匹配片段数"),
    context_chars: int = Query(80, ge=20, le=300, description="匹配上下文字符数"),
):
    """
    全文搜索转录文本（跨历史任务）。

    搜索范围：所有有 txt 文件的任务（转录文本/OCR文本）。
    返回每个匹配任务的片段（带上下文 + 时间戳）。

    返回:
    {
      "query": q,
      "total_jobs_searched": N,
      "total_jobs_matched": M,
      "results": [
        {
          "job_id": "...", "title": "...", "platform": "...", "created_at": "...",
          "match_count": K,
          "matches": [
            {"text": "...带高亮上下文...", "timestamp": "MM:SS 或 null", "line_no": N}
          ]
        }
      ]
    }
    """
    import asyncio
    import re
    from pathlib import Path
    from db.database import get_connection

    def _scan_sync():
        conn = get_connection()
        # ★ try/finally：此前 conn.close() 不在 finally 里，SQL 执行期间抛异常
        #   （库被锁、JSON 解析失败传播到此处等）连接不归还，句柄累积。
        try:
            # 只搜有 txt 文件路径的任务（不限状态，失败的任务也可能有部分转录）
            rows = conn.execute("""
                SELECT id, title, platform, status, created_at, files
                FROM jobs
                WHERE files LIKE '%"txt"%'
                ORDER BY created_at DESC
                LIMIT ?
            """, (limit * 3,)).fetchall()  # 多取一些，过滤掉无文件的
        finally:
            conn.close()

        results = []
        searched = 0
        # 时间戳正则：[MM:SS - MM:SS] 或 [MM:SS]
        ts_pattern = re.compile(r'\[(\d{1,2}:\d{2}(?::\d{2})?)\s*(?:-\s*\d{1,2}:\d{2}(?::\d{2})?)?\]')

        for row in rows:
            import json
            files = row['files']
            try:
                files_dict = json.loads(files) if isinstance(files, str) else (files or {})
            except Exception:
                continue
            txt_path = files_dict.get('txt', '')
            if not txt_path or not Path(txt_path).exists():
                continue
            searched += 1
            try:
                with open(txt_path, 'r', encoding='utf-8') as f:
                    content = f.read()
            except Exception:
                continue

            # 按行搜索（转录文本通常一行一段，带时间戳）
            lines = content.split('\n')
            matches = []
            q_lower = q.lower()
            for line_no, line in enumerate(lines, 1):
                if q_lower in line.lower():
                    # 提取该行时间戳
                    ts_match = ts_pattern.search(line)
                    timestamp = ts_match.group(1) if ts_match else None

                    # 构建上下文（取匹配位置前后 context_chars 字符）
                    idx = line.lower().find(q_lower)
                    start = max(0, idx - context_chars)
                    end = min(len(line), idx + len(q) + context_chars)
                    context = line[start:end]
                    if start > 0:
                        context = '...' + context
                    if end < len(line):
                        context = context + '...'

                    matches.append({
                        "text": context,
                        "timestamp": timestamp,
                        "line_no": line_no,
                    })
                    if len(matches) >= max_matches_per_job:
                        break

            if matches:
                results.append({
                    "job_id": row['id'],
                    "title": row['title'] or '(未命名)',
                    "platform": row['platform'] or '',
                    "status": row['status'],
                    "created_at": row['created_at'],
                    "match_count": len(matches),
                    "matches": matches,
                })
                if len(results) >= limit:
                    break
        return results, searched

    # 同步扫描（DB + 逐文件读）放线程池，避免卡住事件循环里的任务进度推送
    results, searched = await asyncio.to_thread(_scan_sync)

    return {
        "query": q,
        "total_jobs_searched": searched,
        "total_jobs_matched": len(results),
        "results": results,
    }
