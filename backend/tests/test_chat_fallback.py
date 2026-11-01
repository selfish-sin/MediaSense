"""追问兜底环（2026-10-14）— 首选模型「零正文失败」时顺次换候选。

★ 教训锚点：追问此前是**唯一没有兜底环**的 AI 入口（总结/校正/打标签/思维导图
都走 `ai_processor` 的兜底编排）。2026-10-14 商汤把 kimi-k3 的 temperature 锁成
1 之后，追问每次都吃 400，「重新生成」也只是再撞一次同一个 400——用户侧表现为
「回答失败 + 重新回答失败」，而同一个模型在总结里因为会换候选，任务照样完成。

测试策略：只替换 httpx 客户端这一层，**候选解析 / SSE 组装 / 换模型判定 / 落库
全部走真实代码**——把兜底逻辑本身 mock 掉等于没测（§10.5 false readiness）。
"""
import json
import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


# ───────────────────────────────────────────────────── 假 HTTP 层

class _HttpResp:
    """非 200 响应：`aread()` 之后才能安全读 text（真实 httpx 同样约束）"""

    def __init__(self, status, text):
        self.status_code = status
        self.text = text

    async def aread(self):
        return None

    async def aiter_lines(self):
        if False:  # pragma: no cover - 非 200 分支不会遍历正文
            yield ''


class _StreamResp:
    def __init__(self, chunks):
        self.status_code = 200
        self.text = ''
        self._chunks = list(chunks)

    async def aread(self):
        return None

    async def aiter_lines(self):
        for c in self._chunks:
            yield c


class _StreamCtx:
    def __init__(self, item, log, url):
        self._item = item
        self._log = log
        self._url = url

    async def __aenter__(self):
        if isinstance(self._item, Exception):
            self._log.append(('raise', self._url, type(self._item).__name__))
            raise self._item
        kind, payload = self._item[0], self._item[1]
        if kind == 'http':
            self._log.append(('http', self._url, payload))
            return _HttpResp(payload, self._item[2])
        self._log.append(('stream', self._url, None))
        return _StreamResp(payload)

    async def __aexit__(self, *exc):
        return False


class _FakeClient:
    """`httpx.AsyncClient` 替身：按 script 顺序回放每次请求"""

    def __init__(self, script, log):
        self._script = list(script)
        self._log = log

    def __call__(self, *args, **kwargs):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def stream(self, method, url, **kwargs):
        return _StreamCtx(self._script.pop(0) if self._script else ('http', 599, 'script 用尽'),
                          self._log, url)


def _content_chunk(text, usage=None):
    chunk = {"choices": [{"delta": {"content": text}}]}
    if usage:
        chunk["usage"] = usage
    return "data: " + json.dumps(chunk)


# ───────────────────────────────────────────────────── fixtures

@pytest.fixture
def app():
    app = FastAPI()
    from routers.chat import router as chat_router
    app.include_router(chat_router, prefix="/api/jobs")
    return app


@pytest.fixture
def client(app):
    return TestClient(app, client=('127.0.0.1', 50000))


