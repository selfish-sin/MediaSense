# -*- coding: utf-8 -*-
"""1.2 功能开关：默认值只有一处，环境变量可覆盖，未知名字不臆造行为。"""
import pytest

from services import quality_flags


@pytest.fixture(autouse=True)
def _no_config_override(monkeypatch):
    """测试不依赖本机 config.py：配置读取统一返回 None。"""
    import services.config_service as cs
    monkeypatch.setattr(cs, 'get_config', lambda *args, **kwargs: None)
    for name in quality_flags.DEFAULTS:
        monkeypatch.delenv(name, raising=False)


def test_defaults():
    assert quality_flags.flag('ENABLE_FIDELITY_CHECK') is True
    assert quality_flags.flag('ENABLE_PRECHECK') is True
    assert quality_flags.flag('ENABLE_QUALITY_STATE') is True
    # 新增注入块未获确认 → 装配默认关闭；分层合成本期不实现
    assert quality_flags.flag('ENABLE_BATCH_WHOLE_ONCE') is False
    assert quality_flags.flag('ENABLE_GLOBAL_SYNTHESIS') is False


def test_env_override(monkeypatch):
    monkeypatch.setenv('ENABLE_BATCH_WHOLE_ONCE', 'true')
    assert quality_flags.flag('ENABLE_BATCH_WHOLE_ONCE') is True
    monkeypatch.setenv('ENABLE_FIDELITY_CHECK', '0')
    assert quality_flags.flag('ENABLE_FIDELITY_CHECK') is False


def test_unknown_flag_is_false():
    assert quality_flags.flag('ENABLE_NOT_REGISTERED') is False


def test_snapshot_covers_all_flags():
    snap = quality_flags.snapshot()
    assert set(snap) == set(quality_flags.DEFAULTS)
