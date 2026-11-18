# -*- coding: utf-8 -*-
"""5.1 质量状态聚合：状态、缺口、主行动只能有一套口径。"""
from services import quality_state as qs


def _correction(**kwargs):
    base = {'total': 3, 'adopted': 3, 'reverted': 0, 'failed': 0, 'units': []}
    base.update(kwargs)
    return base


def test_legacy_job_is_unrecorded_not_complete():
    result = qs.derive({'status': 'completed', 'files': {'result_md': 'x.md'}})
    assert result['state'] == qs.UNRECORDED
    assert result['is_legacy'] is True


def test_clean_correction_is_complete():
    result = qs.derive({'status': 'completed', 'quality_detail': {'correction': _correction()}})
    assert result['state'] == qs.COMPLETE
    assert result['gaps'] == []
    assert result['primary_action'] == 'none'


def test_reverted_units_are_review_with_action():
    detail = {'correction': _correction(reverted=2, adopted=1, integrity_warnings=2, units=[
        {'unit_index': 0, 'adoption_status': 'adopted'},
        {'unit_index': 1, 'adoption_status': 'reverted'},
    ])}
    result = qs.derive({'status': 'completed', 'quality_detail': detail,
                        'files': {'result_md': 'x.md'}})
    assert result['state'] == qs.REVIEW
    assert result['primary_action'] == 'retry_correction_units'
    assert '第 2 块' in result['gaps'][0]['detail']
    assert '回退' in qs.summarize_gaps(result)


def test_failed_correction_chunks_alone_are_review():
    detail = {'correction': _correction(failed=1, adopted=2)}
    result = qs.derive({'status': 'completed', 'quality_detail': detail})
    assert result['state'] == qs.REVIEW
    assert result['primary_action'] == 'review_transcript'


def test_unit_failures_are_partial():
    manifest = {'total': 3, 'done': 2, 'failed': [1], 'skipped': [], 'missing_indexes': []}
    result = qs.derive({'status': 'completed', 'files': {'result_md': 'x.md'},
                        'quality_detail': {'correction': _correction()},
                        'unit_manifest': manifest})
    assert result['state'] == qs.PARTIAL
    assert result['primary_action'] == 'retry_failed_units'


def test_failed_and_cancelled_take_precedence():
    assert qs.derive({'status': 'error', 'error': '模型超时'})['state'] == qs.FAILED
    assert qs.derive({'status': 'cancelled'})['state'] == qs.CANCELLED
    result = qs.derive({'status': 'cancelled',
                        'quality_detail': {'correction': _correction(reverted=1)}})
    assert result['state'] == qs.CANCELLED


def test_worst_helper():
    assert qs.worst(['complete', 'review', 'partial']) == qs.REVIEW
    assert qs.worst([]) is None


def test_new_job_without_correction_is_complete_when_recorded():
    """收尾时库里还没有质量字段，但本次运行确实产出了结果——不能标成 unrecorded。"""
    result = qs.derive({'status': 'done', 'has_summary': True}, recorded=True)
    assert result['state'] == qs.COMPLETE
    assert result['is_legacy'] is False


def test_stored_unrecorded_never_flips_to_complete():
    """已写库的 unrecorded 读回来仍是 unrecorded，不能因为字段非空就翻案。"""
    result = qs.derive({'status': 'done', 'has_summary': True,
                        'quality_status': 'unrecorded'})
    assert result['state'] == qs.UNRECORDED


def test_primary_action_prefers_unit_failures_over_correction():
    """两类缺口同时存在时，主行动取更严重的「仅重试失败单元」。"""
    detail = {'correction': _correction(failed=1, reverted=1)}
    manifest = {'failed': [2], 'missing_indexes': []}
    result = qs.derive({'status': 'done', 'has_summary': True,
                        'quality_detail': detail, 'unit_manifest': manifest})
    assert result['state'] == qs.PARTIAL
    assert result['primary_action'] == 'retry_failed_units'
