"""
main.py process_job + token API 测试
mock socketio import 前解决副作用
"""
import pytest
import sys
import asyncio
import os
from unittest.mock import patch, MagicMock, AsyncMock
from pathlib import Path


@pytest.fixture(autouse=True)
def _mock_socketio(monkeypatch):
    """mock socketio 模块，测试结束后自动恢复（避免污染后续测试的 sys.modules）"""
    mock_sio = MagicMock()
    mock_sio.AsyncServer = MagicMock()
    mock_sio.ASGIApp = MagicMock()
    monkeypatch.setitem(sys.modules, 'socketio', mock_sio)
    yield


# ── 辅助：正确 mock 服务层函数 ──
SVC = "services."
MOCK_AI = f"{SVC}ai_processor.ai_process"
MOCK_HANDLE = f"{SVC}downloader.handle_text_input"
MOCK_TAGS = f"{SVC}ai_processor.generate_tags"
MOCK_DOWNLOAD = f"{SVC}downloader.download_video"
MOCK_TRANSCRIBE = f"{SVC}transcriber.transcribe_audio"
MOCK_YT_SUB = f"{SVC}downloader.extract_youtube_subtitles"
MOCK_DETECT = f"{SVC}downloader.detect_platform"


class TestProcessJob:
    def _make_job(self, **overrides):
        from db.job_repo import create_job
        return create_job(**{**{"input_type": "text", "input_text": "x"}, **overrides})

    def _base_opts(self, **kw):
        return {**{"input_type":"text","do_summary":False,
            "preview_before_summary":False}, **kw}

    # ── text 路径 ──
    def test_text_no_summary(self):
        from main import process_job
        jid = self._make_job()
        with patch("main.get_job") as mj, patch("main.update_job"), \
             patch("main.finish_job") as mf, \
             patch(MOCK_HANDLE, return_value=(Path("/t.txt"),Path("/t.srt"))), \
             patch("socket_handlers.emit_log", new_callable=AsyncMock), \
             patch("socket_handlers.emit_progress", new_callable=AsyncMock):
            mj.return_value = {"id":jid,"model":"glm","summary_type":"s",
                "input_url":"","input_text":"x","input_file":"",
                "options":self._base_opts()}
            asyncio.run(process_job(jid))
            mf.assert_called()

    def test_text_with_summary(self):
        from main import process_job
        jid = self._make_job()
        # ★ 空转录防线（2026-10-06）：摘要前会读 txt 并拒绝空文本——
        #   测试装置必须给真实正文，不能靠 _read_text 的 OSError 兜底拿 ''
        with patch("main.get_job") as mj, patch("main.update_job") as update_job_mock, \
             patch("main.finish_job") as mf, \
             patch(MOCK_HANDLE, return_value=(Path("/t.txt"),Path("/t.srt"))), \
             patch(MOCK_AI, new_callable=AsyncMock) as mai, \
             patch(MOCK_TAGS, new_callable=AsyncMock) as mtg, \
             patch("socket_handlers.emit_ai_token", new_callable=AsyncMock), \
             patch("socket_handlers.emit_log", new_callable=AsyncMock), \
             patch("socket_handlers.emit_progress", new_callable=AsyncMock), \
             patch("main._read_text", new_callable=AsyncMock, return_value="转录正文内容"), \
             patch("main.open", MagicMock()):
            mj.return_value = {"id":jid,"model":"glm","summary_type":"s",
                "input_url":"","input_text":"x","input_file":"","title":"t",
                "options":self._base_opts(do_summary=True),
                "files":{},"tags":[],"token_usage":{}}
            mai.return_value = ("AI result",10,20)
            mtg.return_value = ["t1"]
            asyncio.run(process_job(jid))
            mai.assert_called_once()
            # ★ 2026-11-01：自动打标签已下线——总结收尾不得再发一次 LLM 调用
            #   （此前每个总结任务末尾都白跑一次，常因首选模型只吐思考过程而换模型重试）
            mtg.assert_not_called()
            # 但已有标签不能被清空：update_job 收尾时**不得带 tags 字段**
            assert all('tags' not in c.kwargs for c in update_job_mock.call_args_list)
            mf.assert_called()

    def test_text_preview(self):
        from main import process_job
        jid = self._make_job()
        with patch("main.get_job") as mj, patch("main.update_job") as mu, \
             patch("main.finish_job") as mf, \
             patch(MOCK_HANDLE, return_value=(Path("/t.txt"),Path("/t.srt"))), \
             patch(MOCK_AI, new_callable=AsyncMock) as mai, \
             patch(MOCK_TAGS, new_callable=AsyncMock), \
             patch("socket_handlers.emit_preview", new_callable=AsyncMock), \
             patch("socket_handlers.emit_ai_token", new_callable=AsyncMock), \
             patch("socket_handlers.set_preview_event", side_effect=lambda _jid, event: event.set()), \
             patch("socket_handlers.pop_preview_event"), \
             patch("main.emit_log", new_callable=AsyncMock), \
             patch("socket_handlers.emit_progress", new_callable=AsyncMock), \
             patch("main.open", MagicMock()):
            mj.return_value = {"id":jid,"model":"glm","summary_type":"s",
                "input_url":"","input_text":"x","input_file":"",
                "options":self._base_opts(do_summary=True,preview_before_summary=True),
                "files":{},"tags":[],"token_usage":{}}
            mai.return_value = ("AI result", 10, 20)
            asyncio.run(process_job(jid))
            mu.assert_called()
            mf.assert_called()

    def test_url_download_transcribe(self):
        from main import process_job
        jid = self._make_job(input_type="url", input_url="https://youtube.com/watch?v=test")
        with patch("main.get_job") as mj, patch("main.update_job"), \
             patch("main.finish_job") as mf, \
             patch(MOCK_DOWNLOAD, new_callable=AsyncMock) as mdl, \
             patch(MOCK_TRANSCRIBE, new_callable=AsyncMock) as mtr, \
             patch(MOCK_AI, new_callable=AsyncMock) as mai, \
             patch(MOCK_TAGS, new_callable=AsyncMock), \
             patch(MOCK_DETECT, return_value=("YouTube",True)), \
             patch(MOCK_YT_SUB, new_callable=AsyncMock) as mys, \
             patch("socket_handlers.emit_ai_token", new_callable=AsyncMock), \
             patch("socket_handlers.emit_log", new_callable=AsyncMock), \
             patch("socket_handlers.emit_progress", new_callable=AsyncMock), \
             patch("main.open", MagicMock()):
            mys.return_value = {"success": False}
            mj.return_value = {"id":jid,"model":"glm","summary_type":"s",
                "input_url":"https://youtube.com/watch?v=test","input_text":"","input_file":"","title":"t",
                "options":self._base_opts(input_type="url",do_summary=True),
                "files":{},"tags":[],"token_usage":{}}
            mdl.return_value = ("/tmp/a.m4a","Test","YouTube")
            mtr.return_value = ("/tmp/o.srt","/tmp/o.txt",5)
            mai.return_value = ("Summary",10,20)
            asyncio.run(process_job(jid))
            mdl.assert_called_once()
            mtr.assert_called_once()
            mf.assert_called()

    def test_url_yt_subtitles(self):
        from main import process_job
        jid = self._make_job(input_type="url", input_url="https://youtube.com/watch?v=test")
        with patch("main.get_job") as mj, patch("main.update_job"), \
             patch("main.finish_job") as mf, \
             patch(MOCK_AI, new_callable=AsyncMock) as mai, \
             patch(MOCK_TAGS, new_callable=AsyncMock), \
             patch(MOCK_DOWNLOAD, new_callable=AsyncMock) as mdl, \
             patch(MOCK_TRANSCRIBE, new_callable=AsyncMock) as mtr, \
             patch(MOCK_DETECT, return_value=("YouTube",True)), \
             patch(MOCK_YT_SUB, new_callable=AsyncMock) as mys, \
             patch("socket_handlers.emit_ai_token", new_callable=AsyncMock), \
             patch("socket_handlers.emit_log", new_callable=AsyncMock), \
             patch("socket_handlers.emit_progress", new_callable=AsyncMock), \
             patch("main.open", MagicMock()):
            mys.return_value = {"success":True,"srt_path":"/tmp/s.srt","txt_path":"/tmp/s.txt","title":"YT"}
            mj.return_value = {"id":jid,"model":"glm","summary_type":"s",
                "input_url":"https://youtube.com/watch?v=test","input_text":"","input_file":"","title":"t",
                "options":self._base_opts(input_type="url",do_summary=True),
                "files":{},"tags":[],"token_usage":{}}
            mai.return_value = ("Summary",10,20)
            asyncio.run(process_job(jid))
            mdl.assert_not_called()  # 字幕成功应跳过下载
            mtr.assert_not_called()
            mf.assert_called()

    def test_cancelled(self):
        from main import process_job
        jid = self._make_job()
        with patch("main.get_job") as mj, patch("main.update_job"), \
             patch("main.finish_job") as mf, \
             patch(MOCK_HANDLE, side_effect=Exception("cancelled")), \
             patch("socket_handlers.emit_log", new_callable=AsyncMock), \
             patch("socket_handlers.emit_progress", new_callable=AsyncMock):
            mj.return_value = {"id":jid,"model":"glm","summary_type":"s",
                "input_url":"","input_text":"x","input_file":"",
                "options":self._base_opts()}
            asyncio.run(process_job(jid))
            mf.assert_called_once()
            assert mf.call_args[0][1] is False


