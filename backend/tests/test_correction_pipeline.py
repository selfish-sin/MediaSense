# -*- coding: utf-8 -*-
"""2.2 校正管线：单元级采用/回退、逐块事实、开关关闭时回到旧口径。"""
from unittest.mock import patch

import pytest

from services import ai_processor as ap

MOCK_CFG = {"name": "test", "key": "glm", "model_id": "glm-4",
            "endpoint": "https://api.example.com/v1/chat/completions",
            "auth_type": "bearer", "api_key": "sk",
            "temperature": 0.3, "max_tokens": 4096}

CHUNK_A = '[00:00] 第一个是「礼」，它不是礼貎的意思。'
CHUNK_B = '[00:51] 古方里甘草用 30g，要注意。'


async def _run(replies, *, fidelity=True, chunks=(CHUNK_A, CHUNK_B)):
    async def fake_call_ai(cfg, prompt, **kw):
        for token, reply in replies:
            if token in prompt:
                return reply, 10, 8
        return '[处理失败: 未匹配]', 1, 1

    with patch('services.ai_processor.get_model_by_key', return_value=MOCK_CFG), \
         patch('services.ai_processor._call_ai', side_effect=fake_call_ai), \
         patch('services.ai_processor._record_token_usage'), \
         patch('services.ai_processor._split_by_boundary', lambda text, n: list(chunks)), \
         patch('services.quality_flags.flag', lambda name: fidelity):
        return await ap.correct_transcript('原始全文', model='glm')


@pytest.mark.asyncio
async def test_reverted_unit_keeps_original_text():
    text, _in, _out, stats = await _run([
        ('礼貎', '[00:00] 第一个是「礼」，它不是礼貌的意思。'),
        ('30g', '[00:51] 古方里甘草用 30mg，要注意。'),
    ])
    assert '它不是礼貌的意思' in text          # 第一块采用
    assert '30g' in text and '30mg' not in text  # 第二块回退原文
    assert stats['adopted_chunks'] == 1
    assert stats['reverted_chunks'] == 1
    assert stats['integrity_warnings'] == 1
    assert [u['adoption_status'] for u in stats['units']] == ['adopted', 'reverted']
    assert any('保真校验未通过' in w for w in stats['warnings'])


@pytest.mark.asyncio
async def test_merged_lines_are_adopted_with_restructure_issue():
    merged = '[00:00] 第一个是「礼」，它不是礼貎的意思。'
    text, _in, _out, stats = await _run([
        ('礼貎', merged),
        ('30g', CHUNK_B),
    ])
    assert '它不是礼貎的意思' in text
    assert stats['reverted_chunks'] == 0
    assert stats['adopted_chunks'] == 2


@pytest.mark.asyncio
async def test_flag_off_returns_to_legacy_marker_count():
    # 旧口径只比标记数量：30g→30mg 不会被拦（这正是 0.1 指出的缺陷）
    text, _in, _out, stats = await _run([
        ('礼貎', '[00:00] 第一个是「礼」，它不是礼貌的意思。'),
        ('30g', '[00:51] 古方里甘草用 30mg，要注意。'),
    ], fidelity=False)
    assert '30mg' in text
    assert stats['reverted_chunks'] == 0
    assert stats['units'] == []


@pytest.mark.asyncio
async def test_failed_sentinel_still_falls_back():
    text, _in, _out, stats = await _run([
        ('礼貎', '[处理失败: 401 密钥无效]'),
        ('30g', CHUNK_B),
    ])
    assert CHUNK_A.replace('\n', '') in text.replace('\n', '')
    assert stats['failed_chunks'] == 1
