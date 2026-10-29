"""任务运行日志仓储（2026-10-29，历史详情页回看）。

**为什么落库**：日志此前只经 Socket.IO 实时推送 + 浏览器 localStorage（每任务 200 条、
只留最近 10 个任务），换设备/清缓存/任务变多就没了；全局 `app.log` 里也没有这些
`emit_log` 的进度行（它只走 socket，不写 logger）。历史详情页要回看「当时怎么跑的」
就必须有服务端持久化。

**写入单点**：`socket_handlers.emit_log()` 在推送前调用 `append()`，全仓 119 处调用点
零改动。写入是 best-effort：任何异常只告警，绝不打断任务主流程（日志不能成为新的失败点）。

**上限**：`config.JOB_LOG_KEEP`（默认 1000）。`begin_run()` 与任务收尾各裁一次，
覆盖「跑到一半崩溃/被 kill，没走到收尾」的残留。
"""
import logging
import os
import sqlite3
import threading
from typing import Any, Dict, List, Optional

import config
from db import database as _database

logger = logging.getLogger(__name__)

# ★ config.py 是用户本地文件（gitignored），老安装里没有下面两个常量：
#   getattr + env 双重兜底，否则升级后启动即 ImportError，env 也调不动。
KEEP_LIMIT = getattr(config, 'JOB_LOG_KEEP', int(os.getenv('YT_JOB_LOG_KEEP', '1000')))
LINE_MAX_CHARS = getattr(config, 'JOB_LOG_LINE_MAX_CHARS', int(os.getenv('YT_JOB_LOG_LINE_MAX_CHARS', '2000')))

# 进程内轮次表：job_id -> run_no（重试时由 begin_run 递增）。
# 没登记时按 1 兜底（任务外的零散日志归入第一轮，不额外查库）。
_run_state: Dict[str, int] = {}

# 写入失败告警上限：DB 长时间锁死时避免每行一条 warning 刷爆日志
_WARN_BUDGET = 5
_warn_count = 0

# ★ 日志写入专用长连接（2026-10-29 实测后引入）：
#   走 `get_connection()` 时每条日志 = 新建连接(含 3 条 PRAGMA) 3.9ms + 首提交 fsync 2.9ms
#   ≈ 6.6ms，而 `emit_log` 是同步调用 ⇒ 每条日志阻塞事件循环 6.6ms（一次任务 60~100 条
#   ≈ 0.5s，期间 socket 推送与 AI 流式 token 全部停摆）。复用连接 + `synchronous=NORMAL`
#   实测降到 0.06ms/条。日志不是关键数据，掉电丢最后几行可接受，故不对它付 fsync 代价。
#   连接按 `DB_PATH` 归属：测试逐用例切临时库，路径一变必须重连（否则写到上一个库里）。
_lock = threading.RLock()
_conn: Optional[sqlite3.Connection] = None
_conn_path: Optional[str] = None


def _warn(message: str) -> None:
    global _warn_count
    if _warn_count >= _WARN_BUDGET:
        return
    _warn_count += 1
    suffix = '（后续同类告警已省略）' if _warn_count == _WARN_BUDGET else ''
    logger.warning(f'任务日志写入失败（不影响任务本身）: {message}{suffix}')


def _connection() -> sqlite3.Connection:
    """取复用长连接（调用方必须持有 `_lock`）。

    路径变更、连接已关闭或写入抛过错时会重建，保证测试隔离与故障自愈。
    """
    global _conn, _conn_path
    path = str(_database.DB_PATH)
    if _conn is not None and _conn_path == path:
        return _conn
    _reset_connection()
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA busy_timeout=5000')
    conn.execute('PRAGMA synchronous=NORMAL')  # 只有本连接；jobs 等关键写入不受影响
    _conn, _conn_path = conn, path
    return conn


def _reset_connection() -> None:
    global _conn, _conn_path
    if _conn is not None:
        try:
            _conn.close()
        except Exception:
            pass
    _conn = None
    _conn_path = None


def close_connection() -> None:
    """释放长连接（测试/进程收尾用；正常运行时不需要调）。"""
    with _lock:
        _reset_connection()


