# -*- coding: utf-8 -*-
"""4.2 合批摘要取样：超限时保头保尾并显式标注省略，不再静默丢结尾。"""
from services.ai_processor import (
    _BATCH_DIGEST_LIMIT,
    _assemble_batched,
    _build_batch_digest_prompt,
    _digest_sample,
)
from services.prompt_builder import output_batch_plan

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


def test_digest_prompt_marks_optional_sections():
    """可省略栏目（如精读「前后照应」）没有内容就整节不写，不留「未发现」占位。"""
    titles = ['## 这段内容在追问什么', '## 前后照应']
    prompt = _build_batch_digest_prompt(
        {'output': 'close_reading'}, '### 1. 一诊\n正文', titles,
        optional_titles={'## 前后照应'})
    assert '「前后照应」可省略' in prompt
    assert '不要用「未发现……」占位' in prompt

    plain = _build_batch_digest_prompt({'output': 'chapters'}, '### 1. 甲\n正文',
                                       ['## 整体综述'])
    assert '可省略' not in plain


def test_assemble_marks_missing_sections():
    assembled = _assemble_batched('### 第一章\n正文', '## 整体综述\n综述正文', ['## 整体综述', '## 关键评价'])
    assert '（本栏目未生成）' in assembled
    assert assembled.index('## 整体综述') < assembled.index('### 第一章')


def test_default_limit_unchanged():
    assert _BATCH_DIGEST_LIMIT == 40000


# ── 2026-12-13：全篇栏目改为显式声明 ──
def test_plan_excludes_example_chapter_titles():
    """回归：模板里的「## 第一部分 [MM:SS]…」是示例大章，不是全篇栏目。
    旧实现从模板抓 `## ` 行会把它们装进装配，产出「…（本栏目未生成）」而任务仍 complete。"""
    plan = output_batch_plan({'output': 'chapters', 'rules': 'standard'})
    assert plan['titles'] == ['## 整体综述', '## 整体评价']
    assert not any('第一部分' in t for t in plan['titles'])
    assert plan['container'] == ''
    assert plan['numbering'] == 'chapter'


def test_plan_drops_evaluation_section_under_no_eval_stance():
    """禁评立场下，形态自带的评价栏目整节不写，装配时也不能等它、不能报缺。"""
    plan = output_batch_plan({'output': 'chapters', 'rules': 'descriptive'})
    assert plan['titles'] == ['## 整体综述']
    recorder = output_batch_plan({'output': 'chapters', 'rules': 'standard', 'role': 'recorder'})
    assert recorder['titles'] == ['## 整体综述']


def test_reading_forms_have_container_and_optional_titles():
    close = output_batch_plan({'output': 'close_reading', 'rules': 'descriptive'})
    assert close['container'] == '## 跟着原片展开'
    assert close['numbering'] == 'ordinal'
    assert close['titles'] == ['## 这段内容在追问什么', '## 前后照应']
    assert '## 前后照应' in close['optional']

    case = output_batch_plan({'output': 'case_review', 'rules': 'descriptive'})
    assert case['container'] == '## 分段还原诊治过程'
    assert case['titles'] == [
        '## 这一案难在哪里', '## 他凭什么敢定，又凭什么敢改', '## 需要补的基础知识']
    assert case['optional'] == set()


def test_trial_reading_forms_have_container_and_optional_titles():
    """2026-12-13 试读版：中医讲授/理论精读同样声明容器与全篇栏目，长素材不走逐批散装。"""
    tcm = output_batch_plan({'output': 'tcm_guided'})
    assert tcm['container'] == '## 讲者是怎样走到这一步的'
    assert tcm['numbering'] == 'ordinal'
    assert tcm['titles'] == ['## 这一讲改变了哪一步理解', '## 医理辨析']
    assert '## 医理辨析' in tcm['optional']

    theory = output_batch_plan({'output': 'theory_guided'})
    assert theory['container'] == '## 论证如何展开'
    assert theory['titles'] == [
        '## 问题怎样改变了', '## 哪些地方接在一起', '## 最有解释力的一步与它的边界']
    assert '## 哪些地方接在一起' in theory['optional']


def test_declared_titles_exist_in_templates():
    """防漂移：合批声明里的标题必须真的在形态正文里，否则汇总结果对不上。"""
    from services.prompt_builder import _get_module_template
    for output in ('close_reading', 'case_review', 'tcm_guided', 'theory_guided'):
        tpl = _get_module_template('output', output)
        plan = output_batch_plan({'output': output})
        for title in plan['titles']:
            assert title in tpl, f'{output}: {title} 不在模板里'
        if plan['container']:
            assert plan['container'] in tpl, f'{output}: 容器 {plan["container"]} 不在模板里'


def test_non_chapter_form_has_no_plan():
    assert output_batch_plan({'output': 'summary'}) is None
    assert output_batch_plan({'output': 'bullets'}) is None


def test_assembly_keeps_container_and_skips_missing_optional():
    assembled = _assemble_batched(
        '### 1. 甲段\n正文', '## 这段内容在追问什么\n起点',
        ['## 这段内容在追问什么', '## 前后照应'],
        container='## 跟着原片展开', optional_titles={'## 前后照应'})
    assert '（本栏目未生成）' not in assembled
    assert '## 跟着原片展开' in assembled
    assert (assembled.index('## 这段内容在追问什么')
            < assembled.index('## 跟着原片展开')
            < assembled.index('### 1. 甲段'))


def test_assembly_keeps_placeholder_for_required_section():
    assembled = _assemble_batched(
        '### 1. 甲段', '', ['## 这一案难在哪里'], optional_titles=set())
    assert '## 这一案难在哪里' in assembled
    assert '（本栏目未生成）' in assembled


def test_case_review_assembly_puts_difficulty_first_and_confidence_last():
    """医案：难处在病程前，把握来源与基础知识在病程后。"""
    whole = ('## 这一案难在哪里\n难处\n\n'
             '## 他凭什么敢定，又凭什么敢改\n把握\n\n## 需要补的基础知识\n知识')
    assembled = _assemble_batched(
        '### 1. 一诊\n正文', whole,
        ['## 这一案难在哪里', '## 他凭什么敢定，又凭什么敢改', '## 需要补的基础知识'],
        container='## 分段还原诊治过程')
    assert (assembled.index('## 这一案难在哪里')
            < assembled.index('## 分段还原诊治过程')
            < assembled.index('### 1. 一诊')
            < assembled.index('## 他凭什么敢定，又凭什么敢改')
            < assembled.index('## 需要补的基础知识'))
    assert '（本栏目未生成）' not in assembled