class TestMainUtils:
    def test_get_semaphore(self):
        import main as m
        m._job_semaphore = None
        s = m.get_job_semaphore()
        assert s is not None

    @pytest.mark.asyncio
    async def test_start_job_is_idempotent_for_live_task(self):
        import main as m
        gate = asyncio.Event()

        async def fake_process(_job_id):
            await gate.wait()

        m.RUNNING_JOBS.clear()
        try:
            with patch("main.process_job", side_effect=fake_process) as mock_process:
                first = m.start_job("j1")
                second = m.start_job("j1")
                assert second is first
                assert mock_process.call_count == 1
                gate.set()
                await first
        finally:
            m.RUNNING_JOBS.clear()

    @pytest.mark.asyncio
    async def test_cancelled_queued_job_exits_without_acquiring_slot(self):
        import main as m
        from socket_handlers import check_cancelled, request_cancel

        m.RUNNING_JOBS.clear()
        m._job_semaphore = asyncio.Semaphore(0)
        request_cancel("queued")
        try:
            with patch("main.update_job") as mock_update:
                await m.process_job("queued")

            mock_update.assert_called_once_with("queued", status="cancelled", error="用户取消")
            assert m._job_semaphore._value == 0
            assert check_cancelled("queued") is False
            assert "queued" not in m.RUNNING_JOBS
        finally:
            m.RUNNING_JOBS.clear()
            m._job_semaphore = None