def begin_run(job_id: str) -> int:
    """登记一次新的处理轮次，返回轮次号（1 起）。

    在 `main.process_job` 入口调用：重试会带来新的 run_no，历史详情页据此把
    「第一次跑」和「重试那一次」的日志分开。顺手裁剪上一轮可能残留的超限数据。
    """
    run_no = 1
    try:
        with _lock:
            row = _connection().execute(
                'SELECT COALESCE(MAX(run_no), 0) FROM job_logs WHERE job_id = ?',
                (job_id,),
            ).fetchone()
        run_no = int(row[0]) + 1 if row and row[0] is not None else 1
    except Exception as exc:
        # 表不存在（测试用未迁移的库）/DB 暂不可用：按第一轮记，日志本身不阻断任务
        with _lock:
            _reset_connection()
        _warn(str(exc))
    _run_state[job_id] = run_no
    prune(job_id)
    return run_no


def append(job_id: str, msg: str) -> None:
    """追加一条任务日志（best-effort，永不抛异常）。"""
    if not job_id or msg is None:
        return
    text = str(msg).strip()
    if not text:
        return
    if len(text) > LINE_MAX_CHARS:
        text = text[:LINE_MAX_CHARS] + '…'
    run_no = _run_state.get(job_id, 1)
    try:
        with _lock:
            conn = _connection()
            conn.execute(
                'INSERT INTO job_logs (job_id, run_no, msg) VALUES (?, ?, ?)',
                (job_id, run_no, text),
            )
            conn.commit()
    except Exception as exc:
        # 连接坏了（被外部删库/句柄失效）就丢掉，下一条重建，别让一次故障永久写不进
        with _lock:
            _reset_connection()
        _warn(str(exc))


def get_logs(job_id: str, limit: int = 200,
             before_id: Optional[int] = None) -> Dict[str, Any]:
    """按时间正序返回某任务最近 `limit` 条日志。

    `before_id` 用于「加载更早」：只取 id 小于它的行，返回页内仍按正序。
    `has_more` 由「本次页内最旧一条之前是否还有行」判定，前端据此显示按钮。
    """
    with _lock:
        conn = _connection()
        total = conn.execute(
            'SELECT COUNT(*) FROM job_logs WHERE job_id = ?', (job_id,)
        ).fetchone()[0]
        sql = 'SELECT id, run_no, msg, created_at FROM job_logs WHERE job_id = ?'
        params: List[Any] = [job_id]
        if before_id:
            sql += ' AND id < ?'
            params.append(int(before_id))
        sql += ' ORDER BY id DESC LIMIT ?'
        params.append(int(limit))
        rows = conn.execute(sql, params).fetchall()

        has_more = False
        if rows:
            oldest_id = rows[-1]['id']
            has_more = conn.execute(
                'SELECT 1 FROM job_logs WHERE job_id = ? AND id < ? LIMIT 1',
                (job_id, oldest_id),
            ).fetchone() is not None
    lines = [
        {
            'id': row['id'],
            'run': row['run_no'],
            'time': row['created_at'],
            'msg': row['msg'],
        }
        for row in reversed(rows)
    ]
    return {
        'lines': lines,
        'total': int(total or 0),
        'has_more': has_more,
        'keep_limit': KEEP_LIMIT,
    }


def prune(job_id: str, keep: Optional[int] = None) -> int:
    """把某任务日志裁到最近 `keep` 条，返回删除条数（best-effort）。"""
    limit = int(keep if keep is not None else KEEP_LIMIT)
    if limit <= 0:
        return 0
    try:
        with _lock:
            conn = _connection()
            count = conn.execute(
                'SELECT COUNT(*) FROM job_logs WHERE job_id = ?', (job_id,)
            ).fetchone()[0]
            if not count or count <= limit:
                return 0
            deleted = conn.execute(
                'DELETE FROM job_logs WHERE job_id = ? AND id NOT IN ('
                ' SELECT id FROM job_logs WHERE job_id = ? ORDER BY id DESC LIMIT ?'
                ')',
                (job_id, job_id, limit),
            ).rowcount
            conn.commit()
            return int(deleted or 0)
    except Exception as exc:
        with _lock:
            _reset_connection()
        _warn(str(exc))
        return 0


def delete_logs(job_id: str) -> int:
    """删除某任务全部日志（任务删除时由 job_repo 调用，或测试清理用）。"""
    _run_state.pop(job_id, None)
    try:
        with _lock:
            conn = _connection()
            deleted = conn.execute(
                'DELETE FROM job_logs WHERE job_id = ?', (job_id,)
            ).rowcount
            conn.commit()
            return int(deleted or 0)
    except Exception as exc:
        with _lock:
            _reset_connection()
        _warn(str(exc))
        return 0
