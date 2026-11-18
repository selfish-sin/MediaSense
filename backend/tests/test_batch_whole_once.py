# -*- coding: utf-8 -*-
"""4.1 全篇栏目一次生成：只做可离线验证的解析/装配；开关默认关闭，指令待用户确认。"""
from services import batch_whole_once as bwo


def test_collects_h2_titles_in_template_order():
    titles = bwo.collect_whole_titles('summary')
    assert titles == ['## 核心主题', '## 主要内容', '## 关键细节', '## 一句话总结']


def test_forms_without_h2_have_no_titles():
    assert bwo.collect_whole_titles('bullets') == []
    assert bwo.collect_whole_titles('freeform') == []


def test_should_apply_requires_flag_multiple_batches_and_non_chapter():
    assert bwo.should_apply('summary', 3, flag_enabled=True) is True
    assert bwo.should_apply('summary', 1, flag_enabled=True) is False
    assert bwo.should_apply('summary', 3, flag_enabled=False) is False
    assert bwo.should_apply('chapters', 3, flag_enabled=True) is False
    assert bwo.should_apply('bullets', 3, flag_enabled=True) is False
    assert bwo.should_apply('summary', 3) is False   # 默认开关关闭


def test_directive_mentions_titles_and_body_rule():
    directive = bwo.build_directive(bwo.collect_whole_titles('summary'))
    assert '【分批输出约束】' in directive
    assert '核心主题' in directive
    assert '`## `' in directive and '`### `' in directive


def test_assemble_puts_first_title_before_body():
    titles = ['## 核心主题', '## 一句话总结']
    assembled = bwo.assemble(['### 小节一\n正文甲', '### 小节二\n正文乙'],
                             '## 核心主题\n综述\n## 一句话总结\n一句', titles)
    assert assembled.index('## 核心主题') < assembled.index('### 小节一')
    assert '### 小节二' in assembled
    assert '（本栏目未生成）' not in assembled


def test_assemble_marks_missing_whole_sections():
    titles = ['## 核心主题', '## 一句话总结']
    assembled = bwo.assemble(['### 小节一\n正文甲'], '## 核心主题\n只有综述', titles)
    assert '（本栏目未生成）' in assembled


def test_registered_form_check():
    assert bwo.is_registered_form('summary') is True
    assert bwo.is_registered_form('dialogue') is False   # 2026-10-18 已删