class TestBatchProgressEmit:
    """batch_progress 推送：批量子任务终态后经 process_job finally 单一出口触发"""

    @pytest.mark.asyncio
    async def test_emit_batch_progress_for_batch_job(self):
        import main as m

        fake_job = {"id": "j1", "batch_id": "b1"}
        fake_summary = {"batch_id": "b1", "total": 2, "completed": 1}
        emitted = []

        def fake_emit(event, *args, **kwargs):
            emitted.append((event, args))

        with patch("db.job_repo.get_job", return_value=fake_job), \
             patch("db.job_repo.get_batch_summary", return_value=fake_summary), \
             patch.object(m.sio, "emit", side_effect=fake_emit):
            await m._emit_batch_progress("j1")

        assert emitted == [("batch_progress", (fake_summary,))]

    @pytest.mark.asyncio
    async def test_emit_batch_progress_skips_non_batch_job(self):
        import main as m
        with patch("db.job_repo.get_job", return_value={"id": "j2"}), \
             patch.object(m.sio, "emit") as mock_emit:
            await m._emit_batch_progress("j2")
        mock_emit.assert_not_called()

    @pytest.mark.asyncio
    async def test_emit_batch_progress_tolerates_db_error(self):
        import main as m
        # get_job 抛异常不得外抛：finally 单一出口不容失败
        with patch("db.job_repo.get_job", side_effect=RuntimeError("db down")):
            await m._emit_batch_progress("j3")

    @pytest.mark.asyncio
    async def test_process_job_finally_emits_batch_progress(self):
        import main as m
        from socket_handlers import request_cancel

        m.RUNNING_JOBS.clear()
        m._job_semaphore = asyncio.Semaphore(0)
        request_cancel("batchjob")
        try:
            with patch("main.update_job"), \
                 patch("db.job_repo.get_job", return_value={"id": "batchjob", "batch_id": "b1"}), \
                 patch("db.job_repo.get_batch_summary", return_value={"batch_id": "b1"}), \
                 patch.object(m.sio, "emit", return_value=None) as mock_emit:
                await m.process_job("batchjob")
            events = [c.args[0] for c in mock_emit.call_args_list]
            assert "batch_progress" in events
        finally:
            m.RUNNING_JOBS.clear()
            m._job_semaphore = None


