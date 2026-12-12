"""
云端 ASR（SiliconFlow SenseVoice）纯逻辑与编排测试

不触网：_do_request / detect_silences / export_chunks / transcribe_file 均可注入替身。
export_chunks 用项目自带 ffmpeg 生成真实音频验证（毫秒级，不触网）。
"""
import gc
import json
import logging
import shutil
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

from services import cloud_asr
from services.cloud_asr import (
    CloudASRConfigError,
    CloudASRUnavailableError,
    cloud_asr_configured,
    detect_silences,
    distribute_times,
    parse_silences,
    plan_cuts,
    preferred_provider,
    split_sentences,
    strip_rich_tags,
    transcribe_file,
    transcribe_audio_cloud,
)
from services.transcriber import TranscriptionCancelledError


@pytest.fixture
def asr_enabled(monkeypatch):
    """显式配置两个测试槽位，不依赖本机免费档设置或密钥。请求边界由用例替换。"""
    monkeypatch.setattr('config.ASR_CLOUD_ENABLED', True, raising=False)
    monkeypatch.setattr(
        'config.ASR_CLOUD_ENDPOINT',
        'https://api.siliconflow.cn/v1/audio/transcriptions', raising=False)
    monkeypatch.setattr('config.ASR_CLOUD_API_KEY', 'sk-test-fake-key', raising=False)
    monkeypatch.setattr('config.ASR_CLOUD_MODEL', 'FunAudioLLM/SenseVoiceSmall', raising=False)
    monkeypatch.setattr('config.ASR_FREE_ENABLED', True, raising=False)
    monkeypatch.setattr('config.ASR_FREE_ENDPOINT', 'https://asr-test.invalid/v1/audio/transcriptions', raising=False)
    monkeypatch.setattr('config.ASR_FREE_API_KEY', 'sk-test-free-key', raising=False)
    monkeypatch.setattr('config.ASR_FREE_MODEL', 'FunAudioLLM/XingChenASR-V3.2-Ultra', raising=False)


@pytest.fixture
def no_sleep(monkeypatch):
    monkeypatch.setattr(cloud_asr.time, 'sleep', lambda *_: None)


# provider 配置的读取单点已改为「DB（asr_providers 表）优先 → config.py 兜底」。
# 本模块的用例都是验证 config.py 兜底语义与编排逻辑，因此屏蔽 DB 层，让它们保持
# 改造前的确定行为；DB 优先与槽位解析由 test_asr_providers.py 显式覆盖。
_DEFAULT_SLOTS = {'cloud': 'mimo', 'cloud_free': 'xingchen'}


@pytest.fixture(autouse=True)
def _config_only_providers(monkeypatch):
    monkeypatch.setattr('db.asr_repo.get_provider', lambda key: None)
    monkeypatch.setattr('db.asr_repo.get_provider_for_engine', lambda engine: _DEFAULT_SLOTS.get(engine))
    monkeypatch.setattr('db.asr_repo.get_default_engine', lambda: '')
    # provider 级限流器是跨用例的模块单例：429 冷却会污染后续用例（实测踩过），
    # 每个用例前后都清空。
    cloud_asr.reset_throttles()
    yield
    cloud_asr.reset_throttles()


# ============ parse_silences ============

class TestParseSilences:
    def test_normal_pairs(self):
        text = "[silencedetect @ 0x1] silence_start: 10.0\nsilence_end: 10.6 | silence_duration: 0.6"
        assert parse_silences(text) == [(10.0, 10.6)]

    def test_trailing_silence_without_end(self):
        text = "silence_start: 50.0"
        assert parse_silences(text, total_duration=100.0) == [(50.0, 100.0)]

    def test_empty(self):
        assert parse_silences('', 100.0) == []
        assert parse_silences(None, 100.0) == []

    def test_multiple(self):
        text = ("silence_start: 1.0\nsilence_end: 1.5\n"
                "silence_start: 9.2\nsilence_end: 10.0\n")
        assert parse_silences(text) == [(1.0, 1.5), (9.2, 10.0)]


# ============ detect_silences ============

class TestDetectSilences:
    def test_uses_utf8_decoding(self, monkeypatch):
        """回归（2026-10-21）：text=True 在中文 Windows 按 GBK 解 ffmpeg 的 UTF-8 stderr，
        中文文件名让 reader 线程崩、stderr 变空 → 静音探测静默全灭（实测 47min 音频
        从 169 段静音变 0 段，全程 30s 硬切）。必须显式 utf-8 + errors=replace。"""
        seen = {}

        def fake_run(cmd, **kwargs):
            seen.update(kwargs)
            out = MagicMock()
            out.stderr = ('silence_start: 1.0\nsilence_end: 1.6\n'
                          'silence_start: 9.0\nsilence_end: 10.0\n')
            return out

        monkeypatch.setattr(cloud_asr.subprocess, 'run', fake_run)
        sil = detect_silences('中文标题_081451.m4a', 120.0)
        assert seen.get('encoding') == 'utf-8'
        assert seen.get('errors') == 'replace'
        assert sil == [(1.0, 1.6), (9.0, 10.0)]

    def test_zero_silence_long_audio_warns(self, monkeypatch, caplog):
        """长音频解析出 0 段静音必须留下可行动告警（不能静默退化成全硬切）。"""
        def fake_run(cmd, **kwargs):
            out = MagicMock()
            out.stderr = ''
            return out

        monkeypatch.setattr(cloud_asr.subprocess, 'run', fake_run)
        with caplog.at_level(logging.WARNING, logger='services.cloud_asr'):
            assert detect_silences('a.m4a', 300.0) == []
        assert any('静音探测返回 0 段' in r.message for r in caplog.records)


# ============ 并发/限流（2026-10-21 provider 级可管理） ============

class TestEffectiveConcurrency:
    def test_slot_default_paid_vs_free(self, monkeypatch):
        """未配置时按槽位给默认值：付费档 4（实测 16 路叠打即 429），免费档 8。"""
        monkeypatch.delenv('ASR_CLOUD_CONCURRENCY', raising=False)
        monkeypatch.delattr('config.ASR_CLOUD_CONCURRENCY', raising=False)
        assert cloud_asr._effective_concurrency('mimo') == 4
        assert cloud_asr._effective_concurrency('xingchen') == 8

    def test_provider_value_overrides_slot_default(self, monkeypatch):
        cfg = {'enabled': True, 'endpoint': 'x', 'api_key': 'k', 'model': 'm',
               'api': 'chat', 'name': 'mimo', 'engine': 'cloud', 'concurrency': 2,
               'timeout': 90, 'rate_limit_qps': None, 'cooldown_seconds': None,
               'max_retries': None}
        monkeypatch.setattr(cloud_asr, '_provider_cfg', lambda p='mimo': cfg)
        assert cloud_asr._effective_concurrency('mimo') == 2
        assert cloud_asr._call_timeout('mimo') == 90

    def test_env_still_wins_over_slot_default(self, monkeypatch):
        # 环境变量是显式运维覆盖（config.py 的全局值则让位给槽位默认，见函数注释）
        monkeypatch.setenv('ASR_CLOUD_CONCURRENCY', '6')
        assert cloud_asr._effective_concurrency('mimo') == 6


class TestProviderThrottle:
    def test_429_sets_global_cooldown(self):
        t = cloud_asr._ProviderThrottle()
        t.configure(qps=0, cooldown=5)
        t.note_result(429, None)
        snap = t.snapshot()
        assert snap['rate_limited'] == 1
        assert snap['cooldown_remaining'] > 0
        assert snap['cooldown_seconds'] == 5

    def test_retry_after_extends_cooldown(self):
        t = cloud_asr._ProviderThrottle()
        t.configure(qps=0, cooldown=5)
        t.note_result(429, 30)
        assert t.snapshot()['cooldown_remaining'] > 5

    def test_cooldown_blocks_and_is_cancellable(self):
        """冷却期内 acquire 必须阻塞（不再齐射），且能被取消打断。"""
        t = cloud_asr._ProviderThrottle()
        t.configure(qps=0, cooldown=5)
        t.note_result(429, 5)
        ev = threading.Event()
        threading.Timer(0.1, ev.set).start()
        start = time.monotonic()
        with pytest.raises(TranscriptionCancelledError):
            t.acquire(ev)
        assert time.monotonic() - start < 2

    def test_unlimited_acquire_is_immediate(self):
        t = cloud_asr._ProviderThrottle()
        t.configure(qps=0, cooldown=20)
        start = time.monotonic()
        for _ in range(20):
            t.acquire()
        assert time.monotonic() - start < 0.2
        assert t.snapshot()['in_flight'] == 20

    def test_snapshot_counts_success_and_failure(self):
        t = cloud_asr._ProviderThrottle()
        t.configure()
        t.acquire()
        t.note_result(200)
        t.acquire()
        t.note_result(500)
        t.acquire()
        t.note_result(None)
        snap = t.snapshot()
        assert snap['success'] == 1 and snap['failures'] == 2
        assert snap['in_flight'] == 0

    def test_throttle_is_shared_per_provider(self):
        a = cloud_asr._throttle('mimo')
        b = cloud_asr._throttle('mimo')
        c = cloud_asr._throttle('xingchen')
        assert a is b and a is not c

    def test_reconfigure_does_not_refill_tokens(self):
        """复查修正：transcribe_file 每片都 configure，若每次补令牌则 QPS 限流被绕过。"""
        t = cloud_asr._ProviderThrottle()
        t.configure(qps=1, cooldown=0)
        t.acquire()  # 用掉首次预置的唯一令牌
        t.configure(qps=1, cooldown=0)
        assert t._tokens < 0.5  # 没有被重新补成 1

    def test_token_bucket_actually_limits_rate(self):
        """真实限速：qps=4 时 5 次请求至少要 ~1s（第 1 个免费，其余各等 0.25s）。"""
        t = cloud_asr._ProviderThrottle()
        t.configure(qps=4, cooldown=0)
        start = time.monotonic()
        for _ in range(5):
            t.acquire()
        assert time.monotonic() - start >= 0.8

    def test_peak_in_flight_never_exceeds_limit(self):
        """8 个线程抢 4 个许可（模拟两个任务各 4 路），在飞峰值不得超 4。"""
        t = cloud_asr._ProviderThrottle()
        t.configure(qps=0, cooldown=0, max_in_flight=4)

        def work(_):
            t.acquire()
            time.sleep(0.03)
            t.note_result(200)

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(work, range(8)))
        assert t.snapshot()['peak_in_flight'] == 4
        assert t.snapshot()['in_flight'] == 0

    def test_max_in_flight_blocks_across_tasks(self):
        """跨任务总闸：两个任务各起线程池时，打同一 provider 的在飞数仍受配置约束。"""
        t = cloud_asr._ProviderThrottle()
        t.configure(qps=0, cooldown=0, max_in_flight=1)
        t.acquire()  # 占满唯一空位
        ev = threading.Event()
        threading.Timer(0.1, ev.set).start()
        start = time.monotonic()
        with pytest.raises(TranscriptionCancelledError):
            t.acquire(ev)  # 必须阻塞，直到被取消
        assert time.monotonic() - start < 2
        assert t.snapshot()['peak_in_flight'] == 1


