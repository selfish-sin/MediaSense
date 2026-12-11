"""
YouTube Tool V2 - FastAPI 入口 + 任务处理主流程
启动 uvicorn + Socket.IO + SPA 路由 + process_job 编排
"""
import asyncio
import os
import re
import sys
import inspect
from contextlib import asynccontextmanager

# Windows 必须用 ProactorEventLoop 才能支持 asyncio.create_subprocess_exec
# 否则 yt-dlp 等子进程调用会抛 NotImplementedError
if sys.platform == 'win32':
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

import logging
import time
from pathlib import Path
from typing import Dict, Any

import socketio
from fastapi import FastAPI, Query
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from starlette.middleware.cors import CORSMiddleware

from config import (
    SERVER_HOST, SERVER_PORT, STATIC_DIR, DOWNLOAD_DIR, DATA_DIR,
    MAX_CONCURRENT_JOBS,
)
import config
from db.database import init_db, get_connection
from db.job_repo import get_job, update_job, finish_job, fail_interrupted_jobs
from db import job_log_repo
from db.model_repo import get_default_model_key, model_display_label
from services.naming import derived_sibling as _derived_sibling
from socket_handlers import emit_log, register_socket_events

# ============ 日志配置 ============
from logging.handlers import TimedRotatingFileHandler
from datetime import date, datetime as _dt
LOG_DIR = DATA_DIR / "logs"
LOG_DIR.mkdir(exist_ok=True)
LOG_FILE = LOG_DIR / "backend.log"

# ★ 按天轮转：backend.log 始终只含"当天"的日志，跨天自动归档为 backend.log.YYYY-MM-DD。
#   /api/logs 只读 backend.log → 面板只会看到当天的日志，不再把多天前的旧条目
#   混进当前滚动（“日志时间不对 / 412还在发生”类误判的根源就是旧条目无日期混入）。
#   backupCount=0：归档文件不自动删除（用户要求关闭自动清除日志）；
#   日志量级约几 MB/年，磁盘占用可忽略。
if LOG_FILE.exists():
    try:
        _mtime = _dt.fromtimestamp(LOG_FILE.stat().st_mtime)
    except OSError:
        _mtime = None
    if _mtime is not None and _mtime.date() != date.today():
        try:
            # 启动时把昨天（或更早）未轮转的主文件挪成归档名
            LOG_FILE.rename(LOG_DIR / f'backend.log.{_mtime:%Y-%m-%d}')
        except OSError as e:
            logger = logging.getLogger(__name__)
            logger.warning(f'日志归档重命名失败（旧进程可能仍占用）: {e}')

file_handler = TimedRotatingFileHandler(
    str(LOG_FILE), when='midnight', backupCount=0, encoding='utf-8'
)
file_handler.suffix = '%Y-%m-%d'
file_handler.setFormatter(logging.Formatter(
    '%(asctime)s [%(levelname)s] %(name)s: %(message)s', datefmt='%m-%d %H:%M:%S'
))

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(name)s: %(message)s',
    datefmt='%m-%d %H:%M:%S',
    handlers=[logging.StreamHandler(), file_handler],
)
logger = logging.getLogger(__name__)


# ============ 代理绕过（config.PROXY_BYPASS_HOSTS → NO_PROXY） ============
def merge_no_proxy(existing: str, hosts) -> str:
    """把 hosts 去重合并进逗号分隔的 NO_PROXY 串（保留原有顺序）"""
    parts = [p.strip() for p in (existing or '').split(',') if p.strip()]
    for h in hosts:
        h = str(h or '').strip()
        if h and h not in parts:
            parts.append(h)
    return ','.join(parts)


def apply_proxy_bypass_hosts() -> None:
    """config.PROXY_BYPASS_HOSTS 里的域名直连、不走系统代理。

    httpx（获取模型/测试连接/AI 总结/chat 所有客户端）trust_env 在客户端
    创建时读 NO_PROXY——启动早期合并写回环境变量即可一处生效、全客户端覆盖。
    用于「走代理隧道对某中转域名 ConnectError、直连正常」的场景。
    """
    hosts = [str(h or '').strip() for h in (getattr(config, 'PROXY_BYPASS_HOSTS', None) or [])]
    hosts = [h for h in hosts if h]
    if not hosts:
        return
    merged = merge_no_proxy(os.environ.get('NO_PROXY', ''), hosts)
    os.environ['NO_PROXY'] = merged
    os.environ['no_proxy'] = merged
    # ★ 用 GBK 控制台安全的符号（★ 在 cp936 内，避免 emoji 触发 UnicodeEncodeError）
    logger.info(
        f"★ 代理绕过：{len(hosts)} 个域名已合并进 NO_PROXY（这些域名将直连，不走系统代理）→ {', '.join(hosts)}"
    )


apply_proxy_bypass_hosts()

# ============ 运行中的任务追踪 ============
RUNNING_JOBS: Dict[str, Dict[str, Any]] = {}

# ============ 全局并发限制 ============
# ★ 上限由 config.MAX_CONCURRENT_JOBS 提供（默认 2；环境变量设为 1 才是严格串行）。
#   批量任务或用户快速连续提交时，超过上限的任务停在 pending 状态排队，等信号量释放。
_job_semaphore = None  # 懒加载创建（需要 event loop）


def get_job_semaphore():
    """懒加载获取信号量（必须在 event loop 内创建）"""
    global _job_semaphore
    if _job_semaphore is None:
        _job_semaphore = asyncio.Semaphore(MAX_CONCURRENT_JOBS)
    return _job_semaphore