class _Harness:
    """一次追问请求的公共替身：记录 HTTP 尝试与落库调用"""

    def __init__(self, monkeypatch, script, candidates):
        self.log = []
        self.inserted = []
        monkeypatch.setattr("routers.chat.get_job", lambda job_id: {
            "id": job_id, "status": "completed", "result_text": "已有分析",
            "files": {}, "model": candidates[0],
        })
        monkeypatch.setattr("routers.chat.get_model_by_key", lambda key: {
            "key": key, "model_id": key, "name": f"模型{key}".upper(),
            "endpoint": f"https://{key}.example.com/v1/chat/completions",
            "api_key": "sk-x", "auth_type": "bearer",
        })
        # 候选顺序是本测试的自变量：环未启用时真实实现只返回首选，这里直接钉死
        monkeypatch.setattr("db.model_repo.resolve_ai_candidates", lambda model: list(candidates))
        monkeypatch.setattr("routers.chat._ensure_session", lambda *a, **k: None)
        monkeypatch.setattr("routers.chat._get_session_history", lambda *a, **k: [])
        monkeypatch.setattr("routers.chat._maybe_rename_session", lambda *a, **k: None)

        def _insert(job_id, session_id, role, content, **kw):
            self.inserted.append((role, content))
            return 1

        monkeypatch.setattr("routers.chat._insert_chat", _insert)

        # ★ 所有候选共享同一个假客户端：否则每个候选都拿到一份全新的 script，
        #   第二个候选会重放第一条响应（看起来像"换了模型却还是同一个错误"）
        shared = _FakeClient(script, self.log)

        def _factory(*args, **kwargs):
            return shared

        monkeypatch.setattr("routers.chat.httpx.AsyncClient", _factory)

        async def _not_disconnected(self):
            return False

        monkeypatch.setattr("starlette.requests.Request.is_disconnected", _not_disconnected)

    def post(self, client, job_id="j1", session_id="s1"):
        return client.post(f"/api/jobs/{job_id}/chat/sessions/{session_id}/stream",
                           json={"content": "问题"})

    @property
    def tried(self):
        return [url for _, url, _ in self.log]


# ───────────────────────────────────────────────────── 用例

class TestZeroOutputFallback:
    def test_switches_to_next_candidate(self, client, monkeypatch):
        """首选 400（一字未吐）→ 自动换环内下一个候选并成功返回"""
        h = _Harness(monkeypatch, [
            ('http', 400, '{"error":{"message":"field Temperature invalid"}}'),
            ('stream', [_content_chunk("来自备用模型的答案",
                                       {"prompt_tokens": 7, "completion_tokens": 3}),
                        "data: [DONE]"]),
        ], ['m1', 'm2'])

        resp = h.post(client)
        assert resp.status_code == 200
        # 换模型对用户可见（不是静默重试）
        assert '"type": "fallback"' in resp.text
        assert '"to": "m2"' in resp.text
        assert '"total": 2' in resp.text
        # ★ 只给 key：显示名（引擎-名称）是前端 modelDisplayName 的单点职责，
        #   后端自己取 name 会缺引擎前缀，和模型下拉里看到的名字对不上
        assert '"to_name"' not in resp.text
        # 真实原因透出：让用户知道首选为什么被跳过
        assert "field Temperature invalid" in resp.text
        assert "来自备用模型的答案" in resp.text
        assert '"type": "done"' in resp.text
        assert [u for u in h.tried] == [
            'https://m1.example.com/v1/chat/completions',
            'https://m2.example.com/v1/chat/completions',
        ]
        assert ('assistant', '来自备用模型的答案') in h.inserted

    def test_all_candidates_fail_reports_last_reason(self, client, monkeypatch):
        """全部候选失败：只报最后一个真实原因，且不写库（保持改动前「失败不落库」）"""
        h = _Harness(monkeypatch, [
            ('http', 400, '{"error":{"message":"m1 参数被拒"}}'),
            ('http', 429, '{"error":{"message":"m2 限流"}}'),
        ], ['m1', 'm2'])

        resp = h.post(client)
        assert resp.status_code == 200
        assert '"type": "error"' in resp.text
        assert "m2 限流" in resp.text
        assert len(h.tried) == 2
        assert [role for role, _ in h.inserted] == ['user'], '全失败时不得写入回答行'

    def test_all_candidates_connect_error_keeps_legacy_contract(self, client, monkeypatch):
        """★ 全部候选都**连接层**失败 → 必须回到改动前的既有契约：
        异常冒泡到统一兜底分支 → 落一条「(生成出错)」并照常发 done。
        兜底环不能把它退化成"什么都没发生"——用户会看不见这轮失败过、也没法重生成。
        （HTTP 非 200 才是「不落库 + error」，见上面两个用例。）"""
        h = _Harness(monkeypatch, [
            httpx.ConnectError('All connection attempts failed'),
            httpx.ConnectError('All connection attempts failed'),
        ], ['m1', 'm2'])

        resp = h.post(client)
        assert '"type": "error"' in resp.text
        assert '"type": "done"' in resp.text
        assert len(h.tried) == 2, '连接故障也要逐个候选试过再放弃'
        assert ('assistant', '(生成出错)') in h.inserted

    def test_ring_disabled_keeps_single_attempt(self, client, monkeypatch):
        """环未启用 → 候选只有首选，行为与改动前完全一致（失败即失败，不重试）"""
        h = _Harness(monkeypatch, [
            ('http', 400, '{"error":{"message":"bad request"}}'),
        ], ['m1'])

        resp = h.post(client)
        assert '"type": "error"' in resp.text
        assert '"type": "fallback"' not in resp.text
        assert len(h.tried) == 1