class TestTranscribeFileThrottleIntegration:
    def test_429_enters_cooldown_and_counts(self, asr_enabled, monkeypatch):
        monkeypatch.setattr(cloud_asr, '_do_request',
                            lambda cfg, p, t: _resp(429, 'Too many requests'))
        with pytest.raises(CloudASRUnavailableError, match='429'):
            transcribe_file('a.mp3', provider='mimo', max_retries=1)
        snap = cloud_asr.throttle_snapshot('mimo')
        assert snap['rate_limited'] == 1
        assert snap['cooldown_remaining'] > 0
        # 付费档默认 4 路，且是跨任务共享的在飞总闸
        assert snap['max_in_flight'] == 4

    def test_max_retries_from_provider_config(self, asr_enabled, monkeypatch, no_sleep):
        calls = []

        def fake(cfg, p, t):
            calls.append(1)
            return _resp(500, 'server error')

        cfg = {'enabled': True, 'endpoint': 'x', 'api_key': 'k', 'model': 'm',
               'api': 'chat', 'name': 'mimo', 'engine': 'cloud', 'concurrency': 4,
               'timeout': 60, 'rate_limit_qps': None, 'cooldown_seconds': None,
               'max_retries': 2}
        monkeypatch.setattr(cloud_asr, '_provider_cfg', lambda p='mimo': dict(cfg))
        monkeypatch.setattr(cloud_asr, '_do_request', fake)
        with pytest.raises(CloudASRUnavailableError):
            transcribe_file('a.mp3', provider='mimo')
        assert len(calls) == 2  # 用 provider 配置的 2 次，不是全局默认 3

    def test_backoff_has_jitter_and_caps(self):
        base = cloud_asr._backoff_delay(0)
        assert 1.0 <= base <= 1.25
        capped = cloud_asr._backoff_delay(10)
        assert capped <= cloud_asr._BACKOFF_CAP * 1.25
        assert cloud_asr._backoff_delay(0, 30) == 30


# ============ plan_cuts ============

class TestPlanCuts:
    def test_zero_duration(self):
        assert plan_cuts(0, [1, 2]) == []

    def test_short_audio_single_chunk(self):
        # 25s 且无静音 → 只有收尾切点
        assert plan_cuts(25.0, []) == [25.0]

    def test_normal_silences(self):
        # 100s，静音中点 10.3/25.25 → 最后一段 74.75s 超上限强制等分成 3 段
        cuts = plan_cuts(100.0, [10.3, 25.25])
        assert cuts[0] == pytest.approx(10.3)
        assert cuts[1] == pytest.approx(25.25)
        # 强制等分：ceil(74.75/30)=3 → 两个内部切点 + 收尾（切点保留 3 位小数）
        assert cuts[2] == pytest.approx(25.25 + 74.75 / 3, abs=0.01)
        assert cuts[3] == pytest.approx(25.25 + 74.75 * 2 / 3, abs=0.01)
        assert cuts[-1] == pytest.approx(100.0)
        # 所有相邻切点间距 ≥ 3 且 ≤ 30
        prev = 0.0
        for c in cuts:
            assert c - prev <= 30.0 + 1e-6
            assert c > prev  # 单调递增
            prev = c

    def test_close_silences_merged(self):
        # 相距 < _SEG_MIN（默认 8s）的切点只保留第一个
        cuts = plan_cuts(30.0, [10.0, 11.0, 12.0])
        assert 11.0 not in cuts and 12.0 not in cuts
        assert 10.0 in cuts

    def test_seg_min_merged_into_fewer_chunks(self):
        # 2026-10-21：下限从 3s 提到 8s —— 正常换气不再切出 3~5s 碎片
        cuts = plan_cuts(60.0, [6.0, 14.0, 22.0])
        assert 6.0 not in cuts          # 距开头 6s < 8s，丢弃
        assert 14.0 in cuts             # 距 0 有 14s，保留
        assert cuts[0] == pytest.approx(14.0)
        assert all(b - a >= 8.0 - 1e-6 for a, b in zip([0.0] + cuts[:-1], cuts))

    def test_no_silence_long_audio_forced_equal_split(self):
        cuts = plan_cuts(90.0, [])
        # ceil(90/30)=3 段 → 切点 30/60/90
        assert cuts == pytest.approx([30.0, 60.0, 90.0])

    def test_cut_points_inside_duration(self):
        # 越界候选（-5/60）被丢弃；末尾切点按设计 = 总时长
        cuts = plan_cuts(50.0, [-5.0, 25.0, 60.0])
        assert all(0 < c <= 50 for c in cuts)
        assert cuts[-1] == 50.0
        assert 25.0 in cuts
        assert -5.0 not in cuts and 60.0 not in cuts

    def test_leading_silence_near_start_skipped(self):
        # 距开头 < _SEG_MIN 的切点丢弃
        cuts = plan_cuts(20.0, [2.0, 15.0])
        assert 2.0 not in cuts
        assert 15.0 in cuts


# ============ strip_rich_tags ============

class TestStripRichTags:
    def test_plain_text_untouched(self):
        assert strip_rich_tags('你好世界') == '你好世界'

    def test_tags_removed(self):
        raw = '<|HAPPY|>你好啊！<|LAUGHTER|>今天真开心<|BGM|>'
        assert strip_rich_tags(raw) == '你好啊！ 今天真开心'

    def test_empty_and_none(self):
        assert strip_rich_tags('') == ''
        assert strip_rich_tags(None) == ''

    def test_whitespace_normalized(self):
        assert strip_rich_tags('a\n\n b   c') == 'a b c'


# ============ cloud_asr_configured ============

class TestConfigured:
    def test_not_configured_by_default(self, monkeypatch):
        monkeypatch.setattr('config.ASR_CLOUD_ENABLED', False, raising=False)
        monkeypatch.setattr('config.ASR_CLOUD_API_KEY', '', raising=False)
        assert cloud_asr_configured() is False

    def test_configured(self, asr_enabled):
        assert cloud_asr_configured() is True

    def test_enabled_but_no_key(self, monkeypatch):
        monkeypatch.setattr('config.ASR_CLOUD_ENABLED', True, raising=False)
        monkeypatch.setattr('config.ASR_CLOUD_API_KEY', '', raising=False)
        assert cloud_asr_configured() is False


# ============ preferred_provider（一次性调用的槽位选择单点） ============

class TestPreferredProvider:
    """自动路径（抽查等）的 provider 选择：**只挑免费槽位**。

    不变量：付费档只能由用户显式选择触发，自动路径永不回退到付费档
    （历史泄漏：抽查漏传 provider → 默认 mimo 付费档，付费额度被静默消耗）。
    """

    def test_free_slot_first(self, monkeypatch):
        monkeypatch.setattr(cloud_asr, 'cloud_asr_configured', lambda key: True)
        assert preferred_provider() == 'xingchen'

    def test_none_when_free_unavailable(self, monkeypatch):
        """免费档缺密钥/停用 → 返回 None（调用方回退本地 Whisper），**绝不落到付费档**。"""
        monkeypatch.setattr(cloud_asr, 'cloud_asr_configured', lambda key: key == 'mimo')
        assert preferred_provider() is None

    def test_none_when_nothing_configured(self, monkeypatch):
        monkeypatch.setattr(cloud_asr, 'cloud_asr_configured', lambda key: False)
        assert preferred_provider() is None

    def test_none_when_slots_empty(self, monkeypatch):
        monkeypatch.setattr('db.asr_repo.get_provider_for_engine', lambda engine: None)
        assert preferred_provider() is None

    def test_free_only_never_paid_slot(self, monkeypatch):
        """即使付费槽位可用，只要免费档不可用就必须返回 None（不得回退付费档）。"""
        monkeypatch.setattr('db.asr_repo.get_provider_for_engine',
                            lambda engine: {'cloud': 'paid-key', 'cloud_free': None}.get(engine))
        assert preferred_provider() is None


class TestLanguageAwareProvider:
    """显式英文 → 免费槽位切 Groq（Whisper 系英文/多语种强）；其余一律按槽位顺序。"""

    def test_english_prefers_groq(self, monkeypatch):
        # 本模块 autouse 把 DB 层屏蔽了（config-only 语义），语种规则依赖 DB 行，这里显式给一行
        monkeypatch.setattr('db.asr_repo.get_provider',
                            lambda k: {'key': k, 'enabled': 1, 'engine': 'cloud_free'})
        monkeypatch.setattr(cloud_asr, 'cloud_asr_configured', lambda key: True)
        assert cloud_asr.provider_for_engine('cloud_free', language='en') == 'groq'
        assert preferred_provider('en') == 'groq'

    def test_chinese_keeps_slot_order(self, monkeypatch):
        monkeypatch.setattr(cloud_asr, 'cloud_asr_configured', lambda key: True)
        assert cloud_asr.provider_for_engine('cloud_free', language='zh') == 'xingchen'
        assert cloud_asr.provider_for_engine('cloud_free') == 'xingchen'

    def test_english_falls_back_when_groq_unconfigured(self, monkeypatch):
        """没填 Key 的 Groq 不能被语种规则选中（否则整条免费链变成不可用）。"""
        monkeypatch.setattr(cloud_asr, 'cloud_asr_configured', lambda key: key != 'groq')
        assert cloud_asr.provider_for_engine('cloud_free', language='en') == 'xingchen'

    def test_english_falls_back_when_groq_disabled(self, monkeypatch):
        monkeypatch.setattr('db.asr_repo.get_provider',
                            lambda k: {'key': k, 'enabled': 0, 'engine': 'cloud_free'})
        monkeypatch.setattr('db.asr_repo.get_provider_for_engine', lambda engine: 'xingchen')
        monkeypatch.setattr(cloud_asr, 'cloud_asr_configured', lambda key: True)
        assert cloud_asr.provider_for_engine('cloud_free', language='en') == 'xingchen'

    def test_english_never_diverts_paid_slot(self, monkeypatch):
        """语种规则只作用于免费槽位：付费槽位仍按 sort_order，绝不被改道。"""
        monkeypatch.setattr('db.asr_repo.get_provider_for_engine', lambda engine: 'mimo')
        monkeypatch.setattr(cloud_asr, 'cloud_asr_configured', lambda key: True)
        assert cloud_asr.provider_for_engine('cloud', language='en') == 'mimo'


# ============ transcribe_file（mock _do_request，MiMo chat 响应形态） ============

def _resp(status, text='', json_body=None):
    r = MagicMock()
    r.status_code = status
    r.text = text
    if json_body is not None:
        r.json = lambda: json_body
    return r


def _mimo_body(content):
    """MiMo chat/completions 响应形态。"""
    return {'choices': [{'message': {'role': 'assistant', 'content': content}}]}


