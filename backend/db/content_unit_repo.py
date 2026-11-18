"""内容单元仓储（2026-11-18 深度质量升级 1.1）。

本期只做「记录事实」：长文分批时把每个单元的边界、状态、用量落库，
供质量状态聚合（5.1）与局部重试（5.3）读取；分层全局合成仍不在本期范围。

状态取值：pending / running / done / failed / skipped
"""
import json
import logging
from typing import Any, Dict, List, Optional

from db.database import get_connection

logger = logging.getLogger(__name__)


def upsert_unit(job_id: str, unit_index: int, **fields) -> bool:
    """写入/更新单个单元。未知字段忽略并告警，不静默吞成半条记录。"""
    allowed = {
        'start_char', 'end_char', 'status', 'result_text', 'model_used',
        'identity_hash', 'error', 'input_tokens', 'output_tokens',
    }
    unknown = set(fields) - allowed
    if unknown:
        logger.warning('content_units 未知字段被忽略: %s', sorted(unknown))
    data = {k: v for k, v in fields.items() if k in allowed}
    if not data:
        return False

    columns = ['job_id', 'unit_index'] + list(data)
    placeholders = ', '.join('?' for _ in columns)
    updates = ', '.join(f'{k} = excluded.{k}' for k in data)
    sql = (
        f"INSERT INTO content_units ({', '.join(columns)}) VALUES ({placeholders}) "
        f"ON CONFLICT(job_id, unit_index) DO UPDATE SET {updates}, "
        f"updated_at = CURRENT_TIMESTAMP"
    )
    values = [job_id, unit_index] + list(data.values())

    conn = get_connection()
    try:
        conn.execute(sql, values)
        conn.commit()
        return True
    except Exception as exc:  # 记录事实失败不应打断主任务
        logger.warning('写 content_units 失败 job=%s unit=%s: %s', job_id, unit_index, exc)
        return False
    finally:
        conn.close()


def list_units(job_id: str) -> List[Dict[str, Any]]:
    conn = get_connection()
    try:
        rows = conn.execute(
            'SELECT unit_index, start_char, end_char, status, model_used, error, '
            'input_tokens, output_tokens FROM content_units '
            'WHERE job_id = ? ORDER BY unit_index',
            (job_id,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def build_manifest(job_id: str) -> Optional[Dict[str, Any]]:
    """覆盖清单：总数/完成/失败/跳过/缺失索引。无单元时返回 None（=未记录）。"""
    units = list_units(job_id)
    if not units:
        return None
    total = len(units)
    done = [u['unit_index'] for u in units if u['status'] == 'done']
    failed = [u['unit_index'] for u in units if u['status'] == 'failed']
    skipped = [u['unit_index'] for u in units if u['status'] == 'skipped']
    missing = sorted(set(range(total)) - {u['unit_index'] for u in units})
    return {
        'total': total,
        'done': len(done),
        'failed': failed,
        'skipped': skipped,
        'missing_indexes': missing,
        'complete': not failed and not missing and len(done) == total,
    }


def dumps(manifest: Optional[Dict[str, Any]]) -> Optional[str]:
    return json.dumps(manifest, ensure_ascii=False) if manifest is not None else None