class TestTokenEndpoints:
    @pytest.fixture
    def app(self):
        from fastapi import FastAPI
        app = FastAPI()
        from main import get_token_usage_history, get_token_usage
        app.get("/api/token-usage/history")(get_token_usage_history)
        app.get("/api/token-usage")(get_token_usage)
        return app

    def test_history(self, app):
        from fastapi.testclient import TestClient
        c = TestClient(app, client=('127.0.0.1', 50000))
        mc = MagicMock()
        mc.execute.return_value.fetchall.return_value = []
        with patch("main.get_connection", return_value=mc):
            r = c.get("/api/token-usage/history")
            assert r.status_code == 200

    def test_usage(self, app):
        from fastapi.testclient import TestClient
        c = TestClient(app, client=('127.0.0.1', 50000))
        mc = MagicMock()
        mcur = MagicMock()
        mc.cursor.return_value = mcur
        mcur.fetchone.return_value = [100, 200]
        mcur.fetchall.return_value = []
        with patch("main.get_connection", return_value=mc):
            r = c.get("/api/token-usage")
            assert r.status_code == 200


class TestResolveTranscribeEngine:
    """任务 options → 转录引擎的单点判定。

    ★ 不变量：**缺省/非法值绝不落到付费档 cloud（MiMo）**，一律走后端推荐（免费优先）。
    历史泄漏：漏传该字段默认 'cloud' → 每个任务静默消耗付费额度（2026-09-15）。
    """

    def test_valid_value_passthrough(self):
        import main as m
        for eng in ('cloud', 'cloud_free', 'firered', 'local'):
            assert m.resolve_transcribe_engine({'transcribe_engine': eng}) == eng

    def test_missing_falls_back_to_recommended(self, monkeypatch):
        import main as m
        monkeypatch.setattr('routers.asr.recommended_engine', lambda: 'cloud_free')
        assert m.resolve_transcribe_engine({}) == 'cloud_free'

    def test_invalid_falls_back_to_recommended(self, monkeypatch):
        import main as m
        monkeypatch.setattr('routers.asr.recommended_engine', lambda: 'local')
        assert m.resolve_transcribe_engine({'transcribe_engine': 'auto'}) == 'local'
        assert m.resolve_transcribe_engine({'transcribe_engine': ''}) == 'local'
        assert m.resolve_transcribe_engine(None) == 'local'

    def test_compound_value_keeps_engine(self, monkeypatch):
        """工作台直选 provider：`engine::provider` 只取引擎部分；未知引擎仍走推荐。"""
        import main as m
        monkeypatch.setattr('routers.asr.recommended_engine', lambda: 'local')
        assert m.resolve_transcribe_engine({'transcribe_engine': 'cloud_free::groq'}) == 'cloud_free'
        assert m.resolve_transcribe_engine({'transcribe_engine': 'cloud::stepfun3'}) == 'cloud'
        assert m.resolve_transcribe_engine({'transcribe_engine': 'bogus::groq'}) == 'local'

    def test_resolve_asr_provider_requires_valid_target(self, monkeypatch):
        """非复合值/非法引擎不查 DB，直接空串；合法复合值交给 override 单点校验。"""
        import main as m
        assert m.resolve_asr_provider({'transcribe_engine': 'cloud_free'}) == ''
        assert m.resolve_asr_provider({'transcribe_engine': 'bogus::groq'}) == ''
        assert m.resolve_asr_provider({}) == ''
        monkeypatch.setattr('services.cloud_asr.resolve_provider_override',
                            lambda engine, provider: provider if engine == 'cloud_free' else '')
        assert m.resolve_asr_provider({'transcribe_engine': 'cloud_free::groq'}) == 'groq'
        assert m.resolve_asr_provider({'transcribe_engine': 'cloud::groq'}) == ''