class TestNoPaidDefault:
    """不变量回归锁：**未显式指定 provider 的自动路径永不落到付费档**。

    历史泄漏：B站字幕抽查漏传 provider → 落到 `transcribe_file` 旧默认 `'mimo'`
    （付费档），每个任务静默消耗付费额度（2026-09-15）。
    """

    def test_without_provider_uses_free_slot(self, monkeypatch):
        seen = []

        def fake_cfg(provider='mimo'):
            return {'enabled': True, 'endpoint': 'https://free.example/v1', 'api_key': 'k',
                    'model': 'm', 'api': 'multipart', 'name': provider}

        monkeypatch.setattr(cloud_asr, '_provider_cfg', fake_cfg)
        monkeypatch.setattr(cloud_asr, 'preferred_provider', lambda language=None: 'free-x')
        monkeypatch.setattr(cloud_asr, '_do_request',
                            lambda cfg, p, t: (seen.append(cfg['api']),
                                               _resp(200, json_body={'text': '免费结果'}))[1])
        assert transcribe_file('a.mp3') == '免费结果'
        assert seen == ['multipart']  # 未指定 provider → 走免费档，而非 mimo(chat)

    def test_without_provider_and_no_free_raises_not_paid(self, monkeypatch):
        """免费档不可用 → 立即抛可行动 ConfigError，**一次付费调用都不许发**。"""
        calls = []
        monkeypatch.setattr(cloud_asr, 'preferred_provider', lambda language=None: None)
        monkeypatch.setattr(cloud_asr, '_do_request', lambda cfg, p, t: calls.append(p))
        with pytest.raises(CloudASRConfigError, match='免费档不可用'):
            transcribe_file('a.mp3')
        assert calls == []

    def test_audio_cloud_without_provider_and_no_free_raises(self, monkeypatch):
        monkeypatch.setattr(cloud_asr, 'preferred_provider', lambda language=None: None)
        with pytest.raises(CloudASRConfigError, match='免费档不可用'):
            transcribe_audio_cloud('a.mp3')


class TestTranscribeFile:
    def test_not_configured_raises_config_error(self, monkeypatch):
        monkeypatch.setattr('config.ASR_CLOUD_ENABLED', False, raising=False)
        monkeypatch.setattr('config.ASR_CLOUD_API_KEY', '', raising=False)
        with pytest.raises(CloudASRConfigError, match='未配置'):
            transcribe_file('whatever.mp3', provider='mimo')

    def test_success(self, asr_enabled, monkeypatch):
        called = []
        monkeypatch.setattr(cloud_asr, '_do_request',
                            lambda cfg, p, t: (called.append(p), _resp(200, json_body=_mimo_body(' 识别结果 ')))[1])
        assert transcribe_file('a.mp3', provider='mimo') == '识别结果'
        assert called == ['a.mp3']

    def test_extract_text_handles_empty_choices(self):
        """choices 空数组/缺字段必须安全返回空串（防越界，同 MaaS usage chunk 教训）。

        参数是**请求姿势**（chat/multipart）而非 provider 名——自定义 provider 才不会错分支。
        """
        assert cloud_asr._extract_asr_text('chat', {}) == ''
        assert cloud_asr._extract_asr_text('chat', {'choices': []}) == ''
        assert cloud_asr._extract_asr_text('chat', {'choices': None}) == ''
        assert cloud_asr._extract_asr_text('chat', {'choices': [{'message': {}}]}) == ''
        assert cloud_asr._extract_asr_text('chat', _mimo_body('内容')) == '内容'
        # multipart（OpenAI /audio/transcriptions）响应形态：{'text': ...}
        assert cloud_asr._extract_asr_text('multipart', {'text': '识别内容'}) == '识别内容'
        assert cloud_asr._extract_asr_text('multipart', {}) == ''
        # 未知姿势按 chat 处理（宽松兜底，不抛错）
        assert cloud_asr._extract_asr_text('unknown', _mimo_body('内容')) == '内容'

    def test_xingchen_provider_multipart_parse(self, asr_enabled, monkeypatch):
        """免费档 xingchen（multipart）走 {'text': ...} 解析，模型为 XingChenASR。"""
        monkeypatch.setattr(cloud_asr, '_do_request',
                            lambda cfg, p, t: _resp(200, json_body={'text': '免费档结果'}))
        assert transcribe_file('a.mp3', provider='xingchen') == '免费档结果'

    def test_xingchen_provider_default_model(self, monkeypatch):
        import config as _config
        for attr in ('ASR_FREE_ENABLED', 'ASR_FREE_ENDPOINT', 'ASR_FREE_API_KEY', 'ASR_FREE_MODEL'):
            if hasattr(_config, attr):
                monkeypatch.delattr(_config, attr, raising=False)
        cfg = cloud_asr._provider_cfg('xingchen')
        assert cfg['api'] == 'multipart'
        assert 'XingChenASR-V3.2-Ultra' in cfg['model']
        assert 'siliconflow' in cfg['endpoint']
        # 未配密钥 = 未配置
        assert cloud_asr.cloud_asr_configured('xingchen') is False

    def test_rich_tags_stripped(self, asr_enabled, monkeypatch):
        monkeypatch.setattr(cloud_asr, '_do_request',
                            lambda cfg, p, t: _resp(200, json_body=_mimo_body('<|HAPPY|>开心<|BGM|>')))
        assert transcribe_file('a.mp3', provider='mimo') == '开心'

    def test_401_no_retry(self, asr_enabled, monkeypatch):
        calls = []
        def fake(cfg, p, t):
            calls.append(1)
            return _resp(401, 'Invalid token')
        monkeypatch.setattr(cloud_asr, '_do_request', fake)
        with pytest.raises(CloudASRConfigError, match='密钥'):
            transcribe_file('a.mp3', provider='mimo')
        assert len(calls) == 1  # 配置类错误不重试

    def test_404_model_hint(self, asr_enabled, monkeypatch):
        monkeypatch.setattr(cloud_asr, '_do_request',
                            lambda cfg, p, t: _resp(404, 'not found'))
        with pytest.raises(CloudASRConfigError, match='模型不存在'):
            transcribe_file('a.mp3')

    def test_400_retried_then_unavailable(self, asr_enabled, monkeypatch, no_sleep):
        """400（可能是单片内容问题）走重试，耗尽后 Unavailable（交给本地补录），不判配置错误。"""
        monkeypatch.setattr(cloud_asr, '_do_request',
                            lambda cfg, p, t: _resp(400, json_body={'message': 'bad request'}))
        with pytest.raises(CloudASRUnavailableError, match='400'):
            transcribe_file('a.mp3', max_retries=2)

    def test_400_billing_like_message_is_config_error_no_retry(self, asr_enabled, monkeypatch):
        """额度/计费类 400 必须立即失败：模力方舟无免费额度时返回
        `{"error":{"code":"400","message":"无可用代金券…"}}`，重试 2 轮 + 补录纯属白等。"""
        calls = []

        def fake(cfg, p, t):
            calls.append(p)
            # 判定看的是真实响应体文本（生产环境 httpx 会给 .text），这里必须给 text
            return _resp(400, '{"error":{"code":"400","message":"无可用代金券，请确认代金券是否已过期"}}')

        monkeypatch.setattr(cloud_asr, '_do_request', fake)
        with pytest.raises(CloudASRConfigError, match='额度'):
            transcribe_file('a.mp3')
        assert calls == ['a.mp3']  # 只发一次，无重试

    def test_400_plain_message_still_retried(self, asr_enabled, monkeypatch, no_sleep):
        """非计费的 400（单片内容问题）仍走重试→Unavailable，不能被上面那条误伤。"""
        monkeypatch.setattr(cloud_asr, '_do_request',
                            lambda cfg, p, t: _resp(400, json_body={'message': 'invalid audio'}))
        with pytest.raises(CloudASRUnavailableError, match='400'):
            transcribe_file('a.mp3', max_retries=2)

    def test_402_balance_is_config_error_no_retry(self, asr_enabled, monkeypatch):
        """402 余额不足是计费类错误：立即抛 ConfigError，不做 3 次无意义重试
        （当日实测付费档欠费时，每个任务白等 3 次退避 ≈11s）。"""
        calls = []

        def fake(cfg, p, t):
            calls.append(p)
            return _resp(402, json_body={'error': {'code': '402',
                                                   'message': 'Insufficient account balance'}})

        monkeypatch.setattr(cloud_asr, '_do_request', fake)
        with pytest.raises(CloudASRConfigError, match='余额不足'):
            transcribe_file('a.mp3')
        assert calls == ['a.mp3']  # 只发一次请求，无重试

    def test_429_then_success(self, asr_enabled, monkeypatch, no_sleep):
        responses = [_resp(429, 'rate limited'), _resp(429, 'rate limited'),
                     _resp(200, json_body=_mimo_body('ok'))]
        monkeypatch.setattr(cloud_asr, '_do_request', lambda cfg, p, t: responses.pop(0))
        assert transcribe_file('a.mp3', provider='mimo') == 'ok'

    def test_retries_exhausted(self, asr_enabled, monkeypatch, no_sleep):
        monkeypatch.setattr(cloud_asr, '_do_request',
                            lambda cfg, p, t: _resp(503, 'overloaded'))
        with pytest.raises(CloudASRUnavailableError, match='503'):
            transcribe_file('a.mp3', max_retries=3)

    def test_network_error_retry_then_fail(self, asr_enabled, monkeypatch, no_sleep):
        def fake(cfg, p, t):
            raise httpx.ConnectError('boom')
        monkeypatch.setattr(cloud_asr, '_do_request', fake)
        with pytest.raises(CloudASRUnavailableError, match='ConnectError'):
            transcribe_file('a.mp3')

    def test_bad_json_body(self, asr_enabled, monkeypatch):
        r = _resp(200, 'not json at all')
        r.json = lambda: (_ for _ in ()).throw(ValueError('bad json'))
        monkeypatch.setattr(cloud_asr, '_do_request', lambda cfg, p, t: r)
        with pytest.raises(CloudASRUnavailableError):
            transcribe_file('a.mp3')


# ============ export_chunks（真实 ffmpeg，毫秒级） ============

