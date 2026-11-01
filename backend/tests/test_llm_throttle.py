"""LLM provider 级闸门测试（2026-11-01）。

背景（真机故障）：追问首选 `阶跃星辰 step-5-preview` 返回
`429 concurrency reached, current: 6, limit: 5` —— 账号级并发被占满，
换到下一个候选立刻成功，但用户白等了 1 分 43 秒，体感就是"网络失败"。

这里钉死三件事：
1. 同 host 在飞请求数有上限（别自己把 provider 的账号级配额打穿）；
2. 429 后该 host 进冷却，候选解析把它排到末位——**只降权、绝不剔除**；
3. 冷却/闸门都是进程级状态，必须能 reset（否则跨用例互相污染）。
"""

import asyncio

import pytest

from services import llm_throttle


@pytest.fixture(autouse=True)
def _clean_throttle():
    llm_throttle.reset()
    yield
    llm_throttle.reset()


class TestHostOf:
    def test_extracts_netloc(self):
        assert llm_throttle.host_of('https://api.stepfun.com/step_plan/v1/chat/completions') \
            == 'api.stepfun.com'

    def test_keeps_port(self):
        assert llm_throttle.host_of('http://127.0.0.1:8080/v1/chat') == '127.0.0.1:8080'

    def test_empty_and_garbage_are_stable(self):
        assert llm_throttle.host_of('') == ''
        # 取不到 host 时退回原串，保证同一个坏 endpoint 的 key 稳定（否则冷却记不住）
        assert llm_throttle.host_of('not-a-url') == 'not-a-url'


class TestInflightGuard:
    async def test_caps_concurrent_requests_per_host(self, monkeypatch):
        monkeypatch.setenv('LLM_INFLIGHT_PER_HOST', '2')
        llm_throttle.reset()
        state = {'now': 0, 'peak': 0}

        async def one():
            async with llm_throttle.guard('https://a.example.com/v1/chat'):
                state['now'] += 1
                state['peak'] = max(state['peak'], state['now'])
                await asyncio.sleep(0.02)
                state['now'] -= 1

        await asyncio.gather(*[one() for _ in range(6)])
        assert state['peak'] == 2

    async def test_different_hosts_do_not_block_each_other(self, monkeypatch):
        monkeypatch.setenv('LLM_INFLIGHT_PER_HOST', '1')
        llm_throttle.reset()
        state = {'peak': 0, 'now': 0}

        async def one(host):
            async with llm_throttle.guard(f'https://{host}/v1/chat'):
                state['now'] += 1
                state['peak'] = max(state['peak'], state['now'])
                await asyncio.sleep(0.02)
                state['now'] -= 1

        # 两个不同 host 各 1 路 → 峰值 2（闸是按 host 的，不该退化成全局串行）
        await asyncio.gather(one('a.example.com'), one('b.example.com'))
        assert state['peak'] == 2

    async def test_zero_disables_guard(self, monkeypatch):
        monkeypatch.setenv('LLM_INFLIGHT_PER_HOST', '0')
        llm_throttle.reset()
        state = {'now': 0, 'peak': 0}

        async def one():
            async with llm_throttle.guard('https://a.example.com/v1'):
                state['now'] += 1
                state['peak'] = max(state['peak'], state['now'])
                await asyncio.sleep(0.01)
                state['now'] -= 1

        await asyncio.gather(*[one() for _ in range(4)])
        assert state['peak'] == 4

    async def test_slot_released_when_body_raises(self, monkeypatch):
        """异常路径必须释放名额，否则一次失败会永久吃掉一个并发槽。"""
        monkeypatch.setenv('LLM_INFLIGHT_PER_HOST', '1')
        llm_throttle.reset()
        with pytest.raises(RuntimeError):
            async with llm_throttle.guard('https://a.example.com/v1'):
                raise RuntimeError('boom')
        # 还能再拿到名额（若泄漏这里会永久挂住 → 用 wait_for 兜底判定）
        await asyncio.wait_for(
            _use_slot('https://a.example.com/v1'), timeout=1.0,
        )


