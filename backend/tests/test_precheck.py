# -*- coding: utf-8 -*-
"""3.1 预检：三档、冲突可定位、成本未知不写 0 元、零外部调用。"""
import time

import pytest

from services import precheck
from services.prompt_builder import get_default_dimensions


@pytest.fixture(autouse=True)
def _no_overrides(monkeypatch):
    monkeypatch.setattr(precheck, '_load_module_overrides', lambda: {})


def _codes(report):
    return [item['code'] for item in report['items']]


def test_default_dimensions_pass():
    report = precheck.run_precheck(get_default_dimensions(), text_chars=12000)
    assert report['ok'] is True
    assert report['severity'] in ('ok', 'info')
    assert report['external_calls'] == 0


def test_invalid_module_blocks():
    dims = get_default_dimensions()
    dims['output'] = 'no_such_form'
    report = precheck.run_precheck(dims)
    assert report['ok'] is False
    assert report['severity'] == 'block'
    assert 'invalid_module' in _codes(report)
    blocked = [i for i in report['items'] if i['level'] == 'block'][0]
    assert 'output.no_such_form' in blocked['location']


def test_tcm_with_standard_is_registered_conflict():
    dims = get_default_dimensions()
    dims.update({'mode': 'tcm', 'rules': 'standard'})
    report = precheck.run_precheck(dims)
    conflict = next(i for i in report['items'] if i['code'] == 'tcm_vs_standard')
    assert conflict['level'] == 'warn'
    assert 'mode=tcm' in conflict['location'] and 'rules=standard' in conflict['location']
    assert report['ok'] is True          # 可确认，不是硬阻断
    assert report['severity'] == 'warn'


def test_full_word_count_with_short_material_warns():
    dims = get_default_dimensions()
    dims.update({'word_count': 'full'})
    report = precheck.run_precheck(dims, text_chars=4000)
    inflation = next(i for i in report['items'] if i['code'] == 'inflation_risk')
    assert inflation['level'] == 'warn'
    assert '12000' in inflation['message']

    auto_deep = dict(dims, word_count='auto', depth='deep')
    assert precheck.effective_word_count(auto_deep) == 'full'
    assert 'inflation_risk' in [i['code'] for i in precheck.run_precheck(auto_deep, text_chars=4000)['items']]


def test_long_material_mentions_batching():
    report = precheck.run_precheck(get_default_dimensions(), text_chars=120000)
    assert 'batch_expected' in _codes(report)


def test_missing_length_is_unknown_not_zero():
    report = precheck.run_precheck(get_default_dimensions())
    item = next(i for i in report['items'] if i['code'] == 'length_unknown')
    assert item['level'] == 'info'
    assert '0 元' in item['message'] or '未提供' in item['message']


def test_cost_unknown_never_zero():
    report = precheck.run_precheck(get_default_dimensions(), model='glm')
    item = next(i for i in report['items'] if i['code'] == 'cost_unknown')
    assert '未知' in item['message']
    assert '0 元' not in item['message'].replace('不要依赖 0 元提示', '')


def test_precheck_is_fast_for_huge_text():
    started = time.perf_counter()
    precheck.run_precheck(get_default_dimensions(), text_chars=500_000)
    assert time.perf_counter() - started < 2.0


def test_none_dimensions_are_explicit_skip_not_missing():
    """2026-12-13：`none`＝显式不注入，不能按「正文为空」拦下阅读类配方"""
    dims = get_default_dimensions()
    dims.update({'role': 'none', 'rules': 'none', 'depth': 'none', 'word_count': 'none'})
    report = precheck.run_precheck(dims, text_chars=12000)
    assert report['ok'] is True
    assert not any(i['code'] in ('empty_template', 'invalid_module') for i in report['items'])
    # depth=none 时 auto 不再被当成 normal/full
    assert precheck.effective_word_count(dims) == 'none'
    dims_auto = dict(dims, word_count='auto')
    assert precheck.effective_word_count(dims_auto) == 'none'
    assert 'inflation_risk' not in _codes(precheck.run_precheck(dims_auto, text_chars=2000))