# ============ Socket.IO (async mode) ============
_LOCALHOST_ORIGIN_RE = re.compile(r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$")


def _is_localhost_origin(origin, environ=None):
    """engineio CORS 校验回调：与下方 HTTP CORSMiddleware 同一白名单。

    不校验会放任任意网页在用户浏览器里连上本机 socket，订阅任务日志
    （含转录/AI 内容）甚至发送 cancel_job。
    """
    return bool(origin) and bool(_LOCALHOST_ORIGIN_RE.match(origin))


sio = socketio.AsyncServer(
    async_mode='asgi',
    cors_allowed_origins=_is_localhost_origin,
    logger=False,
    engineio_logger=False,
)


async def _safe_emit(event: str, *args, **kwargs):
    """Emit through Socket.IO while tolerating sync test doubles."""
    result = sio.emit(event, *args, **kwargs)
    if inspect.isawaitable(result):
        await result


async def _emit_batch_progress(job_id: str):
    """批量任务子任务到终态（完成/失败/取消）后，推送该批次整体进度。

    负载与 GET /api/jobs/batch/{id} 的 summary 同构（单一事实源：
    get_batch_summary）。非批量任务直接跳过；前端据此实时更新批量面板，
    替代高频 HTTP 轮询。
    """
    try:
        from db.job_repo import get_job, get_batch_summary
        job = get_job(job_id)
        if not job or not job.get('batch_id'):
            return
        summary = get_batch_summary(job['batch_id'])
        if summary:
            await _safe_emit('batch_progress', summary)
    except Exception as e:
        logger.warning(f'batch_progress 推送失败 (job={job_id}): {e}')

# ============ 启动时初始化 ============
@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    logger.info("数据库初始化完成")

    # ★ 重启恢复：上次进程遗留的非终态任务（pending/downloading/transcribing/
    #   preview/summarizing）已无执行者，标记为 failed（注明服务重启中断），
    #   使其可被 retry，避免永久悬挂
    interrupted = fail_interrupted_jobs()
    if interrupted:
        logger.warning(f"检测到 {interrupted} 个被服务重启中断的任务，已标记为 failed（可重试）")

    # 清理格式转换器过期文件（24小时）
    from services.format_converter import cleanup_expired_files
    removed = cleanup_expired_files()
    if removed:
        logger.info(f"格式转换器文件清理完成，移除了 {removed} 个过期项")

    logger.info(f"Swagger UI: http://localhost:{SERVER_PORT}/docs")
    logger.info(f"API根路径: http://localhost:{SERVER_PORT}/api")
    yield


# ============ FastAPI 应用 ============
app = FastAPI(
    title="YouTube Tool V2",
    description="本地视频/音频智能处理工作站",
    version="2.0.0",
    lifespan=lifespan,
)

# ★ 安全：本应用生产/局域网访问均为同源（前端由后端 static 提供），
#   dev 环境 vite 走 proxy 也是同源 —— 三种正常路径都不触发 CORS。
#   故无需放开任意来源，仅白名单 localhost/127.0.0.1（任意端口），
#   杜绝局域网内恶意网页跨域读取本机 API。
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"https?://(localhost|127\.0\.0\.1)(:\d+)?",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ============ 挂载 Socket.IO（路径与前端 path:'/ws/socket.io' 一致） ============
socket_app = socketio.ASGIApp(sio, app, socketio_path='/ws/socket.io')

# ============ 注册路由 ============
# 延迟到日志、代理绕过和运行状态初始化完成后再载入路由。
from routers.jobs import router as jobs_router  # noqa: E402 — 路由载入依赖前面的启动配置
from routers.jobs_ai import router as jobs_ai_router  # noqa: E402 — 路由载入依赖前面的启动配置
from routers.jobs_batch import router as jobs_batch_router  # noqa: E402 — 路由载入依赖前面的启动配置
from routers.models import router as models_router  # noqa: E402 — 路由载入依赖前面的启动配置
from routers.asr import router as asr_router  # noqa: E402 — 路由载入依赖前面的启动配置
from routers.asr_admin import router as asr_admin_router  # noqa: E402 — 路由载入依赖前面的启动配置
from routers.summary import router as summary_router  # noqa: E402 — 路由载入依赖前面的启动配置
from routers.export import router as export_router  # noqa: E402 — 路由载入依赖前面的启动配置
from routers.bilibili import router as bilibili_router  # noqa: E402 — 路由载入依赖前面的启动配置
from routers.download import router as download_router  # noqa: E402 — 路由载入依赖前面的启动配置
from routers.templates import router as templates_router  # noqa: E402 — 路由载入依赖前面的启动配置
from routers.chat import router as chat_router  # noqa: E402 — 路由载入依赖前面的启动配置
from routers.storage_cleanup import router as storage_cleanup_router  # noqa: E402 — 路由载入依赖前面的启动配置
from routers.web_search_admin import router as web_search_admin_router  # noqa: E402 — 路由载入依赖前面的启动配置
# ★ 2026-10-08 删除 routers/search.py 与 /api/search：前端零调用方，search_web()
#   失败静默返回空列表（死按钮风险面）。联网检索的真链路是 services/web_search
#   的 web_search_collect()，由追问（routers/chat.py）与深度研究直接消费，
#   失败原因经 SSE 显式透出、不静默。
# ★ 2026-10-23 新增 routers/web_search_admin.py（/api/web-search）：只做链路配置与
#   自检，**不提供检索能力本身**（无死按钮复用问题）。配的 Key/超时/预算落
#   app_settings，web_search 运行时读取，改完即生效。
# ★ 格式转换已外包到独立工具，converter router 已删除（清理函数迁至 services.format_converter）

app.include_router(jobs_router,   prefix="/api/jobs",      tags=["jobs"])
# ★ jobs_ai 先于 jobs_batch 注册：保持原单路由内 /{job_id}/summary-history
#   先于 /batch/{batch_id} 的匹配顺序（/batch/summary-history 这类边缘路径行为不变）
app.include_router(jobs_ai_router, prefix="/api/jobs",     tags=["jobs-ai"])
app.include_router(jobs_batch_router, prefix="/api/jobs",  tags=["jobs-batch"])
app.include_router(models_router,  prefix="/api/models",    tags=["models"])
app.include_router(asr_router,    prefix="/api/asr",       tags=["asr"])
# ★ ASR 管理写操作（providers CRUD / 测试连接 / 默认设置 / 本地模型生命周期）同域同前缀，
#   只读状态与写操作分文件（routers/asr.py 与 routers/asr_admin.py），对外路径不变
app.include_router(asr_admin_router, prefix="/api/asr",    tags=["asr-admin"])
app.include_router(summary_router, prefix="/api/summary",   tags=["summary"])
app.include_router(export_router,  prefix="/api/export",    tags=["export"])
app.include_router(bilibili_router, prefix="/api/bilibili", tags=["bilibili"])
app.include_router(download_router, prefix="/api/download", tags=["download"])
app.include_router(templates_router, prefix="/api/templates", tags=["templates"])
app.include_router(chat_router,    prefix="/api/jobs",     tags=["chat"])
app.include_router(web_search_admin_router, prefix="/api/web-search", tags=["web-search"])


app.include_router(
    storage_cleanup_router,
    prefix='/api/storage-cleanup',
    tags=['storage-cleanup'],
)


# ── 日志 API（独立路由，避免被 /api/jobs/{job_id} 通配抓走）──
def _read_log_tail(lines: int) -> list:
    """从文件尾部读取最近 N 行（避免每次请求读整个 5MB 日志文件）。"""
    try:
        with open(LOG_FILE, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            # 最多回读 256KB，足够覆盖数千行日志
            start = max(0, size - 256 * 1024)
            f.seek(start)
            tail_bytes = f.read()
    except FileNotFoundError:
        return []
    text = tail_bytes.decode("utf-8", errors="replace")
    all_lines = text.splitlines()
    # 只有起点落在文件中间（可能切在行中央）时首段才是不完整行；
    # start == 0 时首行是完整行，不能丢
    if start > 0 and len(all_lines) > 1:
        all_lines = all_lines[1:]
    return all_lines[-lines:]


@app.get("/api/logs", tags=["system"])
async def get_logs(lines: int = Query(300, ge=1, le=5000)):
    """返回后端日志文件最近 N 行（尾部窗口；不返回全文件行数——
    前端以旧窗口末行为锚点做尾部同步，见 useBackendLogs.fetchLogs）

    ★ 上界必须给（2026-10-13）：负数会经 `all_lines[-lines:]` 反向切片成
      `all_lines[|lines|:]`，语义变成「丢弃前 N 行、返回其余全部」。
    """
    return {"lines": _read_log_tail(lines)}


# ============ Token 统计接口（直接挂在 main，不单独建 router） ============
@app.get("/api/token-usage/history", tags=["token"])
async def get_token_usage_history(limit: int = Query(30, ge=1, le=500)):
    """获取 Token 使用历史（按每次任务记录）

    ★ 上界必须给（2026-10-13）：此前是裸 `int`，而 SQLite 的 `LIMIT -1`
      等于「无上限」——`?limit=-1` 会把整张 token_usage 表拉进内存并全量返回。
      全仓其它分页端点（list_jobs / search_transcripts）都用 Query(ge/le) 限住，
      这里此前是唯一的例外。
    """
    conn = get_connection()
    rows = conn.execute("""
        SELECT tu.id, tu.job_id, tu.model_key, tu.input_tokens, tu.output_tokens,
               tu.created_at, j.title, j.summary_type
        FROM token_usage tu
        LEFT JOIN jobs j ON tu.job_id = j.id
        ORDER BY tu.created_at DESC
        LIMIT ?
    """, (limit,)).fetchall()
    conn.close()
    return {
        "records": [
            {
                "id": r["id"],
                "job_id": r["job_id"],
                "model": r["model_key"],
                "input_tokens": r["input_tokens"],
                "output_tokens": r["output_tokens"],
                "total_tokens": (r["input_tokens"] or 0) + (r["output_tokens"] or 0),
                "title": r["title"] or "",
                "summary_type": r["summary_type"] or "",
                "created_at": r["created_at"],
            }
            for r in rows
        ],
        "total": len(rows),
    }


@app.get("/api/token-usage", tags=["token"])
async def get_token_usage():
    """获取 Token 使用统计（总量 + 按模型分列）"""
    conn = get_connection()
    c = conn.cursor()

    # 总量
    c.execute("SELECT COALESCE(SUM(input_tokens),0), COALESCE(SUM(output_tokens),0) FROM token_usage")
    row = c.fetchone()
    total_input, total_output = int(row[0]), int(row[1])

    # 按模型分列
    c.execute("""
        SELECT model_key,
               COALESCE(SUM(input_tokens),0) AS input_tokens,
               COALESCE(SUM(output_tokens),0) AS output_tokens
        FROM token_usage
        GROUP BY model_key
        ORDER BY (input_tokens + output_tokens) DESC
    """)
    by_model = {}
    for r in c.fetchall():
        by_model[r[0] or 'unknown'] = {
            "input_tokens": int(r[1]),
            "output_tokens": int(r[2]),
        }

    conn.close()
    return {
        "total_input": total_input,
        "total_output": total_output,
        "by_model": by_model,
    }

# ============ 静态文件 + SPA fallback ============
# 生产模式：Vue build输出到 STATIC_DIR (backend/static/)
# base='/' → JS引用路径为 /assets/xxx.js
# 需要为 /assets/* 和根路径 / 返回静态文件，同时不拦截 /api/* 和 /ws/*
if STATIC_DIR.exists():
    # StaticFiles 对目录不存在会直接抛 RuntimeError 导致服务无法启动；
    # 前端未构建/构建不完整（缺 assets 子目录）时跳过挂载并告警，SPA 路由仍可给出构建提示
    assets_dir = STATIC_DIR / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")
        logger.info(f"静态文件目录: {STATIC_DIR}")
    else:
        logger.warning(f"静态目录缺少 assets 子目录，跳过 /assets 挂载（请先构建前端）: {assets_dir}")


def _serve_index():
    """返回 index.html，强制不缓存（确保浏览器每次拿到最新版本）"""
    from fastapi.responses import Response
    index_file = STATIC_DIR / "index.html"
    if not index_file.exists():
        return {"message": "Vue前端尚未构建，请先运行 cd frontend && npm run build"}
    content = index_file.read_bytes()
    return Response(
        content=content,
        media_type="text/html",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
        }
    )


@app.get("/")
async def serve_vue_root():
    """根路径返回SPA（不缓存）"""
    return _serve_index()


@app.get("/{path:path}")
async def serve_vue_spa(path: str):
    """SPA fallback：非API路径返回index.html（不缓存）"""
    # 尝试返回静态文件（如 favicon.ico 等）
    # ★ 安全：先 resolve() 归一化再用 is_relative_to 校验，防 `..` 路径穿越
    #    （字符串 startswith 无法防御 ../ 逐层上溯）
    try:
        static_file = (STATIC_DIR / path).resolve()
    except (OSError, ValueError):
        return _serve_index()
    if static_file.is_file() and static_file.is_relative_to(STATIC_DIR.resolve()):
        return FileResponse(str(static_file))
    # 否则返回 index.html（SPA路由，不缓存）
    return _serve_index()


# ============ Socket.IO 事件处理 ============
register_socket_events(sio)


# ============ 输入获取策略函数（_process_job_impl Step 1 拆分） ============
# 按输入类型获取转录文本，统一返回 (srt_path, txt_path, seg_count, title, platform, files)。
# ★ emit_* 在函数内 import（与原 _process_job_impl 一致），保证测试能以
#   patch("socket_handlers.emit_xxx") 方式替换。


class JobCancelledError(Exception):
    """策略函数内部检测到用户取消；由 _process_job_impl 统一收尾（信号量交由外层释放）。"""


async def _read_text(path: str) -> str:
    """线程池读文本文件：转录全文可达数百 KB~MB，异步上下文里直接
    open().read() 会阻塞事件循环，卡住其他任务的进度推送。"""
    try:
        return await asyncio.to_thread(Path(path).read_text, encoding='utf-8')
    except OSError:
        return ''


async def _extract_bvid(input_url: str):
    """从B站 URL 提取 BV 号；短链 b23.tv 通过 HEAD 重定向解析。"""
    if '/BV' in input_url:
        return input_url.split('/BV')[1].split('?')[0].split('/')[0]
    if '@' in input_url:
        try:
            import requests as _req

            def _resolve_redirect():
                resp = _req.head(input_url, allow_redirects=False, timeout=5)
                return resp.headers.get('Location', '')

            real_url = await asyncio.to_thread(_resolve_redirect)
            if '/BV' in real_url:
                return real_url.split('/BV')[1].split('?')[0].split('/')[0]
        except Exception as e:
            logger.debug(f'短链解析失败 ({input_url}): {e}')
    return None


async def _handle_text_input(text, job_dir, sio, job_id, title, platform, progress_msg,
                             source='text_input'):
    """纯文本/文本文件输入：直接生成 txt+srt，跳过下载与转录。

    source: text_input=直接粘贴 / text_file=上传 .txt/.md 文件（来源展示区分二者）
    """
    from socket_handlers import emit_progress
    from services.downloader import handle_text_input as _text_input
    txt_path_obj, srt_path_obj = await _text_input(text, job_dir, sio, job_id)
    update_job(job_id, title=title, platform=platform, status='transcribing',
               progress_msg=progress_msg)
    await emit_progress(sio, job_id, 'transcribe', 100, progress_msg)
    return str(srt_path_obj), str(txt_path_obj), len(text) // 1000 + 1, title, platform, {}, \
        {'source': source}


async def _handle_subtitle_file(input_file, job_dir, sio, job_id):
    """字幕文件输入（.srt/.vtt）：直接转换，跳过下载与转录。"""
    from socket_handlers import emit_progress
    from services.downloader import handle_subtitle_file
    txt_path_obj, srt_path_obj = await handle_subtitle_file(
        input_file, job_dir, sio=sio, job_id=job_id
    )
    title = Path(input_file).stem
    update_job(job_id, title=title, platform='文本文件', status='transcribing',
               progress_msg='文本文件已读取，跳过转录')
    await emit_progress(sio, job_id, 'transcribe', 100, '文本文件已读取，跳过转录')
    return str(srt_path_obj), str(txt_path_obj), 0, title, '文本文件', {}, \
        {'source': 'subtitle_file'}


async def _handle_media_file(input_file, job_dir, sio, job_id, model_size, speaker_diarization, language,
                             whisper_device: str = 'auto', transcribe_engine: str = 'cloud_free',
                             asr_provider: str = '', bypass_cache: bool = False):
    """音视频文件上传：提取音频后转录（云端/本地由引擎路由）。"""
    from services.downloader import handle_file_upload
    from services.transcriber import transcribe_audio
    from socket_handlers import check_cancelled
    audio_path, title, platform = await handle_file_upload(input_file, job_dir, sio, job_id)
    files = {'audio': str(audio_path)}
    update_job(job_id, status='transcribing', progress_msg='开始转录上传文件')
    _info: dict = {}
    srt_path, txt_path, seg_count = await transcribe_audio(
        audio_path, model_size=model_size, platform=platform,
        speaker_diarization=speaker_diarization, language=language,
        sio=sio, job_id=job_id,
        cancel_check=lambda: check_cancelled(job_id),
        device=whisper_device,
        engine=transcribe_engine,
        asr_provider=asr_provider,
        bypass_cache=bypass_cache,
        info=_info,
    )
    return srt_path, txt_path, seg_count, title, platform, files, \
        {'source': 'transcription', **_info}


async def _cache_platform_subtitle(cache_id, language, srt_path, txt_path, title,
                                   subtitle_from, sio, job_id):
    """平台字幕**已判定正确**（抽查通过 / 抓取成功）→ 注入缓存池。

    加速项：写入失败只告警，绝不阻断主流程。调用方负责只在已验证正确时调用。
    """
    if not cache_id:
        return
    try:
        from services import ai_cache as _ai_cache
        stored = await asyncio.to_thread(
            _ai_cache.store_subtitle, cache_id, language, srt_path, txt_path,
            title=title, subtitle_from=subtitle_from,
        )
        if stored:
            await emit_log(sio, job_id,
                           f'💾 平台字幕已注入缓存（来源 {subtitle_from}）——下次处理同一视频可秒级复用')
    except Exception as e:
        logger.warning(f'平台字幕缓存写入失败（不影响主流程）: {e}')


async def _handle_url_input(input_url, job_dir, sio, job_id, options,
                            model_size, speaker_diarization, language, whisper_device: str = 'auto',
                            transcribe_engine: str = 'cloud_free', asr_provider: str = ''):
    """URL 输入：B站字幕（含内容抽查）→ 平台原文字幕 → 下载+Whisper 转录（含断点续传）。"""
    from socket_handlers import check_cancelled
    from services.transcriber import transcribe_audio, engine_label
    from services.downloader import (
        download_video, extract_bilibili_subtitles, verify_subtitle_against_audio,
        detect_platform, extract_youtube_subtitles, sanitize_input_url,
    )
    from services.douyin import (
        is_douyin_url, extract_douyin_subtitles, download_douyin_video,
    )

    platform, _ = detect_platform(input_url)
    # 日志/提示用实际引擎显示名（不再写死 "Whisper" 误导用户；标签单一事实源在 transcriber）
    _engine_desc = engine_label(transcribe_engine)
    if asr_provider:
        from services.cloud_asr import provider_label
        _engine_desc = f'{_engine_desc} / {provider_label(asr_provider)}'
    title = ''
    files = {}
    srt_path = None
    txt_path = None
    seg_count = 0
    # 结果可解释性（2026-10-07）：本任务的转录文本来源/引擎/缓存/降级，最终落 jobs.transcript_meta
    meta = None

    # B站特殊路径：优先尝试提取字幕（CC + AI 双路径）
    # ★ force_transcribe=True 时跳过B站字幕，直接下载音频转录
    #   适用于B站AI字幕质量差、需要更高准确度、或不想依赖B站登录态的场景
    force_transcribe = options.get('force_transcribe', False)
    is_bilibili = 'bilibili' in input_url.lower() or 'b23.tv' in input_url.lower()
    is_douyin = is_douyin_url(input_url)

    # ★ 平台字幕缓存（2026-10-11）：同一视频重新处理/重试时复用上次**已验证正确**的字幕，
    #   免去重新探测与内容抽查——B站 412/残字幕等平台侧瞬态失败不再白白回退一次全量转录。
    #   键 = 规范化视频标识 + 语言（**不含音频哈希**：命中时连音频都不用下）。
    _sub_cache_id = None
    _bvid_hint = None  # 供下方 B站分支复用，避免短链二次 HEAD 解析
    if not force_transcribe:
        try:
            from routers.jobs import normalize_url as _normalize_url
            _sub_cache_id = _normalize_url(input_url)
            if is_bilibili and 'bilibili:' not in _sub_cache_id:
                # b23.tv 等短链 normalize_url 拿不到 BV，靠重定向解析补正键
                _bvid_hint = await _extract_bvid(input_url)
                if _bvid_hint:
                    _sub_cache_id = f'bilibili:{_bvid_hint}'
        except Exception as e:
            logger.warning(f'平台字幕缓存标识解析失败（本次跳过缓存）: {e}')
            _sub_cache_id = None
    if _sub_cache_id and not options.get('bypass_cache', False):
        _sub_hit = None
        try:
            from services import ai_cache as _ai_cache
            _sub_hit = await asyncio.to_thread(
                _ai_cache.lookup_subtitle, _sub_cache_id, language, job_dir
            )
        except Exception as e:
            logger.warning(f'平台字幕缓存读取失败（不影响主流程）: {e}')
        if _sub_hit:
            srt_path = _sub_hit['srt_path']
            txt_path = _sub_hit['txt_path']
            title = _sub_hit['title']
            seg_count = _sub_hit['seg_count']
            meta = {'source': 'platform_subtitle', 'subtitle_from': _sub_hit['subtitle_from'],
                    'subtitle_check': 'cached'}
            await emit_log(sio, job_id,
                           f"⚡ 命中平台字幕缓存（{_sub_hit['created_at']} 获取，"
                           f"来源 {_sub_hit['subtitle_from']}）——跳过探测与内容抽查，直接使用")
            update_job(job_id, title=title, platform=platform, status='transcribing',
                       progress_msg='平台字幕缓存命中（跳过下载和转录）')
    elif _sub_cache_id:
        await emit_log(sio, job_id, '⏭ 已忽略平台字幕缓存（用户勾选），将重新获取字幕')

    if is_bilibili and force_transcribe:
        await emit_log(sio, job_id, f'🔧 已开启「强制转录」，跳过B站字幕提取，直接下载音频转录（{_engine_desc}）')
    elif is_bilibili and not srt_path:
        bvid = _bvid_hint or await _extract_bvid(input_url)
        # 短链不一定在输入中直接包含 BV，仍交给提取器做重定向解析。
        if not bvid:
            bvid = '待解析'
        if bvid:
            await emit_log(sio, job_id, f'📄 检测到B站视频，尝试提取字幕（BV={bvid}）...')

            # 读取登录态 cookie（需要AI字幕时必须）
            from services.bilibili_cookies import load_cookies
            _cookies = load_cookies() or {}
            if not _cookies.get('SESSDATA'):
                await emit_log(sio, job_id, '⚠️ 未登录B站，AI字幕可能无法获取（仅CC字幕可用）')

            # 调用字幕提取（异步，不阻塞事件循环）
            sub_result = await extract_bilibili_subtitles(input_url, job_dir, sio, job_id)

            if sub_result.get('success'):
                srt_path = sub_result['srt_path']
                txt_path = sub_result['txt_path']
                # 用B站API返回的视频标题（不是字幕内容第一行）
                title = sub_result.get('title') or bvid
                meta = {'source': 'platform_subtitle', 'subtitle_from': 'bilibili',
                        'subtitle_check': 'skipped' if not options.get('subtitle_check', True) else None}
                await emit_log(sio, job_id, f'📄 B站字幕已下载，待内容抽查确认（{sub_result.get("message", "")}）')
                update_job(job_id, title=title, platform=platform, status='transcribing',
                           progress_msg='B站字幕已获取（跳过下载和转录）')

                # ★ B站字幕内容抽查（默认开启，subtitle_check=false 可关）：
                # B站 AI 字幕在换源/重传后可能仍是旧内容（“历史数据”），
                # 与当前视频对不上却会被一路送进分段/总结。用本地音频开头
                # 与字幕开头做相似度比对，对不上就丢弃字幕改走 Whisper 转录。
                if not force_transcribe and options.get('subtitle_check', True):
                    try:
                        await emit_log(sio, job_id, '🧪 B站字幕内容抽查：下载音频开头片段并与字幕比对（防旧/错误字幕）...')
                        # ★ 只取前 90s（--download-sections）：抽查只看开头，长视频不再为校验
                        #   付整段下载成本（实测 10min 片段 3.3s）；放独立子目录，避免被
                        #   断点续传扫描误当作完整音频复用
                        audio_path, _, _ = await download_video(
                            input_url, job_dir / '_subtitle_check', only_audio=True,
                            max_seconds=90, sio=sio, job_id=job_id
                        )
                        # 采样转写语言必须跟随任务转录语言（默认中文）：
                        # base 模型自动检测会把中文幻觉成英文导致相似度恒≈0，好字幕全被误杀
                        ok, _detail = await verify_subtitle_against_audio(
                            txt_path, str(audio_path), sio=sio, job_id=job_id,
                            language=language,
                        )
                        if ok:
                            meta['subtitle_check'] = 'passed'
                            await emit_log(sio, job_id, f'✅ B站字幕内容抽查通过（{_detail}），使用该字幕')
                            await _cache_platform_subtitle(
                                _sub_cache_id, language, srt_path, txt_path, title,
                                'bilibili', sio, job_id,
                            )
                        else:
                            await emit_log(sio, job_id, f'⚠ B站字幕内容抽查未通过（{_detail}）：疑似旧/错误字幕，丢弃，转转录（{_engine_desc}）')
                            for _p in (srt_path, txt_path):
                                try:
                                    Path(_p).unlink(missing_ok=True)
                                except OSError:
                                    pass
                            # 抽查只下了开头片段，转录需完整音频 → 交给 _acquire_audio 正常下载
                            srt_path = None
                            txt_path = None
                    except Exception as e:
                        meta['subtitle_check'] = 'unavailable'
                        logger.warning(f'B站字幕抽查异常（保留原字幕结果）: {e}')
                        await emit_log(sio, job_id, f'⚠ B站字幕抽查不可用（{e}），按原结果使用字幕')
            else:
                await emit_log(sio, job_id, f'⚠️ 字幕提取失败：{sub_result.get("message", "")}')

    # 抖音：优先尝试 AI 字幕（cla_info，游客接口；实测多数视频无字幕，回退转录，宁缺勿错）
    # force_transcribe=True 时跳过，直接下载音频转录
    if is_douyin and force_transcribe:
        await emit_log(sio, job_id, f'🔧 已开启「强制转录」，跳过抖音AI字幕提取，直接下载音频转录（{_engine_desc}）')
    elif is_douyin and not srt_path:
        # ★ 安全清洗（剥包裹/截断片段/裸 v.douyin.com 短链补全）——批量入口已做，
        #   单任务 URL 此前只在 yt-dlp 路径内部清洗，抖音分支必须提前拿到干净 URL
        input_url = sanitize_input_url(input_url)
        await emit_log(sio, job_id, '📄 检测到抖音视频，尝试提取AI字幕（游客接口）...')
        sub_result = await extract_douyin_subtitles(input_url, job_dir, sio, job_id)
        if sub_result.get('success'):
            srt_path = sub_result['srt_path']
            txt_path = sub_result['txt_path']
            title = sub_result.get('title') or title
            meta = {'source': 'platform_subtitle', 'subtitle_from': 'douyin',
                    'subtitle_check': 'skipped' if not options.get('subtitle_check', True) else None}
            await emit_log(sio, job_id, f'📄 抖音AI字幕已下载，待内容抽查确认（{sub_result.get("message", "")}）')
            update_job(job_id, title=title, platform=platform, status='transcribing',
                       progress_msg='抖音AI字幕已获取（跳过下载和转录）')
            # 与B站同标准：字幕拿到不直接信，下载开头 90s 比对防错位
            # （抖音直链走 ffmpeg 截取，不经 yt-dlp）
            if options.get('subtitle_check', True):
                try:
                    await emit_log(sio, job_id, '🧪 抖音字幕内容抽查：下载音频开头片段并与字幕比对...')
                    audio_path, _, _ = await download_douyin_video(
                        input_url, job_dir / '_subtitle_check', sio=sio, job_id=job_id,
                        max_seconds=90,
                    )
                    ok, _detail = await verify_subtitle_against_audio(
                        txt_path, str(audio_path), sio=sio, job_id=job_id,
                        language=language,
                    )
                    if ok:
                        meta['subtitle_check'] = 'passed'
                        await emit_log(sio, job_id, f'✅ 抖音字幕内容抽查通过（{_detail}），使用该字幕')
                        await _cache_platform_subtitle(
                            _sub_cache_id, language, srt_path, txt_path, title,
                            'douyin', sio, job_id,
                        )
                    else:
                        await emit_log(sio, job_id, f'⚠ 抖音字幕内容抽查未通过（{_detail}）：疑似旧/错误字幕，丢弃，转转录（{_engine_desc}）')
                        for _p in (srt_path, txt_path):
                            try:
                                Path(_p).unlink(missing_ok=True)
                            except OSError:
                                pass
                        srt_path = None
                        txt_path = None
                except Exception as e:
                    meta['subtitle_check'] = 'unavailable'
                    logger.warning(f'抖音字幕抽查异常（保留原字幕结果）: {e}')
                    await emit_log(sio, job_id, f'⚠ 抖音字幕抽查不可用（{e}），按原结果使用字幕')
        else:
            await emit_log(sio, job_id, f'⚠️ 抖音AI字幕提取失败：{sub_result.get("message", "")}，进入转录流程（{_engine_desc}）')

    # YouTube / 通用平台：优先抓官方字幕（CC + 自动生成），比 Whisper 更快更准更省
    # 抓取失败（无字幕/超时）则自动回退到下面的下载+Whisper 转录
    # （抖音不走这里：通用字幕抓取对抖音必失败，且下载走 douyin 直链分支）
    if not srt_path and not is_bilibili and not is_douyin and not force_transcribe:
        await emit_log(sio, job_id, '📄 尝试抓取YouTube/平台原文字幕（CC+自动）...')
        yt_sub = await extract_youtube_subtitles(
            input_url, job_dir, sio, job_id, target_lang=language or 'zh'
        )
        if yt_sub.get('success'):
            srt_path = yt_sub['srt_path']
            txt_path = yt_sub['txt_path']
            title = yt_sub.get('title') or title
            meta = {'source': 'platform_subtitle', 'subtitle_from': 'youtube'}
            await emit_log(sio, job_id, f'✅ 原文字幕抓取成功：{yt_sub.get("message", "已获取字幕")}')
            update_job(job_id, title=title, platform=platform, status='transcribing',
                       progress_msg='原文字幕已获取（跳过转录）')
            # YouTube 路径无内容抽查环节，抓取成功即视为可用 → 注入缓存
            await _cache_platform_subtitle(
                _sub_cache_id, language, srt_path, txt_path, title, 'youtube', sio, job_id,
            )
        else:
            await emit_log(sio, job_id, f'⚠️ 原文字幕抓取失败：{yt_sub.get("message", "")}，进入转录流程（{_engine_desc}）')

    # 如果没有B站字幕 → 获取音频（复用/下载单点）→ 转录
    if not srt_path:
        _retry = options.get('_retry', False)
        file_path, title, platform = await _acquire_audio(
            input_url, job_dir, sio, job_id, options, files,
            title=title, platform=platform,
        )

        update_job(job_id, title=title, platform=platform)

        if check_cancelled(job_id):
            raise JobCancelledError(job_id)

        # ★ 断点续传：检查是否已有转录文件（重试场景）
        skip_transcribe = False
        if _retry:
            # ★ download_video 返回的是 str，统一成 Path 才能 with_suffix
            file_path = Path(file_path)
            expected_srt = file_path.with_suffix('.srt')
            expected_txt = file_path.with_suffix('.txt')
            if expected_srt.exists() and expected_txt.exists() \
               and expected_srt.stat().st_size > 100 \
               and expected_txt.stat().st_size > 100:
                srt_path = str(expected_srt)
                txt_path = str(expected_txt)
                skip_transcribe = True
                meta = {'source': 'transcription', 'resume': True}
                await emit_log(sio, job_id, f'🔁 断点续传：发现已有转录文件，跳过转录（SRT:{expected_srt.stat().st_size}字节 TXT:{expected_txt.stat().st_size}字节）')

        if not skip_transcribe:
            # 转录
            update_job(job_id, status='transcribing', progress_msg='开始转录')
            _info: dict = {}
            srt_path, txt_path, seg_count = await transcribe_audio(
                file_path, model_size=model_size, platform=platform,
                speaker_diarization=speaker_diarization, language=language,
                sio=sio, job_id=job_id,
                cancel_check=lambda: check_cancelled(job_id),
                device=whisper_device,
                engine=transcribe_engine,
                asr_provider=asr_provider,
                bypass_cache=bool(options.get('bypass_cache', False)),
                info=_info,
            )
            meta = {'source': 'transcription', **_info}

    return srt_path, txt_path, seg_count, title, platform, files, meta


# 复用/登记时的视频扩展名（断点续传复用的媒体按扩展名归类，其余按音频素材）
_VIDEO_EXTS = ('.mp4', '.mkv', '.avi', '.mov')
# 分片转录的中间 WAV（long_video_chunk000.wav）：上次失败运行会遗留，
# mtime 比原始音频新——断点续传扫描绝不能把它当主音频捡走（只会转录 5 分钟，
# 且分片检查点恢复链整个失效），恢复应回到原音频走 _transcribe_chunked 复用检查点
_CHUNK_WAV_RE = re.compile(r'_chunk\d{3}\.wav$', re.IGNORECASE)


def _ffprobe_available() -> bool:
    """ffprobe 是否可用（PATH 或项目自带 bin/）。

    ★ 续传有效性校验的**前提**：环境里根本没有 ffprobe 时，`media_duration_seconds`
      对任何文件都返回 None，若照单全收会把所有正常文件误判成截断、每次重试都
      白白重下一遍。所以「工具不可用」必须降级为「跳过校验」，而不是「判定损坏」。
    """
    import shutil
    if shutil.which('ffprobe'):
        return True
    return (Path(__file__).resolve().parent.parent / 'bin' / 'ffprobe.exe').exists()


async def _acquire_audio(input_url, job_dir, sio, job_id, options, files, *,
                         title='', platform=''):
    """获取待转录音频（唯一出口）：断点续传复用 → 按 options 下载。

    ★ 不变量：成功返回的媒体文件一律登记进 files（素材登记单点）——
      断点续传复用与纯音频下载 → files['audio']；视频/视频+音频下载 → files['video']。
    （字幕抽查只下载开头片段、不作为转录输入与素材，见 _handle_url_input 抽查分支。）
    返回 (file_path, title, platform)。
    """
    from services.downloader import download_video
    from services.transcriber import media_duration_seconds

    file_path = None
    if options.get('_retry', False):
        # 搜索 job_dir 下已有音频/视频文件（重试场景）
        audio_exts = ('.m4a', '.mp3', '.wav', '.opus', '.aac', '.webm', '.mp4', '.mkv')
        # ★ 2026-10-13：续传不能只看「后缀 + size > 1000」——下载中断留下的半截文件
        #   同样满足这两个条件。抖音直链下载曾直接往最终 `.mp4` 写（现已改为 `.part`
        #   + 原子改名），但升级前遗留的坏文件仍会被捡起 → 跳过下载 → 送进云端 ASR
        #   → **静默产出截断转录并标记 completed**，用户全程无感知。
        #   这里对**选中的那一个**候选做 ffprobe 有效性校验（每次重试只多一次
        #   ~100ms 探测，不在逐候选循环里做）；不可解码就换下一个候选，
        #   全都不可用则退回重新下载——重新下载永远比拿截断素材凑出假结果安全。
        _probe_ok = _ffprobe_available()
        for f in sorted(job_dir.glob('*'), key=lambda x: x.stat().st_mtime, reverse=True):
            if f.suffix.lower() not in audio_exts or f.stat().st_size <= 1000 \
                    or _CHUNK_WAV_RE.search(f.name):
                continue
            if _probe_ok:
                _dur = await asyncio.to_thread(media_duration_seconds, str(f))
                if not _dur or _dur <= 0:
                    logger.warning(f"续传候选 {f.name} 无法解析时长（疑似下载中断的截断文件），跳过")
                    await emit_log(sio, job_id,
                                   f'⚠ 断点续传：{f.name} 疑似下载不完整（{f.stat().st_size//1024}KB），已跳过')
                    continue
            file_path = f
            title = title or f.stem
            files['video' if f.suffix.lower() in _VIDEO_EXTS else 'audio'] = str(f)
            await emit_log(sio, job_id, f'🔁 断点续传：发现已有文件 {f.name}（{f.stat().st_size//1024}KB），跳过下载')
            break

    if file_path is None:
        update_job(job_id, status='downloading', progress_msg='开始下载')
        # 抖音：yt-dlp 的 Douyin extractor 需浏览器 cookie 且频繁 403，走 douyin 直链下载单点
        # （域名包含 douyin 覆盖 douyin.com / v.douyin.com / iesdouyin.com 三种输入形态）
        if 'douyin' in (input_url or '').lower():
            from services.douyin import download_douyin_video
            file_path, title, platform = await download_douyin_video(
                input_url, job_dir, sio=sio, job_id=job_id,
            )
            # 直链是 mp4：要视频原件时登记 video，否则当音频转录输入（ffmpeg 抽样对 mp4 透明）
            files['video' if (options.get('download_video') or options.get('download_video_only')) else 'audio'] = str(file_path)
        elif options.get('download_video_only', False):
            file_path, title, platform = await download_video(
                input_url, job_dir, only_audio=False, video_only=True, sio=sio, job_id=job_id
            )
            files['video'] = str(file_path)
        elif options.get('download_video', False):
            file_path, title, platform = await download_video(
                input_url, job_dir, only_audio=False, sio=sio, job_id=job_id
            )
            files['video'] = str(file_path)
        else:
            file_path, title, platform = await download_video(
                input_url, job_dir, only_audio=True, sio=sio, job_id=job_id
            )
            files['audio'] = str(file_path)

    if not file_path:
        raise Exception("下载失败，未获取到音频/视频文件")

    return file_path, title, platform


async def process_job(job_id: str):
    """
    主处理流程：串联下载→转录→预览→AI总结→标签
    在后台 asyncio.Task 中运行

    ★ 关键设计：preview 等待期间释放信号量，不阻塞其他任务
    """
    from socket_handlers import check_cancelled, clear_cancel_flag

    # ★ 2026-10-29：登记新一轮日志（重试时轮次递增），并顺手裁掉上一轮超限数据。
    #   放在信号量等待之前：排队日志也属于这一轮，历史详情页能还原"排队→开始"的顺序。
    job_log_repo.begin_run(job_id)

    sem = get_job_semaphore()
    waited = False
    # ★ 共享持有状态：process_job 与 _process_job_impl 读写同一份真相，
    #   避免 preview 阶段内部释放后，外层用陈旧标志二次释放（许可数 over-release）
    sem_state = {'held': False}
    try:
        while True:
            if check_cancelled(job_id):
                update_job(job_id, status='cancelled', error='用户取消')
                return
            try:
                await asyncio.wait_for(sem.acquire(), timeout=0.25)
                sem_state['held'] = True
                break
            except asyncio.TimeoutError:
                if not waited and sio:
                    from socket_handlers import emit_log
                    await emit_log(sio, job_id, '⏳ 等待处理队列（并发限制，前序任务完成后再开始）...')
                    waited = True

        if waited and sio:
            from socket_handlers import emit_log
            await emit_log(sio, job_id, '▶ 队列释放，开始处理')
        # _process_job_impl 内部管理信号量：
        # - preview 等待前释放，等待后重新获取
        # - 通过共享的 sem_state['held'] 记录当前是否仍持有信号量
        await _process_job_impl(job_id, sem, sem_state)
        if sem_state['held']:
            sem.release()
            sem_state['held'] = False
    except Exception:
        # 异常时无论处于哪个阶段，只按 sem_state 的真实持有状态释放一次，
        # 杜绝 preview 内部已释放后外层二次释放（over-release）
        if sem_state['held']:
            sem.release()
            sem_state['held'] = False
        raise
    finally:
        # ★ 日志裁剪放在单一收尾出口：正常完成/失败/取消/异常都会经过
        job_log_repo.prune(job_id)
        # ★ 批量任务子任务终态后推送整体进度（单一出口：所有终态路径都流经此处，
        #   含排队期取消/正常完成/失败/异常，无需在各 return 点散落 emit）
        await _emit_batch_progress(job_id)
        current_task = asyncio.current_task()
        registered_task = RUNNING_JOBS.get(job_id, {}).get('task')
        if registered_task is None or registered_task is current_task:
            RUNNING_JOBS.pop(job_id, None)
            clear_cancel_flag(job_id)


_ENGINE_TARGET_SEP = '::'


def _split_engine_target(raw) -> tuple:
    """`transcribe_engine` → (引擎槽位, 具体 provider)。

    工作台下拉支持直选具体 provider（`cloud_free::groq`）；纯槽位值（`cloud_free`）
    provider 部分为空 = 运行时取槽位首选（排序/语种偏好决定）。
    """
    text = str(raw or '').strip()
    if _ENGINE_TARGET_SEP in text:
        engine, _, provider = text.partition(_ENGINE_TARGET_SEP)
        return engine.strip(), provider.strip()
    return text, ''


def resolve_transcribe_engine(options: dict) -> str:
    """任务 options → 实际转录引擎（单点判定，勿在别处再抄一份）。

    - 合法值（`transcriber.ENGINE_VALUES`：cloud/cloud_free/firered/local）原样返回；
      复合值 `engine::provider` 只取前半段（provider 由 `resolve_asr_provider` 单独校验）；
    - **缺省/非法值 → 后端推荐引擎**（`routers.asr.recommended_engine`，免费优先）。

    ★ 不变量：缺省/非法值**绝不落到付费档 `cloud`（MiMo）**——付费档只能由用户在
    「转录引擎」里显式选择（历史泄漏：漏传该字段默认 'cloud'，静默消耗付费额度）。
    """
    from routers.asr import recommended_engine
    from services.transcriber import ENGINE_VALUES
    engine, _ = _split_engine_target((options or {}).get('transcribe_engine'))
    if engine in ENGINE_VALUES:
        return engine
    return recommended_engine()


def resolve_asr_provider(options: dict) -> str:
    """任务 options → 指定的具体云端 provider（空串 = 用槽位首选）。

    只接受 `engine::provider` 复合值，且 provider 必须属于该槽位、已启用、端点密钥齐全；
    任一项不满足都返回空串并留 warning（判定单点在 `cloud_asr.resolve_provider_override`）。
    """
    from services.cloud_asr import resolve_provider_override
    from services.transcriber import ENGINE_VALUES
    engine, provider = _split_engine_target((options or {}).get('transcribe_engine'))
    if engine not in ENGINE_VALUES or not provider:
        return ''
    return resolve_provider_override(engine, provider)


async def _process_job_impl(job_id: str, sem: asyncio.Semaphore = None, sem_state: dict = None):
    """实际的任务处理实现（被 process_job 包装，负责并发控制）

    ★ sem 参数：用于 preview 等待期间释放信号量，不阻塞其他任务
    ★ 返回值：是否仍持有信号量（True=持有需外部释放, False=已内部释放）
    """
    # ★ 用共享 sem_state 记录持有状态；无 sem_state（独立调用）时本地兜底构造
    if sem_state is None:
        sem_state = {'held': sem is not None}
    logger.info(f"process_job 进入: job_id={job_id}")
    from socket_handlers import (
        emit_progress, emit_log, emit_preview,
        set_preview_event, pop_preview_event,
        check_cancelled,
    )
    from services.downloader import prevent_sleep, allow_sleep
    from services.ai_processor import (
        ai_process, TaskCancelledError, summary_total_timeout,
    )
    from services.research_processor import research_process

    # 阻止系统睡眠
    prevent_sleep()
    running_entry = RUNNING_JOBS.setdefault(job_id, {})
    running_entry.update({
        'start_time': running_entry.get('start_time', time.time()),
        'status': 'processing',
    })

    try:
        job = get_job(job_id)
        if not job:
            logger.error(f"任务 {job_id} 不存在")
            return sem_state['held']

        # ★ 已有标签快照（2026-11-01）：自动打标签下线后，任务收尾不再产出新标签，
        #   但也**绝不能把已有标签清空**（用户手动打过 / 历史任务留下 / 端点写入的）。
        #   收尾写库时一律沿用这份快照。
        existing_tags = list(job.get('tags') or [])

        options = job.get('options', {})
        if isinstance(options, str):
            import json
            options = json.loads(options)

        model = job.get('model') or get_default_model_key()
        summary_type = job.get('summary_type', 'summary')
        input_url = job.get('input_url', '')
        # ★ 清洗畸形URL（剪贴板可能带入截断BV片段等前缀垃圾）
        if input_url:
            from services.downloader import sanitize_input_url
            input_url = sanitize_input_url(input_url)
        input_text = job.get('input_text', '')
        input_file = job.get('input_file', '')
        input_type = options.get('input_type', 'url')
        do_summary = options.get('do_summary', True)
        preview_before_summary = options.get('preview_before_summary', False)
        model_size = options.get('model_size', 'base')
        speaker_diarization = options.get('speaker_diarization', False)
        # ★ 转录设备（auto/cuda/cpu）：用户可自选，默认自动探测
        #   非法值按 auto 处理（单点校验，transcriber._resolve_device 再兜底）
        whisper_device = options.get('whisper_device', 'auto')
        if whisper_device not in ('auto', 'cuda', 'cpu'):
            whisper_device = 'auto'
        # ★ 转录引擎：白名单 + 缺省/非法值落推荐（单点 `resolve_transcribe_engine`）——
        #   **绝不隐式落到付费档 MiMo**；失败按回退链自动降级
        #   （本地 ONNX 引擎只在模型就绪时参与兜底，原因可见）
        transcribe_engine = resolve_transcribe_engine(options)
        # ★ 具体 provider（工作台直选）：`engine::provider` 复合值；校验不过即回落槽位首选
        asr_provider = resolve_asr_provider(options)
        # ★ 转录语言默认中文（Whisper自动识别会把中文误判为英文）
        #   前端 settingsStore 默认 'zh'，这里做兜底：None → 'zh'
        #   用户在前端选"自动检测"才会传 null，否则一律尊重用户选择
        language = options.get('transcribe_language')
        if language is None or language == '':
            # 仅在用户明确选了"自动检测"时才允许None；其他情况兜底中文
            # 但前端默认是 'zh'，所以走到这里通常意味着前端没传或传了空
            # 为安全起见，兜底中文
            language = 'zh'

        # 每个任务独立目录
        job_dir = DOWNLOAD_DIR / job_id
        job_dir.mkdir(parents=True, exist_ok=True)

        result = {'files': {}, 'title': '', 'platform': ''}

        await emit_log(sio, job_id, '=' * 60)
        await emit_log(sio, job_id, f'开始处理任务 {job_id}')
        # ★ 模型用「引擎-名称」（模型管理页叫法）：此前打印内部 key，与页面上
        #   看到的模型名对不上，用户会误以为日志里的 ID 是错的/没更新（2026-10-18）
        _model_label = model_display_label(model)
        await emit_log(sio, job_id, f'输入类型: {input_type} | 模型: {_model_label} | 总结类型: {summary_type}')

        # ===== Step 1: 获取转录文本（按输入类型分发到策略函数） =====
        if input_type == 'text':
            # ★ 标题带正文摘要：纯「文本输入」在队列/历史页无法区分多个文本任务
            #   （压缩空白并截断，避免换行/长文本把标题撑爆）
            _brief = ' '.join((input_text or '').split())[:20]
            _text_title = f'文本输入 · {_brief}' if _brief else '文本输入'
            srt_path, txt_path, seg_count, title, platform, step_files, transcript_meta = await _handle_text_input(
                input_text, job_dir, sio, job_id,
                title=_text_title, platform='纯文本', progress_msg='文本已准备',
            )
        elif input_type == 'file':
            from services.storage_cleanup import validate_job_input_path
            input_file = str(validate_job_input_path(input_file, DOWNLOAD_DIR, job_id))
            # 本地文件上传 — 音频/视频/文本类
            file_ext = Path(input_file).suffix.lower()

            if file_ext in ('.txt', '.md'):
                # 文本文件：直接读取 → 跳过转录
                srt_path, txt_path, seg_count, title, platform, step_files, transcript_meta = await _handle_text_input(
                    Path(input_file).read_text(encoding='utf-8'), job_dir, sio, job_id,
                    title=Path(input_file).stem, platform='文本文件',
                    progress_msg='文本文件已读取，跳过转录',
                    source='text_file',
                )
            elif file_ext in ('.srt', '.vtt'):
                # 字幕文件：直接转换 → 跳过转录
                srt_path, txt_path, seg_count, title, platform, step_files, transcript_meta = await _handle_subtitle_file(
                    input_file, job_dir, sio, job_id
                )
            else:
                # 音频/视频文件：需要转录
                srt_path, txt_path, seg_count, title, platform, step_files, transcript_meta = await _handle_media_file(
                    input_file, job_dir, sio, job_id,
                    model_size=model_size, speaker_diarization=speaker_diarization,
                    language=language, whisper_device=whisper_device,
                    transcribe_engine=transcribe_engine,
                    asr_provider=asr_provider,
                    bypass_cache=bool(options.get('bypass_cache', False)),
                )
        else:
            # URL输入
            srt_path, txt_path, seg_count, title, platform, step_files, transcript_meta = await _handle_url_input(
                input_url, job_dir, sio, job_id, options,
                model_size=model_size, speaker_diarization=speaker_diarization,
                language=language, whisper_device=whisper_device,
                transcribe_engine=transcribe_engine,
                asr_provider=asr_provider,
            )
        result['files'].update(step_files)

        result['title'] = title
        result['platform'] = platform
        # 统一转 str，后续所有地方都用字符串，避免 Path 不能 JSON 序列化
        srt_path = str(srt_path)
        txt_path = str(txt_path)
        result['files']['srt'] = srt_path
        result['files']['txt'] = txt_path
        # 结果可解释性：转录来源/实际引擎/缓存/降级随 Step 1 结果一并落库（结果页展示）
        update_job(job_id, files=result['files'], transcript_meta=transcript_meta or None)

        # ===== Step 1.5: AI 校正转录文本（可选） =====
        # ★ 用云端模型校正文本常见错误（同音字、专有名词、标点）——
        #   适用所有文本来源：B站/平台字幕、云端/本地转录、文本输入均可校正。
        #   校正后原 txt 备份为 .raw.txt，srt 不动（字数变化会破坏时间戳对齐）
        ai_correct = options.get('ai_correct', False)
        if ai_correct and txt_path and Path(txt_path).exists():
            from services.ai_processor import correct_transcript_with_fallback
            from db.model_repo import get_default_correct_model_key, get_model_by_key
            # 校正模型解析链：任务选项指定 → DB 校正默认（商汤 glm-5.2）→ 总结主模型
            correct_model = options.get('ai_correct_model') or get_default_correct_model_key() or model
            # ★ 死指针防线（2026-10-06 排查）：DB 校正默认可能指向已删模型
            #   （实测 default_correct_model=longcat-2-0 已不在模型表）——环会跳过它但
            #   每次白耗一个候选槽位并刷"模型不存在"，直接落回总结模型
            if not get_model_by_key(correct_model):
                await emit_log(sio, job_id,
                               f'⚠ 校正模型 {model_display_label(correct_model)} 不存在（已被删除），'
                               f'改用总结模型 {model_display_label(model)}')
                logger.warning(f'[{job_id}] 校正模型 {correct_model} 不存在，回退总结模型 {model}')
                correct_model = model
            # 校正领域模板：default=通用 / tcm=中医（未知值由 correct_transcript 回退 default）
            correct_domain = options.get('ai_correct_domain') or 'default'
            # ★ 不再在此处自造候选列表（2026-10-05）：候选统一由
            #   db.model_repo.resolve_ai_candidates 解析（本次模型 + 用户配置的兜底环），
            #   四个 AI 入口共用一条环，避免"校正一套、总结另一套"的行为分叉。
            try:
                raw_text = await _read_text(txt_path)
                if raw_text.strip():
                    # 备份原文
                    raw_backup = _derived_sibling(txt_path, suffix='.raw')
                    with open(raw_backup, 'w', encoding='utf-8') as f:
                        f.write(raw_text)
                    result['files']['txt_raw'] = raw_backup

                    corrected, c_in, c_out, corr_stats, used_model = await correct_transcript_with_fallback(
                        raw_text, model=correct_model, sio=sio, job_id=job_id,
                        domain=correct_domain,
                        bypass_cache=bool(options.get('bypass_cache', False)),
                    )
                    # 写回 txt（校正后）
                    with open(txt_path, 'w', encoding='utf-8') as f:
                        f.write(corrected)
                    # 记录校正统计，供结果页展示「是否有人工复核提示」
                    result['correction_stats'] = corr_stats
                    update_job(job_id, correction_stats=corr_stats)
                    # 2.2/5.1：逐块事实单独落 quality_detail（units 只存结论，不含正文）
                    try:
                        from services.quality_state import derive as _derive_quality
                        detail = {'correction': {
                            'total': corr_stats.get('total_chunks', 0),
                            'adopted': corr_stats.get('adopted_chunks', 0),
                            'reverted': corr_stats.get('reverted_chunks', 0),
                            'failed': corr_stats.get('failed_chunks', 0),
                            'units': corr_stats.get('units', [])[:200],
                        }}
                        state = _derive_quality({'quality_detail': detail, 'status': 'processing'})
                        if state['state'] != 'complete':
                            # 只有发现问题时才提前落状态；正常完成由收尾统一判定，
                            # 避免中途写 complete 后被失败覆盖成假状态。
                            update_job(job_id, quality_detail=detail, quality_status=state['state'])
                        else:
                            update_job(job_id, quality_detail=detail)
                    except Exception as qe:
                        logger.warning(f'质量状态写入失败（不影响主流程）: {qe}')
                    need_review = (corr_stats['failed_chunks'] or
                                   corr_stats['integrity_warnings'] or
                                   corr_stats['length_warnings'])
                    review_hint = '（⚠ 有批次需人工复核）' if need_review else ''
                    switched_hint = '' if used_model == correct_model else f'（{correct_model} 不可用已自动切换）'
                    await emit_log(sio, job_id, f'📝 已用 {used_model} 校正文本（字幕/转录均适用）{switched_hint}{review_hint}（原文备份: {Path(raw_backup).name}）')
            except TaskCancelledError:
                raise  # ★ 用户取消不能被"校正失败不影响主流程"的兜底吞掉
            except Exception as e:
                logger.warning(f'AI 校正失败（不影响主流程）: {e}')
                await emit_log(sio, job_id, f'⚠ AI 校正失败: {e}（继续用原文本）')

        # ===== Step 1.6: 纯净文本（无时间戳/说话人标记的阅读版；校对开启时基于校正后文本） =====
        if txt_path and Path(txt_path).exists():
            try:
                from services.transcriber import write_clean_text
                clean_path = write_clean_text(txt_path)
                if clean_path:
                    result['files']['txt_clean'] = clean_path
                    update_job(job_id, files=result['files'])
            except Exception as e:
                logger.warning(f'纯净文本生成失败（不影响主流程）: {e}')
        # ===== Step 2: 转录后预览 =====
        if do_summary and preview_before_summary and srt_path:
            preview_text = await _read_text(txt_path)

            await emit_log(sio, job_id, '✅ 转录完成，等待确认后继续AI总结')
            await emit_preview(sio, job_id, preview_text, title=title, platform=platform,
                              srt_path=str(srt_path), txt_path=str(txt_path))
            update_job(job_id, status='preview', progress_msg='等待确认转录文本',
                       preview_text=preview_text)
            await emit_progress(sio, job_id, 'preview', 100, '⏸ 转录完成，请在预览区检查并确认')

            # ★ 等待用户确认前，释放信号量——preview 不占用并发槽位
            # 这样其他任务不会被 preview 中的任务阻塞
            if sem is not None:
                sem.release()
                sem_state['held'] = False  # 标记：不再持有信号量
                await emit_log(sio, job_id, '🔓 已释放处理槽位，其他任务可继续')

            preview_event = asyncio.Event()
            set_preview_event(job_id, preview_event)
            try:
                await asyncio.wait_for(preview_event.wait(), timeout=3600)  # 最多等1小时
            except asyncio.TimeoutError:
                await emit_log(sio, job_id, '⚠ 预览等待超时，自动继续')

            pop_preview_event(job_id)

            # ★ 用户确认后，重新获取信号量才能继续 AI 总结（消耗资源）
            if sem is not None:
                await emit_log(sio, job_id, '⏳ 等待处理队列（重新获取槽位）...')
                # ★ 与入口一致的取消感知获取：预览等待期间用户可能点了取消，
                #   若直接 acquire() 会无限阻塞且不响应取消，死任务占着 RUNNING_JOBS
                while True:
                    if check_cancelled(job_id):
                        await emit_log(sio, job_id, '⏹ 预览等待期间用户取消')
                        update_job(job_id, status='cancelled', error='用户取消')
                        await _safe_emit('done', {
                            'job_id': job_id, 'success': False,
                            'error': '用户取消', 'cancelled': True,
                        })
                        return sem_state['held']
                    try:
                        await asyncio.wait_for(sem.acquire(), timeout=0.25)
                        sem_state['held'] = True  # 标记：重新持有信号量
                        await emit_log(sio, job_id, '▶ 获得槽位，继续处理')
                        break
                    except asyncio.TimeoutError:
                        continue

            # 检查是否取消了
            if check_cancelled(job_id):
                await emit_log(sio, job_id, '⏹ 用户取消处理')
                update_job(job_id, status='cancelled', error='用户取消')
                await _safe_emit('done', {'job_id': job_id, 'success': False, 'error': '用户取消'})
                # 取消时也要释放刚获取的信号量
                if sem is not None and sem_state['held']:
                    sem.release()
                    sem_state['held'] = False
                return sem_state['held']

            # 用户可能编辑了文本
            updated_job = get_job(job_id)
            edited_text = updated_job.get('edited_preview_text', '') if updated_job else ''
            if edited_text:
                # ★ 校正覆盖提示：若启用了 AI 校正且用户编辑与校正后文本不同，
                #   告知用户其编辑已覆盖校正结果（编辑优先，不阻断）
                if ai_correct:
                    try:
                        pre_edit_text = await _read_text(txt_path)
                    except Exception:
                        pre_edit_text = ''
                    if edited_text != pre_edit_text:
                        await emit_log(sio, job_id,
                                       'ℹ 检测到用户编辑，已用编辑内容覆盖 AI 校正结果（编辑优先）')
                with open(txt_path, 'w', encoding='utf-8') as f:
                    f.write(edited_text)
                await emit_log(sio, job_id, f'✅ 已应用用户编辑（{len(edited_text)}字符）')

        # ===== Step 3: AI 总结 =====
        if do_summary and txt_path:
            # ★ 开始前再检查一次取消标记
            from socket_handlers import check_cancelled
            if check_cancelled(job_id):
                await emit_log(sio, job_id, '⏹ 用户取消处理')
                update_job(job_id, status='cancelled', error='用户取消')
                await _safe_emit('done', {'job_id': job_id, 'success': False, 'error': '用户取消', 'cancelled': True})
                if sem is not None and sem_state['held']:
                    sem.release()
                    sem_state['held'] = False
                return False

            text_content = await _read_text(txt_path)

            # ★ 空转录防线（2026-10-06 排查）：识别结果为空还去调 AI 总结，
            #   只会产出无中生有的幻觉文本——明确失败并给可行动指引
            if not (text_content or '').strip():
                raise Exception(
                    '转录文本为空（视频可能无语音、字幕被判定不可用或识别全部失败）'
                    '——任务按失败处理；可换转录引擎或关闭强制转录后重试'
                )

            update_job(job_id, status='summarizing', progress_msg='AI处理中')

            summary_options = {
                'word_count': options.get('word_count', '不限'),
                'tone': options.get('tone', '中性'),
                'format': options.get('format', 'markdown'),
                'purpose': options.get('purpose', '学习'),
                'edited_prompt': options.get('edited_prompt', ''),
                'custom_prompt': options.get('custom_prompt', ''),
                'full_override': options.get('full_override', ''),
                'org_strategy': options.get('org_strategy', 'argument_progression'),
            }

            # ★ 模块化提示词：从 options 中提取 dimensions（由 create_job 存入）
            #   类型闸门：外部脚本可能把对象存成字符串（"@{role=...}"），直接进
            #   build_modular_prompt 会在 dict.update 抛 ValueError → 任务 500。
            dimensions = options.get('dimensions')
            if not isinstance(dimensions, dict):
                dimensions = None

            # ★ 深度研究模式检测
            # 2026-10-17：删除「长文本 ≥5000 字自动切成某个写死模型」的旧策略——
            #   那个 key 早已从模型库删除（分支恒不生效），且按字数替用户换模型本来就不该硬编码。
            is_research = (
                summary_type in ('deep_research', 'research')
                or (dimensions and isinstance(dimensions, dict) and dimensions.get('depth') == 'research')
            )

            # ★ 路由：根据模式选择处理管线 + 超时
            # ★ 忽略缓存（2026-10-06）：用户勾选后本次 AI 加工不复用缓存、全新生成
            _bypass_cache = bool(options.get('bypass_cache', False))
            if _bypass_cache:
                await emit_log(sio, job_id, '⏭ 已忽略 AI 缓存（用户勾选），将全新生成')
            # ctx 收实际 AI 调用链：兜底环换过模型时，任务结果里能看到"这次实际调了谁"
            ai_ctx: dict = {}
            if is_research:
                result_text, in_tok, out_tok = await asyncio.wait_for(
                    research_process(
                        text_content, title=title or options.get('input_url', '未命名'), model=model,
                        sio=sio, job_id=job_id, bypass_cache=_bypass_cache,
                    ),
                    timeout=3600.0,
                )
            else:
                try:
                    result_text, in_tok, out_tok = await asyncio.wait_for(
                        ai_process(
                            text_content, summary_type=summary_type, model=model,
                            sio=sio, job_id=job_id, summary_options=summary_options,
                            dimensions=dimensions, ctx=ai_ctx, bypass_cache=_bypass_cache,
                        ),
                        # 2026-12-11：多批/汇总各自有单轮预算，整体外壳随之上调；
                        # 半死连接由流式空闲检测快速失败，不会真等满这里。
                        timeout=summary_total_timeout(),
                    )
                except asyncio.TimeoutError as e:
                    # 裸 TimeoutError 的 str() 是空串 → 用户只看到空白失败原因
                    raise Exception(
                        f'AI 总结整体超时（超过 {summary_total_timeout():g}s）——'
                        '可把文本拆小分批总结，或换更快模型后重试'
                    ) from e
                _chain = ai_ctx.get('call_chain') or []
                if _chain:
                    result['ai_call_chain'] = _chain
                    # ★ model 记「真正产出正文的那个」：兜底成功时首选模型已 503，
                    #   继续记首选会让列表/导出/结果页都写着没跑成的模型（用户看到的就是"换模型没生效"）。
                    #   首选与失败原因仍完整保留在 ai_call_chain 里。
                    model = next((s.get('model') for s in reversed(_chain) if s.get('ok')), model)
                    # 落库：有换模型（>1 次尝试）才存，单次成功没有展示价值。
                    update_job(job_id, model=model,
                               ai_call_chain=_chain if len(_chain) > 1 else None)

            # ★ 契约检查：AI 层失败时返回哨兵串（[处理失败: ...]）而非抛异常，
            #   若不拦截会被当作正常结果写盘并标记 success=True，用户看到的“总结”其实是错误。
            #   这里显式失败，路由到下方 except → finish_job(False) + done{success:false, error}
            if isinstance(result_text, str) and result_text.lstrip().startswith('[处理失败'):
                raise Exception(result_text.strip())
            # ★ 空结果防线（2026-10-06）：零正文已被兜底环判失败，这里是最后一道闸——
            #   绝不允许任务 completed 而总结为空（实测 41ea670a：minimax 只吐思考过程，
            #   空串不是哨兵串、绕过了上面的检查，任务照样 completed）
            if not str(result_text or '').strip():
                raise Exception('AI 未返回任何内容（模型可能只输出了思考过程），任务按失败处理；可重新总结并换模型重试')

            # 保存结果到文件
            result_md_path = _derived_sibling(
                txt_path, stem_suffix=f'__{summary_type}', extension='.md',
            )
            with open(result_md_path, 'w', encoding='utf-8') as f:
                f.write(result_text)
            result['files']['result_md'] = str(result_md_path)
            result['result_text'] = result_text
            result['token_usage'] = {'input': in_tok, 'output': out_tok}

            # ★ 自动打标签已下线（2026-11-01）：产品侧的标签功能早已撤掉
            #   （前端 generateTags/updateTags 零调用方），但管线里仍在每个总结任务
            #   末尾多发一次完整 LLM 调用——实测还常因首选模型只吐思考过程而换模型重试
            #   一次。纯浪费：多一次计费 + 多几秒，对批量任务尤其明显。
            #   端点 POST /generate-tags、PUT /tags 与 tags 列保留（历史数据/导出件
            #   的「标签」行仍要能显示），只是不再自动触发。

        # ===== 完成 =====
        # ★ 取消竞态：收尾前再查一次；若已取消则不写结果、不推 success
        if check_cancelled(job_id):
            await emit_log(sio, job_id, '⏹ 用户取消处理（收尾阶段）')
            update_job(job_id, status='cancelled', error='用户取消')
            await _safe_emit('done', {
                'job_id': job_id,
                'success': False,
                'error': '用户取消',
                'cancelled': True,
            })
            return sem_state['held']

        # 如果 do_summary=False，把文本存到 result_text 供前端显示
        if not do_summary and not result.get('result_text') and txt_path:
            try:
                result['result_text'] = await _read_text(txt_path)
            except Exception:
                pass
        # 5.1：收尾时按任务事实定终态（质量状态只有这一个写入口）
        try:
            from services.quality_state import derive as _derive_quality
            job_now = get_job(job_id) or {}
            job_now['status'] = 'done'
            job_now['has_summary'] = bool(result.get('result_text'))
            # recorded=True：这是刚跑完的新任务，库里还没有质量字段属正常，
            # 不传的话每个未开校正的任务都会被标成 unrecorded。
            state = _derive_quality(job_now, recorded=True)
            update_job(job_id, quality_status=state['state'])
        except Exception as qe:
            logger.warning(f'质量状态收敛失败（不影响主流程）: {qe}')

        finished = finish_job(job_id, success=True, files=result.get('files', {}),
                              token_usage=result.get('token_usage', {}))
        if not finished:
            # 终态保护：期间被取消 → 不写 result_text/历史，推取消 done
            await emit_log(sio, job_id, '⏹ 任务已取消，跳过结果写入')
            await _safe_emit('done', {
                'job_id': job_id,
                'success': False,
                'error': '用户取消',
                'cancelled': True,
            })
            return sem_state['held']

        # tags 刻意不出现在 update_job 的参数里：不带该字段 = 不改写，
        # 保留用户/历史写入的标签（此前每次收尾都传 tags=[] 会把它清空）。
        update_job(job_id, title=result.get('title', title),
                   platform=result.get('platform', platform),
                   result_text=result.get('result_text', ''))

        # ★ 总结保存到 summary_history（2026-10-13 修复 P0）
        #   版本号在事务内由 MAX(version)+1 推导——此前硬编码 `version=1`，
        #   任务重试成功会用本次结果覆盖用户归档的 v1，并把 summary_version 打回 1。
        if result.get('result_text'):
            from db.job_repo import append_summary_version
            _saved_version = append_summary_version(
                job_id=job_id,
                summary_type=summary_type, model=model,
                result_text=result['result_text'],
                tags=existing_tags,
                token_usage=result.get('token_usage', {}),
                files=result.get('files', {}),
            )
            if _saved_version is None:
                # 存档失败不回滚任务结果，但要可见（否则版本指针会与历史表脱节）
                logger.warning(f"任务 {job_id} 总结存档失败，历史版本指针保持原值")
            else:
                update_job(job_id, summary_version=_saved_version)

        await emit_log(sio, job_id, '✅ 任务处理完成！')
        await _safe_emit('done', {
            'job_id': job_id,
            'success': True,
            'title': result.get('title', ''),
            'files': result.get('files', {}),
            'token_usage': result.get('token_usage', {}),
        })

        logger.info(f"任务 {job_id} 完成: title={result.get('title', '')}")
        return sem_state['held']

    except JobCancelledError:
        # ★ 策略函数内部（下载完成后）检测到取消：不写结果，交由外层释放信号量
        await emit_log(sio, job_id, '⏹ 任务已取消')
        update_job(job_id, status='cancelled', error='用户取消')
        await _safe_emit('done', {'job_id': job_id, 'success': False, 'error': '用户取消'})
        return sem_state['held']
    except Exception as e:
        # ★ 区分用户取消 vs 真正异常
        from services.ai_processor import TaskCancelledError
        from services.transcriber import TranscriptionCancelledError
        if isinstance(e, (TaskCancelledError, TranscriptionCancelledError)):
            await emit_log(sio, job_id, '⏹ 用户取消任务')
            update_job(job_id, status='cancelled', error='用户取消')
            await _safe_emit('done', {
                'job_id': job_id,
                'success': False,
                'error': '用户取消',
                'cancelled': True,
            })
            # 取消时释放信号量
            if sem is not None and sem_state['held']:
                sem.release()
                sem_state['held'] = False
            return False
        logger.error(f"任务 {job_id} 处理失败: {e}", exc_info=True)
        finish_job(job_id, False, error=str(e))
        await _safe_emit('done', {
            'job_id': job_id,
            'success': False,
            'error': str(e),
        })
        return sem_state['held']  # 异常时返回当前信号量持有状态

    finally:
        allow_sleep()


def is_job_running(job_id: str) -> bool:
    """Return whether this process already owns a live task for the job."""
    task = RUNNING_JOBS.get(job_id, {}).get('task')
    return task is not None and not task.done()


def start_job(job_id: str):
    """启动后台任务处理；同一 job 在单进程内最多只有一个 live task。"""
    existing_task = RUNNING_JOBS.get(job_id, {}).get('task')
    if existing_task is not None and not existing_task.done():
        logger.warning(f"任务 {job_id} 已在运行，忽略重复启动")
        return existing_task

    task = asyncio.create_task(process_job(job_id))
    RUNNING_JOBS[job_id] = {'task': task, 'start_time': time.time()}
    logger.info(f"后台任务已启动: {job_id}")

    # 捕获任务异常，避免静默失败
    def _on_task_done(t):
        if t.cancelled():
            logger.info(f"后台任务已取消: {job_id}")
            return
        exc = t.exception()
        if exc:
            logger.error(f"❌ 任务 {job_id} 异常退出: {exc}", exc_info=exc)
    task.add_done_callback(_on_task_done)
    return task


# ============ 启动方式 ============
# uvicorn main:socket_app --host 0.0.0.0 --port 7001 --reload

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "main:socket_app",
        host=SERVER_HOST,
        port=SERVER_PORT,
        reload=False,  # 改为 False，避免任务运行时文件变动触发热重启导致任务卡死
        log_level="info",
    )