class TestExportChunksReal:
    """冒烟实测教训：收尾切点传给 segment_times 会在 EOF 前多切微型尾片（4 vs 3）。
    修复后只传内部切点；分片实测时长（-segment_list）随结果一并返回，供时间轴对账。"""

    @pytest.fixture
    def sine_wav(self, tmp_path):
        """ffmpeg 生成 3 秒 440Hz 正弦波（恰好略长于探测时长，模拟毫秒级偏差场景）"""
        wav = tmp_path / 'sine.wav'
        subprocess.run(
            [cloud_asr._ffmpeg_bin(), '-y', '-v', 'error',
             '-f', 'lavfi', '-i', 'sine=frequency=440:duration=3.0',
             '-ac', '1', '-ar', '16000', str(wav)],
            check=True, capture_output=True, timeout=30,
        )
        return str(wav)

    def test_trailing_cut_not_passed_to_segment_times(self, sine_wav, tmp_path):
        # cuts 含收尾切点 3.0：只应按内部切点 1.5 切，产出 2 片而非 3 片
        chunks, durations = cloud_asr.export_chunks(sine_wav, [1.5, 3.0])
        assert len(chunks) == 2
        for c in chunks:
            assert Path(c).stat().st_size > 0
        # 实测时长与计划一致（1.5 + 1.5 ≈ 3s，容差毫秒级帧对齐）
        assert durations is not None and len(durations) == 2
        assert sum(durations) == pytest.approx(3.0, abs=0.1)

    def test_single_chunk_direct_transcode(self, sine_wav, tmp_path):
        # 无内部切点（cuts 只有收尾）→ 整段 1 片；无 segment_list，durations=None
        chunks, durations = cloud_asr.export_chunks(sine_wav, [3.0])
        assert len(chunks) == 1
        assert durations is None
        assert Path(chunks[0]).stat().st_size > 0
        assert Path(chunks[0]).name.endswith('_cloud_000.mp3')

    def test_chunks_are_mp3_16k_mono(self, sine_wav, tmp_path):
        chunks, _ = cloud_asr.export_chunks(sine_wav, [1.0, 2.0, 3.0])
        assert len(chunks) == 3
        # 分片后缀可被 ffprobe 识别为 mp3（16k 单声道 48kbps）
        # which('ffmpeg') 可能返回大写的 ffmpeg.EXE，后缀替换要大小写不敏感
        ffprobe = shutil.which('ffprobe') or str(
            Path(cloud_asr._ffmpeg_bin()).with_name('ffprobe.exe'))
        r = subprocess.run(
            [ffprobe,
             '-v', 'quiet', '-show_entries', 'stream=codec_name,sample_rate,channels',
             '-of', 'csv=p=0', chunks[0]],
            capture_output=True, text=True, timeout=15,
        )
        assert 'mp3,16000,1' in r.stdout, f'ffprobe 输出异常: rc={r.returncode} stderr={r.stderr[:200]}'

    def test_bracketed_media_name_still_finds_chunks(self, sine_wav, tmp_path):
        """标题含 [ ] 的媒体名不能被 glob 当字符集（2026-10-17 真机事故）。

        「[拉康研讨班3]第一期13-15节…」138 片全部导出成功，但
        `glob(f'{prefix}_cloud_*.mp3')` 命中 0 个 → 判成"分片为空"，
        云端转录被整体降级成本地 FireRed，残片也清不掉。
        """
        bracketed = tmp_path / '[拉康研讨班3]第一期 测试.wav'
        shutil.copyfile(sine_wav, bracketed)
        chunks, durations = cloud_asr.export_chunks(str(bracketed), [1.5, 3.0])
        assert len(chunks) == 2
        for c in chunks:
            assert Path(c).exists() and Path(c).stat().st_size > 0
        assert durations is not None and len(durations) == 2

    def test_lookalike_chunk_names_not_deleted(self, sine_wav, tmp_path):
        """残留清理只认 `{prefix}_cloud_{数字}.mp3`，不能只按前缀误删别的文件。"""
        decoy = tmp_path / 'sine_cloud_notes.mp3'
        decoy.write_bytes(b'decoy')
        chunks, _ = cloud_asr.export_chunks(sine_wav, [1.5, 3.0])
        assert len(chunks) == 2
        assert decoy.exists(), '只按前缀匹配会误删同前缀的无关文件'

    def test_stale_chunks_cleaned_before_export(self, sine_wav, tmp_path):
        # 上次转录残留的高编号分片（本次不会重写）不混入新导出结果
        stale = tmp_path / 'sine_cloud_009.mp3'
        stale.write_bytes(b'stale')
        chunks, durations = cloud_asr.export_chunks(sine_wav, [1.5, 3.0])
        assert len(chunks) == 2
        assert not stale.exists()
        assert 'sine_cloud_009.mp3' not in [Path(c).name for c in chunks]
        assert durations is not None and len(durations) == 2


# ============ transcribe_audio_cloud（编排，全 mock） ============

@pytest.fixture
def fake_audio(tmp_path):
    p = tmp_path / 'fake_audio.wav'
    p.write_bytes(b'\x00' * 16)
    return str(p)


def _setup_orchestration(monkeypatch, tmp_path, duration=100.0, texts=None, silences=None):
    """mock 探测/导出/上传，返回 (chunk_paths, transcribe_calls)。"""
    silences = silences if silences is not None else [(10.0, 10.6), (25.0, 25.5)]
    texts = texts if texts is not None else ['文本一', '文本二', '文本三', '文本四', '文本五']

    monkeypatch.setattr(cloud_asr, '_get_audio_duration_seconds', lambda p: duration)
    monkeypatch.setattr(cloud_asr, 'detect_silences', lambda p, d: silences)

    cuts = plan_cuts(duration, [(s + e) / 2 for s, e in silences])
    n = len(cuts)
    chunk_paths = []
    for i in range(n):
        cp = tmp_path / f'fake_audio_cloud_{i:03d}.mp3'
        cp.write_bytes(b'\x00' * 8)
        chunk_paths.append(str(cp))
    monkeypatch.setattr(cloud_asr, 'export_chunks', lambda ap, c, pc=None: (list(chunk_paths), None))

    calls = []
    def fake_transcribe(path, **kwargs):
        calls.append(path)
        return texts[len(calls) - 1] if len(calls) <= len(texts) else '溢出'
    monkeypatch.setattr(cloud_asr, 'transcribe_file', fake_transcribe)
    return chunk_paths, calls