async def _use_slot(endpoint):
    async with llm_throttle.guard(endpoint):
        return True


class TestRateLimitCooldown:
    def test_note_starts_cooldown(self, monkeypatch):
        monkeypatch.setenv('LLM_429_COOLDOWN', '30')
        llm_throttle.reset()
        endpoint = 'https://api.stepfun.com/step_plan/v1/chat/completions'
        assert llm_throttle.cooling_remaining(endpoint) == 0
        llm_throttle.note_rate_limited(endpoint)
        assert llm_throttle.cooling_remaining(endpoint) > 25

    def test_retry_after_wins_when_larger(self, monkeypatch):
        monkeypatch.setenv('LLM_429_COOLDOWN', '10')
        llm_throttle.reset()
        endpoint = 'https://a.example.com/v1'
        llm_throttle.note_rate_limited(endpoint, retry_after='42')
        assert llm_throttle.cooling_remaining(endpoint) > 40

    def test_retry_after_smaller_does_not_shorten(self, monkeypatch):
        monkeypatch.setenv('LLM_429_COOLDOWN', '10')
        llm_throttle.reset()
        endpoint = 'https://a.example.com/v1'
        llm_throttle.note_rate_limited(endpoint, retry_after='1')
        assert llm_throttle.cooling_remaining(endpoint) > 9

    def test_zero_disables_cooldown(self, monkeypatch):
        monkeypatch.setenv('LLM_429_COOLDOWN', '0')
        llm_throttle.reset()
        endpoint = 'https://a.example.com/v1'
        llm_throttle.note_rate_limited(endpoint)
        assert llm_throttle.cooling_remaining(endpoint) == 0

    def test_other_hosts_unaffected(self, monkeypatch):
        monkeypatch.setenv('LLM_429_COOLDOWN', '30')
        llm_throttle.reset()
        llm_throttle.note_rate_limited('https://a.example.com/v1')
        assert llm_throttle.cooling_remaining('https://b.example.com/v1') == 0


class TestRankCandidates:
    def test_cooling_host_moves_to_end(self, monkeypatch):
        monkeypatch.setenv('LLM_429_COOLDOWN', '30')
        llm_throttle.reset()
        endpoints = {
            'step': 'https://api.stepfun.com/x',
            'gpt': 'https://fushengyunsuan.cn/v1',
            'gem': 'https://other.cn/v1',
        }
        llm_throttle.note_rate_limited(endpoints['step'])
        out = llm_throttle.rank_candidates(list(endpoints), endpoints.get)
        assert out == ['gpt', 'gem', 'step']

    def test_never_drops_candidates(self, monkeypatch):
        """兜底环的意义是"总能试到一个"——降权不能变成剔除。"""
        monkeypatch.setenv('LLM_429_COOLDOWN', '30')
        llm_throttle.reset()
        endpoints = {'only': 'https://a.example.com/v1'}
        llm_throttle.note_rate_limited(endpoints['only'])
        assert llm_throttle.rank_candidates(['only'], endpoints.get) == ['only']

    def test_relative_order_kept(self, monkeypatch):
        monkeypatch.setenv('LLM_429_COOLDOWN', '30')
        llm_throttle.reset()
        endpoints = {
            'a': 'https://a.cn/v1', 'b': 'https://b.cn/v1',
            'c': 'https://c.cn/v1', 'd': 'https://d.cn/v1',
        }
        llm_throttle.note_rate_limited(endpoints['b'])
        llm_throttle.note_rate_limited(endpoints['d'])
        out = llm_throttle.rank_candidates(['a', 'b', 'c', 'd'], endpoints.get)
        assert out == ['a', 'c', 'b', 'd']   # 可用的相对顺序一字不动

    def test_missing_endpoint_does_not_crash_or_reorder(self, monkeypatch):
        monkeypatch.setenv('LLM_429_COOLDOWN', '30')
        llm_throttle.reset()
        endpoints = {'a': 'https://a.cn/v1'}
        # 'ghost' 查不到 endpoint（模型已删）→ 保持原位，不抛异常
        assert llm_throttle.rank_candidates(['ghost', 'a'], endpoints.get) == ['ghost', 'a']