class TestProxyBypass:
    """PROXY_BYPASS_HOSTS → NO_PROXY 合并（中转域名代理隧道不通时直连）"""

    def test_merge_no_proxy_dedup_keep_order(self):
        import main as m
        assert m.merge_no_proxy('', ['a.com']) == 'a.com'
        assert m.merge_no_proxy('localhost, a.com', ['a.com', 'b.com']) == 'localhost,a.com,b.com'
        assert m.merge_no_proxy('x', ['', '  ', None]) == 'x'
        assert m.merge_no_proxy(None, []) == ''

    def test_apply_proxy_bypass_hosts_merges_env(self, monkeypatch):
        # Windows 的 os.environ 对大小写不敏感（NO_PROXY/no_proxy 同键），勿做跨写法删除断言
        import main as m
        monkeypatch.setenv('NO_PROXY', 'localhost,127.0.0.1')
        monkeypatch.setattr(m.config, 'PROXY_BYPASS_HOSTS', ['relay.example.com', 'relay.example.com'])
        m.apply_proxy_bypass_hosts()
        assert 'localhost,127.0.0.1' in os.environ['NO_PROXY']
        assert 'relay.example.com' in os.environ['NO_PROXY']

    def test_apply_proxy_bypass_hosts_noop_when_empty(self, monkeypatch):
        import main as m
        monkeypatch.setenv('NO_PROXY', 'localhost')
        monkeypatch.setattr(m.config, 'PROXY_BYPASS_HOSTS', [])
        m.apply_proxy_bypass_hosts()
        assert os.environ['NO_PROXY'] == 'localhost'


class TestTokenUsageHistoryLimit:
    """`/api/token-usage/history` 的 limit 必须有上下界（2026-10-13 修复 P1-7）。

    此前签名是裸 `int`，而 SQLite 的 `LIMIT -1` **等于无上限**——`?limit=-1`
    会把整张 token_usage 表拉进内存并全量返回（实测 SQLite 语义确认）。
    全仓其它分页端点（list_jobs / search_transcripts）都用 Query(ge/le) 限住，
    这里此前是唯一例外。
    """

    @pytest.fixture
    def http_client(self):
        from fastapi.testclient import TestClient
        from main import app
        # 不用 with 上下文：跳过 startup（DB 恢复/清理任务），路由 import 期已注册完
        return TestClient(app, client=('127.0.0.1', 50000))

    @pytest.mark.parametrize("bad", [-1, 0, 10_000_000])
    def test_rejects_out_of_range(self, http_client, bad):
        r = http_client.get("/api/token-usage/history", params={"limit": bad})
        assert r.status_code == 422, f"limit={bad} 必须被 422 拒绝"

    def test_accepts_default_and_valid_limits(self, http_client):
        """加上界不能把正常调用挡掉。"""
        assert http_client.get("/api/token-usage/history").status_code == 200
        assert http_client.get("/api/token-usage/history", params={"limit": 1}).status_code == 200
        assert http_client.get("/api/token-usage/history", params={"limit": 500}).status_code == 200
