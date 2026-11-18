# -*- coding: utf-8 -*-
"""4.2 合批摘要取样：超限时保头保尾并显式标注省略，不再静默丢结尾。"""
from services.ai_processor import (
    _BATCH_DIGEST_LIMIT,
    _assemble_batched,
    _build_batch_digest_prompt,
    _digest_sample,
)

HEAD = '开头内容'
TAIL = '结尾修正：第三点应改为不能排除该解释。'


def _long_text() -> str:
    filler = '中段内容。' * 9000   # 45000 字，稳超 40000 上限
    return HEAD + filler + TAIL


def test_short_text_untouched():
    text = '很短的章节正文'
    assert _digest_sample(text) == text


def test_long_text_keeps_head_and_tail():
    text = _long_text()
    sample = _digest_sample(text)
    assert sample.startswith(HEAD)
    assert sample.endswith(TAIL)
    assert '省略约' in sample
    assert len(sample) < len(text)


def test_omission_count_is_reported():
    text = _long_text()
    sample = _digest_sample(text, limit=1000)
    head_len = int(1000 * 2 / 3)
    omitted = len(text) - head_len - (1000 - head_len)
    assert f'省略约 {omitted} 字' in sample


def test_prompt_contains_tail_and_titles():
    text = _long_text()
    prompt = _build_batch_digest_prompt(
        {'output': 'chapters'}, text, ['## 整体综述', '## 关键评价'])
    assert TAIL in prompt
    assert '整体综述' in prompt and '关键评价' in prompt
    assert len(prompt) < len(text) + 6000


def test_assemble_marks_missing_sections():
    assembled = _assemble_batched('### 第一章\n正文', '## 整体综述\n综述正文', ['## 整体综述', '## 关键评价'])
    assert '（本栏目未生成）' in assembled
    assert assembled.index('## 整体综述') < assembled.index('### 第一章')


def test_default_limit_unchanged():
    assert _BATCH_DIGEST_LIMIT == 40000