class TestTranscribeAudioCloud:
    @staticmethod
    def _disable_rescue(monkeypatch):
        """禁用补录路径（编排测试不触碰真实本地模型/免费云端）。"""
        import services.local_asr as la
        monkeypatch.setattr(la, 'firered_model_ready', lambda: False)
        monkeypatch.setattr(
            'services.transcriber.transcribe_audio_sample',
            lambda *a, **kw: (_ for _ in ()).throw(Exception('rescue disabled')))
        monkeypatch.setattr(cloud_asr, 'cloud_asr_configured',
                            lambda provider='mimo': provider != 'xingchen')

    def test_full_flow_srt_txt(self, monkeypatch, tmp_path, fake_audio):
        chunk_paths, calls = _setup_orchestration(monkeypatch, tmp_path)
        progress = []
        srt, txt, seg_count = transcribe_audio_cloud(
            fake_audio, provider='mimo',
            progress_callback=lambda pct, msg: progress.append((pct, msg)))

        assert Path(srt).exists() and Path(txt).exists()
        assert seg_count == len(calls)
        srt_text = Path(srt).read_text(encoding='utf-8')
        txt_text = Path(txt).read_text(encoding='utf-8')
        # SRT 结构：序号 + 时间轴 + 文本；时间轴必须单调（并发完成顺序不定）
        assert '1\n00:00:00,000 --> ' in srt_text
        assert '文本一' in srt_text and '文本五' in srt_text
        assert '[00:00 - ' in txt_text and '文本一' in txt_text
        # 进度：开头/结尾都有推送
        assert progress[0][0] == 2
        assert progress[-1][0] == 100
        # 临时分片已清理
        for cp in chunk_paths:
            assert not Path(cp).exists()

    def test_srt_timeline_monotonic_even_with_reversed_completion(self, monkeypatch, tmp_path, fake_audio):
        """并发乱序完成（倒序返回）时 SRT 时间轴仍单调递增。"""
        monkeypatch.setattr(cloud_asr, '_effective_concurrency', lambda provider=None: 1)
        _, calls = _setup_orchestration(monkeypatch, tmp_path)

        texts = ['文本一', '文本二', '文本三', '文本四', '文本五']
        state = {'n': 0}

        def reversed_transcribe(path, **kw):
            # 与提交顺序无关，永远返回队尾文本 → 强制乱序完成效果
            idx = len(texts) - 1 - (state['n'] % len(texts))
            state['n'] += 1
            return texts[idx]

        monkeypatch.setattr(cloud_asr, 'transcribe_file', reversed_transcribe)
        srt, txt, seg_count = transcribe_audio_cloud(fake_audio, provider='mimo')
        assert seg_count == 5
        lines = [line for line in Path(srt).read_text(encoding='utf-8').splitlines()
                 if '-->' in line]
        starts = [line.split(' --> ')[0] for line in lines]
        assert starts == sorted(starts)

    def test_empty_chunk_dropped(self, monkeypatch, tmp_path, fake_audio):
        """★ 2026-10-06 起空文本片不再静默丢弃：按失败进补录链；补录无收获时
        该段成为**有告警**的空洞，其余 4 段照常。"""
        texts = ['文本一', '', '文本三', '文本四', '文本五']
        _setup_orchestration(monkeypatch, tmp_path, texts=texts)
        monkeypatch.setattr(cloud_asr, '_rescue_failed_chunks',
                            lambda chunks, *a, **k: ('无可用补录引擎', []))
        srt, txt, seg_count = transcribe_audio_cloud(fake_audio, provider='mimo')
        assert seg_count == 4
        assert '文本一' in Path(srt).read_text(encoding='utf-8')

    def test_empty_chunk_rescued_by_backup(self, monkeypatch, tmp_path, fake_audio):
        """空文本片必须进补录链：备用引擎接得住 → 5 段完整，不再是 4 段 + 无声洞。"""
        texts = ['文本一', '', '文本三', '文本四', '文本五']
        _setup_orchestration(monkeypatch, tmp_path, texts=texts)

        def fake_rescue(chunks, *a, **k):
            assert len(chunks) == 1, '只有那片空文本应进补录'
            return ('XingChen', [(chunks[0][1], chunks[0][2], '补录文本')])

        monkeypatch.setattr(cloud_asr, '_rescue_failed_chunks', fake_rescue)
        srt, txt, seg_count = transcribe_audio_cloud(fake_audio, provider='mimo')
        assert seg_count == 5
        assert '补录文本' in Path(srt).read_text(encoding='utf-8')

    def test_all_empty_returns_zero_segments(self, monkeypatch, tmp_path, fake_audio):
        """全部空文本 + 补录无收获 → 全部按失败 → 抛 Unavailable 整体回退本地 Whisper
        （2026-10-06 起不再把空片段静默当成功写空 SRT）。"""
        _setup_orchestration(monkeypatch, tmp_path, texts=[''] * 5)
        monkeypatch.setattr(cloud_asr, '_rescue_failed_chunks',
                            lambda chunks, *a, **k: ('无可用补录引擎', []))
        with pytest.raises(cloud_asr.CloudASRUnavailableError, match='全部分片失败'):
            transcribe_audio_cloud(fake_audio, provider='mimo')

    def test_cancel_between_chunks(self, monkeypatch, tmp_path, fake_audio):
        chunk_paths, _ = _setup_orchestration(monkeypatch, tmp_path)
        monkeypatch.setattr(cloud_asr, '_effective_concurrency', lambda provider=None: 1)
        # 串行 + 每片 10ms 真实延迟：取消发生在中途而非全部跑完
        def slow_transcribe(path, **kw):
            time.sleep(0.01)
            return '文本'
        monkeypatch.setattr(cloud_asr, 'transcribe_file', slow_transcribe)
        cancel = MagicMock(side_effect=[False, True])
        with pytest.raises(TranscriptionCancelledError):
            transcribe_audio_cloud(fake_audio, provider='mimo', cancel_check=cancel)
        # 取消也要清理分片
        for cp in chunk_paths:
            assert not Path(cp).exists()

    def test_cloud_failure_propagates_for_fallback(self, monkeypatch, tmp_path, fake_audio):
        chunk_paths, _ = _setup_orchestration(monkeypatch, tmp_path)
        monkeypatch.setattr(cloud_asr, 'transcribe_file',
                            lambda p, **kw: (_ for _ in ()).throw(CloudASRConfigError('云端 ASR 401: 密钥无效')))
        with pytest.raises(CloudASRConfigError, match='401'):
            transcribe_audio_cloud(fake_audio, provider='mimo')
        for cp in chunk_paths:
            assert not Path(cp).exists()

    def test_timeline_from_actual_chunk_durations(self, monkeypatch, tmp_path, fake_audio):
        """时间轴按 ffmpeg 实测分片时长累计（而非计划切点），根治 4vs3 类偏差。"""
        monkeypatch.setattr(cloud_asr, '_get_audio_duration_seconds', lambda p: 100.0)
        monkeypatch.setattr(cloud_asr, 'detect_silences', lambda p, d: [])
        monkeypatch.setattr(cloud_asr, '_effective_concurrency', lambda provider=None: 1)
        chunks = []
        for name in ['fake_audio_cloud_000.mp3', 'fake_audio_cloud_001.mp3']:
            cp = tmp_path / name
            cp.write_bytes(b'\x00' * 8)
            chunks.append(str(cp))
        # 探测 100s，但实际只有 2 片（10s + 90s）——SRT 时间轴必须按实测累计
        monkeypatch.setattr(cloud_asr, 'export_chunks', lambda ap, c, pc=None: (chunks, [10.0, 90.0]))
        texts = iter(['第一段', '第二段'])
        monkeypatch.setattr(cloud_asr, 'transcribe_file', lambda p, **kw: next(texts))
        srt, txt, seg_count = transcribe_audio_cloud(fake_audio, provider='mimo')
        assert seg_count == 2
        lines = Path(srt).read_text(encoding='utf-8').splitlines()
        assert lines[1].startswith('00:00:00,000 --> 00:00:10,000')
        assert lines[5].startswith('00:00:10,000 --> 00:01:40,000')

    def test_single_shard_failure_returns_partial(self, monkeypatch, tmp_path, fake_audio):
        """单片 Unavailable 重试耗尽 → 补录被禁用时跳过该段，其余照常返回部分结果。"""
        _setup_orchestration(monkeypatch, tmp_path)
        self._disable_rescue(monkeypatch)

        def flaky(path, **kw):
            if Path(path).name == 'fake_audio_cloud_002.mp3':
                raise CloudASRUnavailableError('重试耗尽: ReadTimeout')
            return f'OK-{Path(path).name}'
        monkeypatch.setattr(cloud_asr, 'transcribe_file', flaky)
        srt, txt, seg_count = transcribe_audio_cloud(fake_audio, provider='mimo')
        assert seg_count == 4
        srt_text = Path(srt).read_text(encoding='utf-8')
        assert 'OK-fake_audio_cloud_000.mp3' in srt_text
        assert 'OK-fake_audio_cloud_004.mp3' in srt_text
        assert 'OK-fake_audio_cloud_002.mp3' not in srt_text

    def test_failed_shard_rescued_by_firered(self, monkeypatch, tmp_path, fake_audio):
        """分片级递归补救：云端单片失败 → firered 补录恢复，不产出空洞。"""
        _setup_orchestration(monkeypatch, tmp_path)
        import services.local_asr as la
        monkeypatch.setattr(cloud_asr, 'cloud_asr_configured',
                            lambda provider='mimo': provider != 'xingchen')
        monkeypatch.setattr(la, 'firered_model_ready', lambda: True)
        monkeypatch.setattr(la, 'transcribe_chunk_text',
                            lambda p, language=None: '本地补录内容。')

        def flaky(path, **kw):
            if Path(path).name == 'fake_audio_cloud_002.mp3':
                raise CloudASRUnavailableError('重试耗尽: ReadTimeout')
            return f'OK-{Path(path).name}'
        monkeypatch.setattr(cloud_asr, 'transcribe_file', flaky)
        srt, txt, seg_count = transcribe_audio_cloud(fake_audio, provider='mimo')
        assert seg_count == 5  # 4 片云端成功 + 1 片补录
        srt_text = Path(srt).read_text(encoding='utf-8')
        assert '本地补录内容。' in srt_text

    def test_rescue_prefers_free_cloud_when_primary_mimo(self, monkeypatch, tmp_path, fake_audio):
        """mimo 单片 429 失败 → 补录先用免费档 XingChen（换一家避开限流）。"""
        _setup_orchestration(monkeypatch, tmp_path)
        import services.local_asr as la
        monkeypatch.setattr(cloud_asr, 'cloud_asr_configured',
                            lambda provider='mimo': True)
        monkeypatch.setattr(la, 'firered_model_ready', lambda: False)

        def flaky(path, provider='mimo', **kw):
            if provider == 'mimo' and Path(path).name == 'fake_audio_cloud_002.mp3':
                raise CloudASRUnavailableError('重试耗尽: HTTP 429')
            return f'OK-{provider}-{Path(path).name}'
        monkeypatch.setattr(cloud_asr, 'transcribe_file', flaky)
        srt, _txt, seg_count = transcribe_audio_cloud(fake_audio, provider='mimo')
        assert seg_count == 5
        assert 'OK-xingchen-fake_audio_cloud_002.mp3' in Path(srt).read_text(encoding='utf-8')

    def test_rescue_skips_free_cloud_when_primary_is_xingchen(self, monkeypatch, tmp_path, fake_audio):
        """主 provider 就是 xingchen 时，补录不再拿同一家限流接口重试，直接本地。"""
        _setup_orchestration(monkeypatch, tmp_path)
        import services.local_asr as la
        monkeypatch.setattr(cloud_asr, 'cloud_asr_configured',
                            lambda provider='mimo': True)
        monkeypatch.setattr(la, 'firered_model_ready', lambda: False)
        monkeypatch.setattr('services.transcriber.transcribe_audio_sample',
                            lambda *a, **kw: 'Whisper补录内容。')

        calls = []

        def flaky(path, provider='mimo', **kw):
            calls.append((Path(path).name, provider))
            if Path(path).name == 'fake_audio_cloud_002.mp3':
                raise CloudASRUnavailableError('重试耗尽: HTTP 429')
            return f'OK-{Path(path).name}'
        monkeypatch.setattr(cloud_asr, 'transcribe_file', flaky)
        srt, _txt, seg_count = transcribe_audio_cloud(fake_audio, provider='xingchen')
        assert seg_count == 5
        assert 'Whisper补录内容。' in Path(srt).read_text(encoding='utf-8')
        # 失败片只被主 provider 尝试过一次（补录没再调 xingchen）
        assert ('fake_audio_cloud_002.mp3', 'xingchen') in calls
        assert calls.count(('fake_audio_cloud_002.mp3', 'xingchen')) == 1

    def test_rescue_falls_back_to_whisper_when_firered_unavailable(self, monkeypatch, tmp_path, fake_audio):
        """firered 模型未就绪 → 补录走 Whisper base。"""
        _setup_orchestration(monkeypatch, tmp_path)
        import services.local_asr as la
        monkeypatch.setattr(cloud_asr, 'cloud_asr_configured',
                            lambda provider='mimo': provider != 'xingchen')
        monkeypatch.setattr(la, 'firered_model_ready', lambda: False)
        monkeypatch.setattr('services.transcriber.transcribe_audio_sample',
                            lambda *a, **kw: 'Whisper补录内容。')

        def flaky(path, **kw):
            if Path(path).name == 'fake_audio_cloud_002.mp3':
                raise CloudASRUnavailableError('重试耗尽: ReadTimeout')
            return f'OK-{Path(path).name}'
        monkeypatch.setattr(cloud_asr, 'transcribe_file', flaky)
        _srt, _txt, seg_count = transcribe_audio_cloud(fake_audio, provider='mimo')
        assert seg_count == 5
        assert 'Whisper补录内容。' in Path(_srt).read_text(encoding='utf-8')

    def test_rescue_failure_keeps_partial_without_raise(self, monkeypatch, tmp_path, fake_audio):
        """补录也失败 → 该段留空但不抛错（部分结果仍交付，日志可见）。"""
        _setup_orchestration(monkeypatch, tmp_path)
        self._disable_rescue(monkeypatch)

        def flaky(path, **kw):
            if Path(path).name == 'fake_audio_cloud_002.mp3':
                raise CloudASRUnavailableError('重试耗尽: ReadTimeout')
            return f'OK-{Path(path).name}'
        monkeypatch.setattr(cloud_asr, 'transcribe_file', flaky)
        srt, txt, seg_count = transcribe_audio_cloud(fake_audio, provider='mimo')
        assert seg_count == 4

    def test_all_fail_but_rescue_recovers_returns_result(self, monkeypatch, tmp_path, fake_audio):
        """云端全失败但本地补录全部恢复 → 不抛 Unavailable，直接交付补录结果。"""
        _setup_orchestration(monkeypatch, tmp_path)
        import services.local_asr as la
        monkeypatch.setattr(cloud_asr, 'cloud_asr_configured',
                            lambda provider='mimo': provider != 'xingchen')
        monkeypatch.setattr(la, 'firered_model_ready', lambda: True)
        monkeypatch.setattr(la, 'transcribe_chunk_text',
                            lambda p, language=None: '补录。')
        monkeypatch.setattr(
            cloud_asr, 'transcribe_file',
            lambda p, **kw: (_ for _ in ()).throw(CloudASRUnavailableError('HTTP 500')))
        _srt, _txt, seg_count = transcribe_audio_cloud(fake_audio, provider='mimo')
        assert seg_count == 5  # 5 片全部补录恢复

    def test_all_shards_fail_raises_unavailable(self, monkeypatch, tmp_path, fake_audio):
        """全部分片失败（补录被禁用）→ 抛 UnavailableError，由调用方整体回退本地 Whisper。"""
        _setup_orchestration(monkeypatch, tmp_path)
        self._disable_rescue(monkeypatch)
        monkeypatch.setattr(
            cloud_asr, 'transcribe_file',
            lambda p, **kw: (_ for _ in ()).throw(CloudASRUnavailableError('HTTP 500')))
        with pytest.raises(CloudASRUnavailableError, match='全部分片失败'):
            transcribe_audio_cloud(fake_audio, provider='mimo')

    def test_no_duration_raises(self, monkeypatch, tmp_path, fake_audio):
        monkeypatch.setattr(cloud_asr, '_get_audio_duration_seconds', lambda p: None)
        with pytest.raises(CloudASRUnavailableError, match='时长'):
            transcribe_audio_cloud(fake_audio, provider='mimo')

    def test_concurrency_from_config(self, monkeypatch):
        monkeypatch.delenv('ASR_CLOUD_CONCURRENCY', raising=False)
        monkeypatch.setattr('config.ASR_CLOUD_CONCURRENCY', 6, raising=False)
        assert cloud_asr._concurrency() == 6
        monkeypatch.setattr('config.ASR_CLOUD_CONCURRENCY', 99, raising=False)
        assert cloud_asr._concurrency() == 16  # 钳制上限
        monkeypatch.setattr('config.ASR_CLOUD_CONCURRENCY', 0, raising=False)
        assert cloud_asr._concurrency() == 1  # 下限
        monkeypatch.setattr('config.ASR_CLOUD_CONCURRENCY', 'bad', raising=False)
        assert cloud_asr._concurrency() == cloud_asr._DEFAULT_CONCURRENCY


