"""任务运行日志（job_logs）仓储 + 契约测试。

钉死 2026-10-29 引入的行为：
- `emit_log` 单点落库（推送失败也不丢），历史详情页据此回看
- 分页（before_id）返回页内正序、has_more 正确
- 重试轮次 run_no 递增，两轮日志可区分
- 上限裁剪只删最旧，保留最近 KEEP_LIMIT 条
- 删除任务连带清日志（`delete_job` 的手工子表清单）
"""
import asyncio

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from db import job_log_repo


@pytest.fixture(autouse=True)
def _clean_run_state():
    job_log_repo._run_state.clear()
    yield
    job_log_repo._run_state.clear()


def _append_many(job_id, count):
    for i in range(count):
        job_log_repo.append(job_id, f'line{i}')


class TestRepository:
    def test_append_and_order(self, db_path):
        _append_many('j1', 3)
        data = job_log_repo.get_logs('j1')
        assert [line['msg'] for line in data['lines']] == ['line0', 'line1', 'line2']
        assert data['total'] == 3
        assert data['has_more'] is False

    def test_empty_job_returns_empty(self, db_path):
        data = job_log_repo.get_logs('nope')
        assert data['lines'] == []
        assert data['total'] == 0
        assert data['has_more'] is False

    def test_pagination_before_id(self, db_path):
        _append_many('j1', 5)
        page1 = job_log_repo.get_logs('j1', limit=2)
        assert [line['msg'] for line in page1['lines']] == ['line3', 'line4']
        assert page1['has_more'] is True

        page2 = job_log_repo.get_logs('j1', limit=2, before_id=page1['lines'][0]['id'])
        assert [line['msg'] for line in page2['lines']] == ['line1', 'line2']
        assert page2['has_more'] is True

        page3 = job_log_repo.get_logs('j1', limit=2, before_id=page2['lines'][0]['id'])
        assert [line['msg'] for line in page3['lines']] == ['line0']
        assert page3['has_more'] is False

    def test_begin_run_increments_and_tags_lines(self, db_path):
        assert job_log_repo.begin_run('j1') == 1
        job_log_repo.append('j1', 'first run')
        assert job_log_repo.begin_run('j1') == 2
        job_log_repo.append('j1', 'second run')

        lines = job_log_repo.get_logs('j1')['lines']
        assert [(line['run'], line['msg']) for line in lines] == [
            (1, 'first run'),
            (2, 'second run'),
        ]

    def test_prune_keeps_latest(self, db_path, monkeypatch):
        monkeypatch.setattr(job_log_repo, 'KEEP_LIMIT', 3)
        _append_many('j1', 5)
        assert job_log_repo.prune('j1') == 2
        data = job_log_repo.get_logs('j1')
        assert data['total'] == 3
        assert [line['msg'] for line in data['lines']] == ['line2', 'line3', 'line4']

    def test_prune_noop_when_under_limit(self, db_path):
        _append_many('j1', 2)
        assert job_log_repo.prune('j1', keep=10) == 0

    def test_long_message_truncated(self, db_path):
        job_log_repo.append('j1', 'x' * 5000)
        line = job_log_repo.get_logs('j1')['lines'][0]
        assert len(line['msg']) <= 2001
        assert line['msg'].endswith('…')

    def test_blank_message_skipped(self, db_path):
        job_log_repo.append('j1', '   ')
        job_log_repo.append('j1', '')
        assert job_log_repo.get_logs('j1')['total'] == 0

    def test_delete_logs(self, db_path):
        _append_many('j1', 3)
        assert job_log_repo.delete_logs('j1') == 3
        assert job_log_repo.get_logs('j1')['total'] == 0


class TestEmitLogHook:
    def test_emit_log_persists_before_push(self, db_path):
        class FakeSio:
            def __init__(self):
                self.events = []

            def emit(self, event, payload):
                self.events.append((event, payload))

        import socket_handlers

        sio = FakeSio()
        asyncio.run(socket_handlers.emit_log(sio, 'j1', '✅ 下载完成'))
        assert sio.events[0][0] == 'log'
        lines = job_log_repo.get_logs('j1')['lines']
        assert [line['msg'] for line in lines] == ['✅ 下载完成']

    def test_push_failure_does_not_lose_log(self, db_path):
        class BrokenSio:
            def emit(self, event, payload):
                raise RuntimeError('socket down')

        import socket_handlers

        with pytest.raises(RuntimeError):
            asyncio.run(socket_handlers.emit_log(BrokenSio(), 'j1', '仍在库里'))
        assert job_log_repo.get_logs('j1')['total'] == 1


class TestApiContract:
    @pytest.fixture
    def client(self, monkeypatch):
        app = FastAPI()
        from routers.jobs import router as jobs_router
        app.include_router(jobs_router, prefix='/api/jobs')
        monkeypatch.setattr('routers.jobs.get_job', lambda jid: {'id': jid} if jid == 'j1' else None)
        return TestClient(app, client=('127.0.0.1', 50000))

    def test_returns_lines_and_meta(self, db_path, client):
        _append_many('j1', 2)
        body = client.get('/api/jobs/j1/logs').json()
        assert [line['msg'] for line in body['lines']] == ['line0', 'line1']
        assert body['total'] == 2
        assert body['keep_limit'] >= 1

    def test_missing_job_404(self, db_path, client):
        assert client.get('/api/jobs/other/logs').status_code == 404

    def test_limit_bounds_rejected(self, db_path, client):
        assert client.get('/api/jobs/j1/logs', params={'limit': 0}).status_code == 422
        assert client.get('/api/jobs/j1/logs', params={'limit': 1001}).status_code == 422
        assert client.get('/api/jobs/j1/logs', params={'before_id': 0}).status_code == 422

    def test_old_job_without_logs_returns_empty(self, db_path, client):
        body = client.get('/api/jobs/j1/logs').json()
        assert body['lines'] == [] and body['total'] == 0


class TestDeleteCleansLogs:
    def test_delete_job_removes_logs(self, db_path):
        from db.job_repo import create_job, delete_job

        job_id = create_job('text', input_text='hello')
        _append_many(job_id, 2)
        assert job_log_repo.get_logs(job_id)['total'] == 2

        assert delete_job(job_id, delete_files=False) is True
        assert job_log_repo.get_logs(job_id)['total'] == 0
