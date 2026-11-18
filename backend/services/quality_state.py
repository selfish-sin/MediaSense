"""任务质量状态聚合（2026-11-18 深度质量升级 5.1）。

一条规则：**结果页、列表、导出都从这里取状态与缺口**，不要各自 if/else 推断。

状态：
    complete    有成果且没有缺口
    partial     有可读成果，但缺单元/栏目
    review      成果可用，但有校正回退或高风险改动待复核
    failed      无成果
    cancelled   用户取消
    unrecorded  旧数据没有质量证据（不得默认成 complete）

缺口（gap）带 type/detail/action，主行动取「最严重且可执行」的一个。
"""
from typing import Any, Dict, List, Optional

COMPLETE = 'complete'
PARTIAL = 'partial'
REVIEW = 'review'
FAILED = 'failed'
CANCELLED = 'cancelled'
UNRECORDED = 'unrecorded'

_SEVERITY = {FAILED: 5, CANCELLED: 4, REVIEW: 3, PARTIAL: 2, COMPLETE: 1, UNRECORDED: 0}

# 缺口优先级：主行动只给一个，必须是「最严重且可执行」的那个。
# 旧实现的 sort key 用了常量 state，等于没排序，实际取的是 gaps 的插入顺序。
_GAP_PRIORITY = {
    'job_failed': 70,
    'units_failed': 60,
    'units_missing': 50,
    'correction_failed': 40,
    'correction_reverted': 30,
    'correction_integrity': 20,
}

_ACTION_LABELS = {
    'retry_job': '重新总结',
    'retry_failed_units': '仅重试失败单元',
    'review_transcript': '查看校正回退块',
    'retry_correction_units': '重试回退的校正块',
    'none': '无需处理',
}


def _as_dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else []


def _correction_gaps(stats: Dict[str, Any]) -> List[Dict[str, Any]]:
    gaps: List[Dict[str, Any]] = []
    if not stats:
        return gaps
    # 兼容两种键名：correction_stats 用 *_chunks，quality_detail 用短名
    reverted = int(stats.get('reverted_chunks', stats.get('reverted')) or 0)
    failed = int(stats.get('failed_chunks', stats.get('failed')) or 0)
    integrity = int(stats.get('integrity_warnings', stats.get('integrity')) or 0)
    units = _as_list(stats.get('units'))

    if reverted:
        first = next((_as_dict(u).get('unit_index') for u in units
                      if _as_dict(u).get('adoption_status') != 'adopted'), None)
        gaps.append({
            'type': 'correction_reverted',
            'detail': f'{reverted} 个校正块回退原文' + (f'（首个：第 {first + 1} 块）' if first is not None else ''),
            'action': 'retry_correction_units',
            'unit_index': first,
        })
    if failed:
        gaps.append({
            'type': 'correction_failed',
            'detail': f'{failed} 个校正块调用失败，已保留原文',
            'action': 'review_transcript',
        })
    if integrity and not reverted:
        gaps.append({
            'type': 'correction_integrity',
            'detail': f'{integrity} 个校正块未通过完整性校验',
            'action': 'review_transcript',
        })
    return gaps


def _unit_gaps(manifest: Dict[str, Any]) -> List[Dict[str, Any]]:
    gaps: List[Dict[str, Any]] = []
    if not manifest:
        return gaps
    failed = [u for u in _as_list(manifest.get('failed'))]
    missing = [u for u in _as_list(manifest.get('missing_indexes'))]
    if failed:
        gaps.append({
            'type': 'units_failed',
            'detail': f'{len(failed)} 个内容单元失败（索引 {failed[:5]}）',
            'action': 'retry_failed_units',
        })
    if missing:
        gaps.append({
            'type': 'units_missing',
            'detail': f'缺少 {len(missing)} 个单元（索引 {missing[:5]}）',
            'action': 'retry_failed_units',
        })
    return gaps


def derive(job: Dict[str, Any], *, recorded: Optional[bool] = None) -> Dict[str, Any]:
    """由任务事实推出 {state, gaps, primary_action, is_legacy}。

    recorded：调用方是否确知「本次运行留下了质量证据」。
    收尾写库时任务刚跑完、库里还没有任何质量字段，必须显式传 True——
    否则每个没开校正的新任务都会被当成旧数据标成 unrecorded，complete 永远到不了。
    读接口不传，由库里的字段判断。
    """
    status = str(job.get('status') or '').lower()

    if status in ('cancelled', 'canceled'):
        return _result(CANCELLED, [])

    files = _as_dict(job.get('files'))
    has_result = bool(job.get('summary') or job.get('summary_text') or job.get('result_text')
                      or job.get('has_summary')
                      or files.get('summary_md') or files.get('result_md'))
    if status in ('error', 'failed'):
        return _result(FAILED, [{
            'type': 'job_failed',
            'detail': str(job.get('error') or '任务失败，无可用成果'),
            'action': 'retry_job',
        }])

    correction = _as_dict(_as_dict(job.get('quality_detail')).get('correction'))
    if not correction:
        correction = _as_dict(job.get('correction_stats'))
    manifest = _as_dict(job.get('unit_manifest'))

    # 旧数据：三样证据一个都没有 → 未记录（不冒充 complete）。
    # 注意 job.quality_status='unrecorded' 本身不算证据——否则读一遍就被翻案成 complete。
    stored = str(job.get('quality_status') or '').lower()
    has_evidence = bool(correction or manifest or (stored and stored != UNRECORDED))
    if recorded is None:
        recorded = has_evidence
    if not recorded:
        return _result(UNRECORDED, [])

    gaps = _correction_gaps(correction) + _unit_gaps(manifest)
    if not gaps:
        return _result(COMPLETE, [])
    if any(g['type'] in ('units_failed', 'units_missing') for g in gaps):
        return _result(PARTIAL if has_result or status == 'done' else FAILED, gaps)
    return _result(REVIEW, gaps)


def _result(state: str, gaps: List[Dict[str, Any]]) -> Dict[str, Any]:
    ranked = sorted(gaps, key=lambda g: -_GAP_PRIORITY.get(str(_as_dict(g).get('type')), 0))
    primary = ranked[0]['action'] if ranked else 'none'
    return {
        'state': state,
        'gaps': gaps,
        'primary_action': primary,
        'primary_action_label': _ACTION_LABELS.get(primary, primary),
        'is_legacy': state == UNRECORDED,
    }


def summarize_gaps(state_result: Dict[str, Any]) -> str:
    """一行摘要文案（结果页状态条直接用）。"""
    state = state_result.get('state')
    gaps = state_result.get('gaps') or []
    if state == COMPLETE:
        return '已完成'
    if state == CANCELLED:
        return '已取消'
    if state == UNRECORDED:
        return '该任务没有质量记录'
    if state == FAILED:
        return '生成失败'
    head = '部分完成' if state == PARTIAL else '需复核'
    if not gaps:
        return head
    return f'{head}：{gaps[0]["detail"]}'


def worst(states: List[str]) -> Optional[str]:
    known = [s for s in states if s in _SEVERITY]
    return max(known, key=lambda s: _SEVERITY[s]) if known else None