# ============ split_sentences（句级切分，纯函数） ============

class TestSplitSentences:
    def test_chinese_sentences(self):
        assert split_sentences('今天天气很好。我们去公园吧！') == ['今天天气很好。', '我们去公园吧！']

    def test_english_sentences(self):
        assert split_sentences('Hello world. This is a test.') == ['Hello world.', 'This is a test.']

    def test_question_and_exclamation(self):
        assert split_sentences('真的吗？我表示怀疑！那就算了吧。') == [
            '真的吗？', '我表示怀疑！', '那就算了吧。']

    def test_closing_quote_merged_into_previous(self):
        # 句末标点后的引号并入前句，不另起一条
        assert split_sentences('他说：“你好。”然后走了。') == ['他说：“你好。”', '然后走了。']

    def test_decimal_point_not_split(self):
        # 小数点/缩写后的 '.' 后不是空白 → 不算句末
        assert split_sentences('价格是3.5元，很便宜。') == ['价格是3.5元，很便宜。']

    def test_short_fragment_merged(self):
        # 过短碎片（< _SUB_MIN_CHARS）并入前句，避免字幕抖动
        assert split_sentences('嗯。今天我们来讨论这个问题。') == ['嗯。今天我们来讨论这个问题。']

    def test_no_punctuation_single_sentence(self):
        # 无标点 → 整段 1 句（与修复前「一片一条」行为一致）
        assert split_sentences('文本一') == ['文本一']

    def test_long_sentence_hard_split(self):
        long_text = '啊' * 100  # 无任何标点
        parts = split_sentences(long_text)
        assert len(parts) >= 3
        assert all(len(p) <= cloud_asr._SUB_MAX_CHARS for p in parts)
        assert ''.join(parts) == long_text

    def test_hard_split_prefers_secondary_break(self):
        # 超长句里若有逗号，优先在逗号处断，不硬切字符
        text = '前面内容' * 4 + '，' + '后面内容' * 20
        parts = split_sentences(text)
        assert len(parts) >= 2
        assert parts[0].endswith('，')

    def test_newline_boundary(self):
        assert split_sentences('第一行内容\n第二行内容') == ['第一行内容', '第二行内容']

    def test_empty_and_none(self):
        assert split_sentences('') == []
        assert split_sentences('   ') == []
        assert split_sentences(None) == []


# ============ distribute_times（时长按字数比例分配，纯函数） ============

class TestDistributeTimes:
    def test_single_sentence_keeps_full_range(self):
        assert distribute_times(10.0, 20.0, ['一句话']) == [(10.0, 20.0, '一句话')]

    def test_empty_sentences(self):
        assert distribute_times(0.0, 5.0, []) == []

    def test_proportional_split(self):
        # 'aa'(2) + 'bbbb'(4) 共 6 字，跨度 6s → 2s / 4s
        out = distribute_times(0.0, 6.0, ['aa', 'bbbb'])
        assert out == [(0.0, 2.0, 'aa'), (2.0, 6.0, 'bbbb')]

    def test_first_start_and_last_end_aligned(self):
        out = distribute_times(3.5, 13.5, ['一二三', '四五六七八', '九'])
        assert out[0][0] == 3.5
        assert out[-1][1] == 13.5
        # 区间单调不重叠
        for (s0, e0, _), (s1, _e1, _) in zip(out, out[1:]):
            assert e0 == s1
            assert s1 >= s0

    def test_zero_length_sentences_fall_back_to_whole(self):
        # 全是空串（理论不会出现）时按整段返回，不崩溃
        assert distribute_times(0.0, 4.0, ['', '']) == [(0.0, 4.0, '')]


# ============ 编排：句级化后 SRT 条目数 ============

class TestSentenceLevelOutput:
    def test_punctuated_chunk_expands_to_multiple_entries(self, monkeypatch, tmp_path, fake_audio):
        """带标点的分片文本被拆成多条 SRT，而非整片一坨。"""
        texts = ['今天天气很好。我们去公园玩耍吧！非常感谢你啊。'] * 5
        _setup_orchestration(monkeypatch, tmp_path, texts=texts)
        srt, txt, seg_count = transcribe_audio_cloud(fake_audio, provider='mimo')
        lines = [line for line in Path(srt).read_text(encoding='utf-8').splitlines() if '-->' in line]
        # 每片 3 句 × 5 片 = 15 条，远多于分片数
        assert seg_count == 15
        assert len(lines) == 15
        assert '今天天气很好。' in Path(srt).read_text(encoding='utf-8')

    def test_no_punctuation_keeps_one_entry_per_chunk(self, monkeypatch, tmp_path, fake_audio):
        """无标点分片退化行为不变：1 片 = 1 条。"""
        _setup_orchestration(monkeypatch, tmp_path, texts=['文本一', '文本二', '文本三', '文本四', '文本五'])
        srt, txt, seg_count = transcribe_audio_cloud(fake_audio, provider='mimo')
        assert seg_count == 5


# ============ 200 但空文本按失败（2026-10-06 排查，与"空总结当成功"同类） ============
# 旧行为：HTTP 200 + content='' 直接 return ''——分片循环把它按成功计数，
# 该段成为无告警空洞且不触发备用引擎补录。现必须重试后抛 Unavailable 进补录链。
class TestEmptyTextIsFailure:

    def _mock_200(self, payload):
        resp = MagicMock()
        resp.status_code = 200
        resp.text = ''
        resp.json = lambda: payload
        return resp

    def test_chat_api_empty_content_raises_unavailable(self, asr_enabled, no_sleep, monkeypatch):
        calls = []
        resp = self._mock_200({'choices': [{'message': {'content': ''}}]})

        def fake_do_request(cfg, p, t):
            calls.append(1)
            return resp

        monkeypatch.setattr(cloud_asr, '_do_request', fake_do_request)
        with pytest.raises(cloud_asr.CloudASRUnavailableError, match='空文本'):
            transcribe_file('a.mp3', provider='mimo', max_retries=2)
        assert len(calls) == 2, '空文本必须先重试再判失败'

    def test_multipart_empty_text_raises_unavailable(self, asr_enabled, no_sleep, monkeypatch):
        monkeypatch.setattr(
            cloud_asr, '_do_request',
            lambda cfg, p, t: self._mock_200({'text': ''}))
        with pytest.raises(cloud_asr.CloudASRUnavailableError, match='空文本'):
            transcribe_file('a.mp3', provider='xingchen', max_retries=1)

    def test_whitespace_only_text_also_raises(self, asr_enabled, no_sleep, monkeypatch):
        monkeypatch.setattr(
            cloud_asr, '_do_request',
            lambda cfg, p, t: self._mock_200({'choices': [{'message': {'content': '  \n  '}}]}))
        with pytest.raises(cloud_asr.CloudASRUnavailableError, match='空文本'):
            transcribe_file('a.mp3', provider='mimo', max_retries=1)

    def test_nonempty_text_still_succeeds(self, asr_enabled, no_sleep, monkeypatch):
        """反防：正常文本不得被误杀。"""
        monkeypatch.setattr(
            cloud_asr, '_do_request',
            lambda cfg, p, t: self._mock_200({'choices': [{'message': {'content': '正常转写文本'}}]}))
        assert transcribe_file('a.mp3', provider='mimo', max_retries=1) == '正常转写文本'


# ============ B4：分片导出中途失败必须清掉已落盘分片（2026-10-13） ============
# 回归症状：export_chunks 抛错时清理逻辑还没进 transcribe_audio_cloud 的 finally，
# 20MB 左右的 xxx_cloud_NNN.mp3 全留在 job_dir（该目录可经 /api/download/file 对外服务）。

class TestExportChunksCleanupOnFailure:

    @staticmethod
    def _src(tmp_path):
        p = tmp_path / 'broken_audio.wav'
        p.write_bytes(b'\x00' * 16)
        return p

    def test_ffmpeg_timeout_mid_export_removes_written_chunks(self, monkeypatch, tmp_path):
        src = self._src(tmp_path)
        monkeypatch.setattr(cloud_asr, '_EXPORT_WORKERS', 1)  # 串行口径：第 2 片才超时
        calls = {'n': 0}

        def fake_run(cmd, **kw):
            calls['n'] += 1
            if calls['n'] == 1:
                Path(cmd[-1]).write_bytes(b'\x00' * 64)  # 第一片成功落盘
                return subprocess.CompletedProcess(cmd, 0, '', '')
            raise subprocess.TimeoutExpired(cmd, 300)

        monkeypatch.setattr(cloud_asr.subprocess, 'run', fake_run)
        with pytest.raises(subprocess.TimeoutExpired):
            cloud_asr.export_chunks(str(src), [1.0, 2.0, 3.0])
        assert calls['n'] == 2, '未在第二片触发超时'
        assert list(tmp_path.glob('*_cloud_*.mp3')) == [], '导出中断后残留分片未清理'

    def test_ffmpeg_error_mid_export_removes_written_chunks(self, monkeypatch, tmp_path):
        src = self._src(tmp_path)
        monkeypatch.setattr(cloud_asr, '_EXPORT_WORKERS', 1)
        calls = {'n': 0}

        def fake_run(cmd, **kw):
            calls['n'] += 1
            if calls['n'] == 1:
                Path(cmd[-1]).write_bytes(b'\x00' * 64)
                return subprocess.CompletedProcess(cmd, 0, '', '')
            return subprocess.CompletedProcess(cmd, 1, '', 'disk full')

        monkeypatch.setattr(cloud_asr.subprocess, 'run', fake_run)
        with pytest.raises(cloud_asr.CloudASRUnavailableError):
            cloud_asr.export_chunks(str(src), [1.0, 2.0])
        assert list(tmp_path.glob('*_cloud_*.mp3')) == [], '导出失败后残留分片未清理'

    def test_concurrent_export_failure_removes_all_chunks(self, monkeypatch, tmp_path):
        """并发导出（2026-11-03 提速）下任一片失败，也必须清干净已落盘的片。"""
        src = self._src(tmp_path)
        monkeypatch.setattr(cloud_asr, '_EXPORT_WORKERS', 3)

        def fake_run(cmd, **kw):
            out = Path(cmd[-1])
            if out.name.endswith('_001.mp3'):
                time.sleep(0.05)  # 让其余片先落盘：失败后必须一起清掉
                return subprocess.CompletedProcess(cmd, 1, '', 'boom')
            out.write_bytes(b'\x00' * 64)
            return subprocess.CompletedProcess(cmd, 0, '', '')

        monkeypatch.setattr(cloud_asr.subprocess, 'run', fake_run)
        with pytest.raises(cloud_asr.CloudASRUnavailableError):
            cloud_asr.export_chunks(str(src), [1.0, 2.0, 3.0, 4.0])
        assert list(tmp_path.glob('*_cloud_*.mp3')) == [], '并发导出失败后残留分片未清理'


