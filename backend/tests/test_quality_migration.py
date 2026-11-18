# -*- coding: utf-8 -*-
"""1.1 迁移：只加本期用得到的结构，旧库可重复初始化，JSON 字段能往返。"""
from db.content_unit_repo import build_manifest, dumps, list_units, upsert_unit
from db.database import get_connection, init_db
from db.job_repo import create_job, get_job, update_job


def _columns(table: str) -> set:
    conn = get_connection()
    try:
        rows = conn.execute(f'PRAGMA table_info({table})').fetchall()
        return {row['name'] for row in rows}
    finally:
        conn.close()


def test_init_is_idempotent_and_adds_columns():
    init_db()
    init_db()  # 旧库重跑不报错
    assert {'quality_status', 'quality_detail', 'unit_manifest'} <= _columns('jobs')
    assert {'quality_status', 'unit_manifest'} <= _columns('summary_history')
    assert {'job_id', 'unit_index', 'start_char', 'end_char', 'status', 'result_text',
            'model_used', 'identity_hash', 'error', 'input_tokens', 'output_tokens'} <= _columns('content_units')


def test_quality_detail_roundtrip():
    job_id = create_job('text', input_text='测试文本')
    update_job(job_id, quality_detail={'correction': {'reverted': 1}},
               quality_status='review')
    job = get_job(job_id)
    assert job['quality_detail']['correction']['reverted'] == 1
    assert job['quality_status'] == 'review'


def test_unit_upsert_is_unique_per_index():
    job_id = create_job('text', input_text='测试文本')
    upsert_unit(job_id, 0, status='done', start_char=0, end_char=10, input_tokens=5)
    upsert_unit(job_id, 1, status='failed', error='boom')
    upsert_unit(job_id, 0, status='done', end_char=12)  # 同索引重写不新增
    units = list_units(job_id)
    assert len(units) == 2
    assert units[0]['end_char'] == 12
    assert units[0]['input_tokens'] == 5   # 未提供的字段不被清空


def test_manifest_reflects_gaps():
    job_id = create_job('text', input_text='测试文本')
    assert build_manifest(job_id) is None       # 无单元 = 未记录
    upsert_unit(job_id, 0, status='done')
    upsert_unit(job_id, 1, status='failed', error='x')
    upsert_unit(job_id, 2, status='skipped')
    manifest = build_manifest(job_id)
    assert manifest['total'] == 3
    assert manifest['done'] == 1
    assert manifest['failed'] == [1]
    assert manifest['complete'] is False
    assert dumps(manifest)


def test_unknown_field_is_ignored_not_crashing():
    job_id = create_job('text', input_text='测试文本')
    assert upsert_unit(job_id, 0, status='done', nonsense=1) is True
    assert {u['status'] for u in list_units(job_id)} == {'done'}