class TestModerationShortCircuit:
    """★ 2026-11-01：内容安全拒绝不再把兜底环走完。

    真实日志（11-01 14:43:16）：追问「…为什么会有一个死亡」→ 8 个候选全部因
    `output new_sensitive (1027)`（HTTP 422）失败，用户只看到
    `模型调用失败 {'type': 'unprocessable_entity_error', ...}`——不可读也不可行动。
    """

    def test_http_422_moderation_stops_after_first_candidate(self, client, monkeypatch):
        body = json.dumps({"type": "unprocessable_entity_error",
                           "message": "output new_sensitive (1027)",
                           "http_code": "422"})
        h = _Harness(monkeypatch, [
            ('http', 422, body),
            ('http', 422, '{"error":{"message":"不该被尝试"}}'),
        ], ['m1', 'm2', 'm3'])

        resp = h.post(client)
        assert len(h.tried) == 1, '内容安全拒绝换模型基本无效，不该把候选走完'
        assert '"type": "error"' in resp.text
        assert '内容安全策略拒绝' in resp.text        # 可行动文案
        assert 'new_sensitive' in resp.text           # 保留服务端真实原因
        assert 'unprocessable_entity_error' not in resp.text, '不得回显 dict 结构'
        assert '不该被尝试' not in resp.text
        assert [role for role, _ in h.inserted] == ['user'], '失败不落库'

    def test_stream_error_object_is_flattened(self, client, monkeypatch):
        """SSE 里的 error 是对象时，也必须取 message 而不是 str(dict)。"""
        payload = {"error": {"type": "unprocessable_entity_error",
                             "message": "output new_sensitive (1027)",
                             "http_code": "422"}}
        h = _Harness(monkeypatch, [
            ('stream', ['data: ' + json.dumps(payload)]),
        ], ['m1', 'm2'])

        resp = h.post(client)
        assert '内容安全策略拒绝' in resp.text
        assert 'output new_sensitive (1027)' in resp.text
        assert "'type':" not in resp.text
        assert len(h.tried) == 1


class TestNoSwitchAfterEmitting:
    def test_emitted_content_stops_fallback(self, client, monkeypatch):
        """★ 已吐出正文后失败 → 绝不换模型：换过去会变成「A 半截 + B 完整」混血，
        比直接失败更难判断。此处只请求首选一次。"""
        h = _Harness(monkeypatch, [
            ('stream', [_content_chunk("半截答案"), 'data: {"error":"上游中途断开"}']),
        ], ['m1', 'm2'])

        resp = h.post(client)
        assert "半截答案" in resp.text
        assert '"type": "error"' in resp.text
        assert '"type": "fallback"' not in resp.text
        assert len(h.tried) == 1, '已吐字后再换模型会产出混血答案'

    def test_emitted_thinking_also_stops_fallback(self, client, monkeypatch):
        """思考过程同样算「已吐字」——它也是该模型产出且已推给用户"""
        h = _Harness(monkeypatch, [
            ('stream', ['data: ' + json.dumps(
                {"choices": [{"delta": {"reasoning_content": "让我想想"}}]}),
                'data: {"error":"boom"}']),
        ], ['m1', 'm2'])

        resp = h.post(client)
        assert "让我想想" in resp.text
        assert '"type": "fallback"' not in resp.text
        assert len(h.tried) == 1