# ============ B3：取消/失败后在飞的分片线程必须收尾（2026-10-13） ============
# 回归症状：取消后最多 8 个已开跑的 transcribe_file（180s × 3 次重试）继续烧付费额度，
# 异常无人 result() → "Future exception was never retrieved"，finally 又先删了分片。

class TestInFlightCancel:

    def test_transcribe_file_makes_no_request_when_already_cancelled(self, asr_enabled):
        event = threading.Event()
        event.set()

        def boom(*a, **k):
            raise AssertionError('取消后不应再发起云端请求（会继续烧付费额度）')

        with patch.object(cloud_asr, '_do_request', boom):
            with pytest.raises(TranscriptionCancelledError):
                transcribe_file('a.mp3', provider='mimo', cancel_event=event)

    def test_transcribe_file_stops_retrying_after_cancel(self, asr_enabled, no_sleep):
        calls = {'n': 0}
        event = threading.Event()

        def flaky(*a, **k):
            calls['n'] += 1
            event.set()  # 用户在第 1 次请求期间点了取消
            raise httpx.ReadTimeout('boom')

        with patch.object(cloud_asr, '_do_request', flaky):
            with pytest.raises(TranscriptionCancelledError):
                transcribe_file('a.mp3', provider='mimo', max_retries=3, cancel_event=event)
        assert calls['n'] == 1, '取消后仍继续重试消耗额度'

    def test_cancel_propagates_event_and_cleans_chunks(self, monkeypatch, tmp_path, fake_audio):
        chunk_paths, _calls = _setup_orchestration(monkeypatch, tmp_path)
        seen: dict = {}

        def slow_transcribe(path, provider=None, cancel_event=None, **kw):
            seen['event'] = cancel_event
            deadline = time.time() + 5
            while time.time() < deadline:
                if cancel_event is not None and cancel_event.is_set():
                    seen['saw_set'] = True
                    raise TranscriptionCancelledError('用户取消，转录中止')
                time.sleep(0.01)
            return '不该走到的兜底文本'

        monkeypatch.setattr(cloud_asr, '_effective_concurrency', lambda provider=None: 4)
        monkeypatch.setattr(cloud_asr, 'transcribe_file', slow_transcribe)

        def cancel_check():
            time.sleep(0.05)  # 让分片线程先起来
            return True

        with pytest.raises(TranscriptionCancelledError):
            transcribe_audio_cloud(fake_audio, provider='mimo', cancel_check=cancel_check)

        assert seen.get('event') is not None, '共享取消事件没有传给分片任务'
        assert seen.get('saw_set'), '取消后在飞的分片线程没被告知停止'
        for cp in chunk_paths:
            assert not Path(cp).exists(), f'取消后分片未清理: {cp}'

    def test_drain_futures_consumes_exceptions(self, caplog):
        """收尾必须消费每个 future 的异常，否则线程库在回收时刷噪声日志"""
        from concurrent.futures import ThreadPoolExecutor
        caplog.set_level(logging.DEBUG)
        executor = ThreadPoolExecutor(max_workers=2)

        def boom():
            raise ValueError('boom')

        futures = [executor.submit(boom), executor.submit(lambda: 'ok')]
        assert cloud_asr._drain_futures(futures) == 0
        futures.clear()  # 触发回收：异常未消费就会打 "exception was never retrieved"
        gc.collect()
        executor.shutdown()
        assert not [r for r in caplog.records if 'never retrieved' in r.getMessage()]


# ============ 段级重试（2026-11-03） ============

class TestChunkRoundRetry:
    """provider 级瞬时故障先在同一 provider 上整段再来一轮，仍失败才交补录/回退。

    对应「云端失败别直接转本地，重复一次还失败才降级」的诉求；覆盖：
    重试区间判定、冷却后重试成功、探活失败即停、熔断撤下排队片、空文本不重试。
    """

    @staticmethod
    def _quiet(monkeypatch):
        """关掉真实冷却与补录，测试不碰网络/本地模型。"""
        monkeypatch.setattr(cloud_asr, '_chunk_round_cooldown', lambda: 0.0)
        monkeypatch.setattr(cloud_asr, '_effective_concurrency', lambda provider=None: 2)
        TestTranscribeAudioCloud._disable_rescue(monkeypatch)
        monkeypatch.setattr(cloud_asr, '_rescue_failed_chunks',
                            lambda chunks, *a, **k: ('', []))

    def test_should_retry_round_rules(self):
        """重试区间：额度、失败面、失败类型三者都要满足。"""
        # 全灭 + provider 级瞬时故障 → 值得重试
        assert cloud_asr._should_retry_round(5, 5, ['network'] * 5, 1, 2)
        # 重试额度用完 → 不再重试（这就是「必须转本地」的边界）
        assert not cloud_asr._should_retry_round(5, 5, ['network'] * 5, 2, 2)
        # 零星失败（低于一半）→ 交补录更快，不整段重试
        assert not cloud_asr._should_retry_round(1, 5, ['network'], 1, 2)
        # 混入内容类失败（空文本/坏音频）→ 换时间点重跑也是同样结果
        assert not cloud_asr._should_retry_round(5, 5, ['network', 'empty'], 1, 2)
        assert not cloud_asr._should_retry_round(5, 5, ['bad_audio'], 1, 2)
        # 没有失败片 → 不重试
        assert not cloud_asr._should_retry_round(0, 5, [], 1, 2)

    def test_retry_same_provider_recovers_without_rescue(self, monkeypatch, tmp_path, fake_audio):
        """第一轮全灭（网络错误）→ 冷却后整段重试成功：结果完整且不走补录。"""
        chunk_paths, _calls = _setup_orchestration(monkeypatch, tmp_path)
        self._quiet(monkeypatch)
        total_chunks = len(chunk_paths)
        calls = []
        state = {'round1_done': False}

        def flaky(path, **kwargs):
            calls.append(path)
            if not state['round1_done']:
                if len(calls) >= total_chunks:
                    state['round1_done'] = True
                raise cloud_asr.CloudASRUnavailableError('网络错误', kind='network')
            return '重试成功'

        monkeypatch.setattr(cloud_asr, 'transcribe_file', flaky)
        rescued = []
        monkeypatch.setattr(
            cloud_asr, '_rescue_failed_chunks',
            lambda chunks, *a, **k: (rescued.append(len(chunks)) or ('', [])))

        srt, _txt, seg_count = transcribe_audio_cloud(fake_audio, provider='mimo')
        assert seg_count == total_chunks
        assert '重试成功' in Path(srt).read_text(encoding='utf-8')
        assert rescued == [], '同 provider 重试已救回，不该再走备用引擎补录'

    def test_probe_failure_stops_second_round(self, monkeypatch, tmp_path, fake_audio):
        """探活未通过 → 不铺开第二轮，直接交补录（省掉整轮陪跑）。"""
        chunk_paths, _calls = _setup_orchestration(monkeypatch, tmp_path)
        self._quiet(monkeypatch)
        calls = []

        def always_fail(path, **kwargs):
            calls.append(path)
            raise cloud_asr.CloudASRUnavailableError('HTTP 503', kind='server')

        monkeypatch.setattr(cloud_asr, 'transcribe_file', always_fail)
        with pytest.raises(cloud_asr.CloudASRUnavailableError, match='全部分片失败'):
            transcribe_audio_cloud(fake_audio, provider='mimo')
        # 第一轮全部 + 探活 1 次；探活失败后不再发起整轮
        assert len(calls) <= len(chunk_paths) + 1

    def test_consecutive_failures_abort_remaining_chunks(self, monkeypatch, tmp_path, fake_audio):
        """熔断：连续失败达阈值就撤下剩余排队片，不让它们跑满重试陪跑。"""
        chunk_paths, _calls = _setup_orchestration(monkeypatch, tmp_path)
        self._quiet(monkeypatch)
        monkeypatch.setattr(cloud_asr, '_ASR_ROUNDS', 0)      # 关段级重试，专测熔断
        monkeypatch.setattr(cloud_asr, '_ASR_BREAK_STREAK_MIN', 2)
        calls = []

        def always_fail(path, **kwargs):
            # 复刻真实 transcribe_file 的入口闸门：闸门已置位的片不发请求、立即退出
            abort = kwargs.get('abort_event')
            if abort is not None and abort.is_set():
                raise cloud_asr.CloudASRUnavailableError('已中止', kind='aborted')
            calls.append(path)
            time.sleep(0.02)
            raise cloud_asr.CloudASRUnavailableError('HTTP 503', kind='server')

        monkeypatch.setattr(cloud_asr, 'transcribe_file', always_fail)
        with pytest.raises(cloud_asr.CloudASRUnavailableError):
            transcribe_audio_cloud(fake_audio, provider='mimo')
        assert len(calls) < len(chunk_paths), '熔断后不应让剩余分片继续发起请求'

    def test_empty_text_does_not_trigger_round_retry(self, monkeypatch, tmp_path, fake_audio):
        """200 空文本属于内容/模型输出问题：只交补录，不整段重试。"""
        chunk_paths, _calls = _setup_orchestration(monkeypatch, tmp_path, texts=[''] * 5)
        self._quiet(monkeypatch)
        calls = []
        monkeypatch.setattr(
            cloud_asr, 'transcribe_file',
            lambda p, **kw: (calls.append(p), '')[1])

        with pytest.raises(cloud_asr.CloudASRUnavailableError):
            transcribe_audio_cloud(fake_audio, provider='mimo')
        assert len(calls) == len(chunk_paths), '空文本不该触发第二轮'