class TestResolveAiCandidatesCooldown:
    """候选解析单点接入降权（四个 AI 入口与追问共享这一处）。"""

    def test_cooled_model_goes_last_but_stays(self, db_path, monkeypatch):
        monkeypatch.setenv('LLM_429_COOLDOWN', '30')
        llm_throttle.reset()
        monkeypatch.setattr('db.model_repo.get_connection', lambda: _conn(db_path))
        from db import model_repo

        model_repo.add_model(key='m1', name='M1', endpoint='https://a.cn/v1', api_key='k')
        model_repo.add_model(key='m2', name='M2', endpoint='https://b.cn/v1', api_key='k')
        model_repo.set_fallback_chain(['m1', 'm2'], enabled=True)

        llm_throttle.note_rate_limited('https://a.cn/v1')
        assert model_repo.resolve_ai_candidates('m1') == ['m2', 'm1']

    def test_no_cooldown_keeps_original_order(self, db_path, monkeypatch):
        llm_throttle.reset()
        monkeypatch.setattr('db.model_repo.get_connection', lambda: _conn(db_path))
        from db import model_repo

        model_repo.add_model(key='m1', name='M1', endpoint='https://a.cn/v1', api_key='k')
        model_repo.add_model(key='m2', name='M2', endpoint='https://b.cn/v1', api_key='k')
        model_repo.set_fallback_chain(['m1', 'm2'], enabled=True)
        assert model_repo.resolve_ai_candidates('m1') == ['m1', 'm2']


class TestUnusableDemotion:
    """零正文失败也要降权（2026-11-01）。

    真实数据：近 7 天 30 次「换模型」事件里 **30 次都是默认模型 minimax 返回空内容**
    （思考型模型只吐 reasoning 就正常结束流）。这类失败此前完全不记账，于是每个任务、
    每次追问都先白撞一遍。降权统一走 `note_unusable`，只记 429 是不够的。
    """

    async def test_empty_content_failure_demotes_channel(self, db_path, monkeypatch):
        monkeypatch.setenv('LLM_429_COOLDOWN', '30')
        llm_throttle.reset()
        from db import model_repo
        from services import ai_processor as ap

        monkeypatch.setattr('db.model_repo.get_connection', lambda: _conn(db_path))
        model_repo.add_model(key='m1', name='M1', endpoint='https://a.cn/v1', api_key='k')
        model_repo.add_model(key='m2', name='M2', endpoint='https://b.cn/v1', api_key='k')
        model_repo.set_fallback_chain(['m2'], enabled=True)

        async def fake_call_ai(model_cfg, prompt, **kw):
            if model_cfg['key'] == 'm1':
                return '', 0, 0          # 思考型模型：只吐 reasoning，正文为空
            return '完整正文', 1, 1

        monkeypatch.setattr(ap, '_call_ai', fake_call_ai)

        content, _, _, used = await ap._call_ai_with_fallback('m1', 'p')
        assert used == 'm2'
        assert content == '完整正文'
        # 失败渠道进冷却
        assert llm_throttle.cooling_remaining('https://a.cn/v1') > 0
        # 下一次解析：m1 排到末位（但仍在候选里，不剔除）
        assert model_repo.resolve_ai_candidates('m1') == ['m2', 'm1']

    async def test_success_does_not_demote(self, db_path, monkeypatch):
        monkeypatch.setenv('LLM_429_COOLDOWN', '30')
        llm_throttle.reset()
        from db import model_repo
        from services import ai_processor as ap

        monkeypatch.setattr('db.model_repo.get_connection', lambda: _conn(db_path))
        model_repo.add_model(key='m1', name='M1', endpoint='https://a.cn/v1', api_key='k')
        model_repo.set_fallback_chain([], enabled=True)

        async def fake_call_ai(model_cfg, prompt, **kw):
            return '正常正文', 1, 1

        monkeypatch.setattr(ap, '_call_ai', fake_call_ai)
        await ap._call_ai_with_fallback('m1', 'p')
        assert llm_throttle.cooling_remaining('https://a.cn/v1') == 0

    async def test_emitted_then_failed_does_not_demote(self, db_path, monkeypatch):
        """已吐字后失败是"被切断"，不是渠道不可用——不能因此把好模型降权。"""
        monkeypatch.setenv('LLM_429_COOLDOWN', '30')
        llm_throttle.reset()
        from db import model_repo
        from services import ai_processor as ap

        monkeypatch.setattr('db.model_repo.get_connection', lambda: _conn(db_path))
        model_repo.add_model(key='m1', name='M1', endpoint='https://a.cn/v1', api_key='k')
        model_repo.set_fallback_chain([], enabled=True)

        async def fake_call_ai(model_cfg, prompt, **kw):
            kw['state']['emitted'] = True
            return '[处理失败: 连接中断]', 0, 0

        monkeypatch.setattr(ap, '_call_ai', fake_call_ai)
        await ap._call_ai_with_fallback('m1', 'p')
        assert llm_throttle.cooling_remaining('https://a.cn/v1') == 0