class TestUnisoundAsyncPosture:
    """云知声 U2-ASR 异步链路：上传 → 建任务 → 轮询，不触网。"""

    BASE = 'https://maas-api.unisound.com/v1'

    def _cfg(self, extra_json=''):
        return {
            'endpoint': self.BASE + '/', 'api_key': 'k', 'model': 'u2-asr',
            'api': 'unisound_async', 'provider': 'uasr', 'extra_json': extra_json,
        }

    def _install_client(self, monkeypatch, calls, poll_payload):
        class FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def post(self, url, **kwargs):
                calls.append(('POST', url, kwargs))
                req = httpx.Request('POST', url)
                if url.endswith('/files/upload'):
                    return httpx.Response(200, json={
                        'file': {'file_id': 871}, 'base_resp': {'status_code': 0}}, request=req)
                if url.endswith('/audio/asr/tasks'):
                    return httpx.Response(200, json={'task_id': 't-1'}, request=req)
                raise AssertionError(f'意外 POST: {url}')

            def get(self, url, **kwargs):
                calls.append(('GET', url, kwargs))
                return httpx.Response(200, json=poll_payload, request=httpx.Request('GET', url))

        monkeypatch.setattr(cloud_asr.httpx, 'Client', FakeClient)

    def test_three_steps_and_join_results(self, monkeypatch, tmp_path):
        audio = tmp_path / 'a.mp3'
        audio.write_bytes(b'ID3')
        calls = []
        self._install_client(monkeypatch, calls, {
            'status': 'Success', 'results': [{'text': '你好'}, {'text': '世界'}]})

        resp = cloud_asr._do_request(self._cfg(), str(audio), 5)

        assert resp.status_code == 200
        assert cloud_asr._extract_asr_text('unisound_async', resp.json()) == '你好世界'
        assert [c[0] for c in calls] == ['POST', 'POST', 'GET']
        assert calls[1][1] == f'{self.BASE}/audio/asr/tasks'
        assert calls[1][2]['json']['file_id'] == 871
        assert calls[2][1] == f'{self.BASE}/audio/asr/tasks/t-1'

    def test_extra_json_merged_but_generated_fields_win(self, monkeypatch, tmp_path):
        audio = tmp_path / 'a.mp3'
        audio.write_bytes(b'ID3')
        calls = []
        self._install_client(monkeypatch, calls, {
            'status': 'Success', 'results': [{'text': 'ok'}]})
        extra = '{"file_id": 1, "model": "wrong", "enable_itn": false, "hotwords": ["元宇宙"]}'

        cloud_asr._do_request(self._cfg(extra), str(audio), 5)

        body = calls[1][2]['json']
        assert body['file_id'] == 871, '示例里的 file_id 不能覆盖本次上传凭证'
        assert body['model'] == 'u2-asr'
        assert body['enable_itn'] is False
        assert body['hotwords'] == ['元宇宙']

    def test_invalid_extra_json_is_actionable(self, monkeypatch, tmp_path):
        audio = tmp_path / 'a.mp3'
        audio.write_bytes(b'ID3')
        calls = []
        self._install_client(monkeypatch, calls, {'status': 'Success', 'results': []})

        with pytest.raises(CloudASRConfigError, match='额外请求体 JSON'):
            cloud_asr._do_request(self._cfg('{oops'), str(audio), 5)
        assert calls == [], 'JSON 非法时不应发出任何网络请求'

    def test_posture_registered(self):
        from db.asr_repo import VALID_APIS
        assert 'unisound_async' in VALID_APIS


class TestTeleaiAsyncPosture:
    """天翼星辰 largeFileTrans：公网 file_link 提交 → 动态 resultUrl 轮询，不触网。

    真实探活的两处反文档坑也锁在这里：提交无 task_id（只有 requestId + resultUrl）、
    回查只带 Bearer（禁 X-APP-ID）。
    """

    ENDPOINT = 'https://api-maas.teleai.com.cn/aipaas/voice/v1/tts/largeFileTrans'
    RESULT_URL = 'https://openapi.teleagi.cn/aipaas/lm/v1/asyncResult/query'

    def _cfg(self, extra):
        return {
            'endpoint': self.ENDPOINT, 'api_key': 'k', 'model': '2202034',
            'api': 'teleai_async', 'provider': 'teleai', 'extra_json': extra,
        }

    def _extra(self, serve_dir, **overrides):
        data = {'file_link_base': 'https://tunnel.example.com', 'serve_dir': str(serve_dir)}
        data.update(overrides)
        return json.dumps(data, ensure_ascii=False)

    def _install_client(self, monkeypatch, calls, polls):
        polls = list(polls)
        result_url = self.RESULT_URL

        class FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def post(self, url, **kwargs):
                calls.append(('POST', url, kwargs))
                return httpx.Response(200, json={
                    'code': '10000', 'msg': '调用成功',
                    'requestId': kwargs['json']['req_id'], 'resultUrl': result_url,
                }, request=httpx.Request('POST', url))

            def get(self, url, **kwargs):
                calls.append(('GET', url, kwargs))
                payload = polls.pop(0) if len(polls) > 1 else polls[0]
                return httpx.Response(200, json=payload, request=httpx.Request('GET', url))

        monkeypatch.setattr(cloud_asr.httpx, 'Client', FakeClient)

    def test_submit_poll_join_and_cleanup(self, monkeypatch, tmp_path):
        serve = tmp_path / 'served'
        audio = tmp_path / 'a.mp3'
        audio.write_bytes(b'ID3')
        calls = []
        self._install_client(monkeypatch, calls, [
            {'code': 992008, 'message': '获取信息失败'},  # 未就绪
            {'code': 10000, 'status': 10000, 'result': {'sentences': [
                {'texts': '你好'}, {'texts': '世界'}]}},
        ])
        monkeypatch.setattr(cloud_asr.time, 'sleep', lambda _s: None)

        resp = cloud_asr._do_request(self._cfg(self._extra(serve)), str(audio), 5)

        assert resp.status_code == 200
        assert cloud_asr._extract_asr_text('teleai_async', resp.json()) == '你好世界'
        assert [c[0] for c in calls] == ['POST', 'GET', 'GET']
        assert calls[0][1] == self.ENDPOINT
        submitted = calls[0][2]['json']
        assert submitted['enable_callback'] is True and submitted['return_mode'] == 1
        assert submitted['file_link'].startswith('https://tunnel.example.com/')
        # 动态取 resultUrl、只带 Bearer、禁 X-APP-ID
        assert calls[1][1] == self.RESULT_URL
        assert calls[1][2]['params'] == {'requestId': submitted['req_id']}
        assert 'X-APP-ID' not in calls[1][2]['headers']
        assert calls[1][2]['headers']['Authorization'] == 'Bearer k'
        # 副本已在 finally 删除
        assert list(serve.iterdir()) == []

    def test_generated_fields_override_passthrough(self, monkeypatch, tmp_path):
        serve = tmp_path / 'served'
        audio = tmp_path / 'a.mp3'
        audio.write_bytes(b'ID3')
        calls = []
        self._install_client(monkeypatch, calls, [
            {'code': 10000, 'result': {'sentences': [{'texts': 'ok'}]}}])
        extra = self._extra(serve, req_id='fake', file_link='https://evil/x',
                            enable_callback=False, return_mode=0,
                            hotwords=['元宇宙'], enable_sd=True)

        cloud_asr._do_request(self._cfg(extra), str(audio), 5)

        body = calls[0][2]['json']
        assert len(body['req_id']) == 32 and body['req_id'] != 'fake'
        assert body['file_link'].startswith('https://tunnel.example.com/')
        assert body['enable_callback'] is True and body['return_mode'] == 1
        assert body['hotwords'] == ['元宇宙'] and body['enable_sd'] is True

    def test_missing_hosting_config_is_actionable(self, monkeypatch, tmp_path):
        audio = tmp_path / 'a.mp3'
        audio.write_bytes(b'ID3')
        calls = []
        self._install_client(monkeypatch, calls, [])

        with pytest.raises(CloudASRConfigError, match='file_link_base'):
            cloud_asr._do_request(self._cfg('{}'), str(audio), 5)
        assert calls == [], '缺托管配置时不应发出任何网络请求'

    def test_invalid_json_no_request(self, monkeypatch, tmp_path):
        audio = tmp_path / 'a.mp3'
        audio.write_bytes(b'ID3')
        calls = []
        self._install_client(monkeypatch, calls, [])

        with pytest.raises(CloudASRConfigError, match='额外请求体 JSON'):
            cloud_asr._do_request(self._cfg('{oops'), str(audio), 5)
        assert calls == []

    def test_missing_result_url_is_actionable(self, monkeypatch, tmp_path):
        serve = tmp_path / 'served'
        audio = tmp_path / 'a.mp3'
        audio.write_bytes(b'ID3')

        class FakeClient:
            def __init__(self, *a, **kw):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def post(self, url, **kwargs):
                return httpx.Response(200, json={'code': '10000', 'requestId': 'r'},
                                      request=httpx.Request('POST', url))

        monkeypatch.setattr(cloud_asr.httpx, 'Client', FakeClient)
        resp = cloud_asr._do_request(self._cfg(self._extra(serve)), str(audio), 5)
        assert resp.status_code == 502
        assert 'resultUrl' in resp.text
        assert list(serve.iterdir()) == []

    def test_posture_registered(self):
        from db.asr_repo import VALID_APIS
        assert 'teleai_async' in VALID_APIS

    def test_two_keys_rotate_and_submit_poll_share_key(self, monkeypatch, tmp_path):
        """多账号：每个任务轮询取一个 key；同一任务的提交与回查用同一 key。"""
        serve = tmp_path / 'served'
        audio = tmp_path / 'a.mp3'
        audio.write_bytes(b'ID3')
        calls = []
        self._install_client(monkeypatch, calls, [
            {'code': 10000, 'result': {'sentences': [{'texts': 'ok'}]}}])
        cfg = self._cfg(self._extra(serve))
        cfg['api_key'] = 'key-A, key-B'

        monkeypatch.setattr(cloud_asr, '_teleai_key_seq', 0)
        cloud_asr._do_request(cfg, str(audio), 5)
        cloud_asr._do_request(cfg, str(audio), 5)

        # 每任务两次调用（POST 提交 + GET 回查）共享同一 key；两个任务分别用 A、B
        assert [c[2]['headers']['Authorization'] for c in calls[:2]] == ['Bearer key-A'] * 2
        assert [c[2]['headers']['Authorization'] for c in calls[2:4]] == ['Bearer key-B'] * 2

    def test_single_key_unchanged(self, monkeypatch, tmp_path):
        """单 key（含前后空白）行为与改造前一致。"""
        serve = tmp_path / 'served'
        audio = tmp_path / 'a.mp3'
        audio.write_bytes(b'ID3')
        calls = []
        self._install_client(monkeypatch, calls, [
            {'code': 10000, 'result': {'sentences': [{'texts': 'ok'}]}}])
        cfg = self._cfg(self._extra(serve))
        cfg['api_key'] = '  key-only  '

        cloud_asr._do_request(cfg, str(audio), 5)

        assert all(c[2]['headers']['Authorization'] == 'Bearer key-only' for c in calls)