class TestOutputTruncated:
    """输出被 max_tokens 截断 ≠ 渠道不可用（2026-11-01）。

    日志实证：近 7 天 33/35 次「返回空内容」都发生在打标签这一步，而打标签的 payload
    写死 `max_tokens: 100`；思考型模型的 reasoning 也计入该额度 → 思考吃完额度、
    正文为空、`finish_reason=length`。minimax / stepfun / 书生 三家一起中招，
    说明不是三家都坏，是我们预算给错了。
    """

    def _cfg(self):
        return {'key': 'm1', 'endpoint': 'https://a.cn/v1', 'model_id': 'm1', 'api_key': 'k'}

    async def test_finish_reason_length_raises_typed_error(self, monkeypatch):
        from services import ai_processor as ap

        class FakeResp:
            status_code = 200
            headers = {}

            def raise_for_status(self):
                return None

            def json(self):
                return {
                    'choices': [{'message': {'content': ''}, 'finish_reason': 'length'}],
                    'usage': {'prompt_tokens': 5, 'completion_tokens': 100},
                }

        class FakeClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def post(self, *a, **kw):
                return FakeResp()

        monkeypatch.setattr(ap.httpx, 'AsyncClient', lambda **kw: FakeClient())

        with pytest.raises(ap.OutputTruncatedError) as ei:
            await ap._post_chat_once(self._cfg(), {'max_tokens': 100}, 5.0, bypass_cache=True)
        # 文案必须点出是我们的预算问题，否则又会被当成"模型坏了"
        assert 'max_tokens' in str(ei.value)
        assert '不是渠道故障' in str(ei.value)

    async def test_truncation_does_not_demote_channel(self, db_path, monkeypatch):
        monkeypatch.setenv('LLM_429_COOLDOWN', '30')
        llm_throttle.reset()
        from db import model_repo
        from services import ai_processor as ap

        monkeypatch.setattr('db.model_repo.get_connection', lambda: _conn(db_path))
        model_repo.add_model(key='m1', name='M1', endpoint='https://a.cn/v1', api_key='k')
        model_repo.add_model(key='m2', name='M2', endpoint='https://b.cn/v1', api_key='k')
        model_repo.set_fallback_chain(['m2'], enabled=True)

        async def fake_post(model_cfg, payload, timeout, **kw):
            if model_cfg['key'] == 'm1':
                raise ap.OutputTruncatedError('输出被 max_tokens 截断')
            return '正文', 1, 1

        monkeypatch.setattr(ap, '_post_chat_once', fake_post)
        out = await ap.run_with_fallback('m1', '打标签', 5.0, lambda cfg: {})
        assert out == '正文'                     # 换到下一个候选照常成功
        assert llm_throttle.cooling_remaining('https://a.cn/v1') == 0   # 但不降权


def _conn(path):
    import sqlite3

    c = sqlite3.connect(str(path))
    c.row_factory = sqlite3.Row
    return c
