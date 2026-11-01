"""批量 URL 编排的有界并发（2026-11-01）。

背景：批量原先严格串行（2026-09-08 为躲 B站风控），代价是 9 个 60 分钟视频
跑了 43 分钟（实测批次 7e9c5973）。改为有界并发后必须钉死三件事：
1. `BATCH_CONCURRENCY` 的解析与钳制（1 = 回退严格串行，>4 一律收敛到 4）；
2. 并发确实发生（并发度 > 1 时同时在飞的任务数 > 1），且不超过上限；
3. 单个子任务异常不拖垮整批，取消仍然上抛。
"""
import asyncio
from unittest.mock import patch

import pytest

from routers.jobs_batch import _batch_concurrency, _run_batch


class TestBatchConcurrencyConfig:
    def test_default_is_two(self, monkeypatch):
        monkeypatch.delenv('BATCH_CONCURRENCY', raising=False)
        assert _batch_concurrency() == 2

    def test_env_override(self, monkeypatch):
        monkeypatch.setenv('BATCH_CONCURRENCY', '3')
        assert _batch_concurrency() == 3

    def test_clamped_to_one_min(self, monkeypatch):
        monkeypatch.setenv('BATCH_CONCURRENCY', '0')
        assert _batch_concurrency() == 1

    def test_clamped_to_four_max(self, monkeypatch):
        monkeypatch.setenv('BATCH_CONCURRENCY', '99')
        assert _batch_concurrency() == 4

    def test_invalid_value_falls_back_to_two(self, monkeypatch):
        monkeypatch.setenv('BATCH_CONCURRENCY', 'abc')
        assert _batch_concurrency() == 2


class TestRunBatch:
    @staticmethod
    def _recorder():
        """返回 (start_job 假实现, 状态 dict)：记录在飞峰值与启动顺序。"""
        state = {'in_flight': 0, 'peak': 0, 'started': [], 'order': []}

        def fake_start_job(job_id):
            state['in_flight'] += 1
            state['peak'] = max(state['peak'], state['in_flight'])
            state['started'].append(job_id)

            async def _task():
                try:
                    await asyncio.sleep(0.02)
                    state['order'].append(job_id)
                finally:
                    state['in_flight'] -= 1
            return asyncio.create_task(_task())

        return fake_start_job, state

    @pytest.mark.asyncio
    async def test_serial_mode_never_overlaps(self, monkeypatch):
        """BATCH_CONCURRENCY=1 → 逐字节恢复旧行为（一次只跑一个）。"""
        monkeypatch.setenv('BATCH_CONCURRENCY', '1')
        fake, state = self._recorder()
        with patch('main.start_job', fake):
            await _run_batch(['a', 'b', 'c'])

        assert state['peak'] == 1
        assert state['order'] == ['a', 'b', 'c']

    @pytest.mark.asyncio
    async def test_bounded_parallel_actually_overlaps(self, monkeypatch):
        """默认 2：确实并发，且峰值不超过上限。"""
        monkeypatch.setenv('BATCH_CONCURRENCY', '2')
        fake, state = self._recorder()
        with patch('main.start_job', fake):
            await _run_batch(['a', 'b', 'c', 'd', 'e'])

        assert state['peak'] == 2
        assert sorted(state['order']) == ['a', 'b', 'c', 'd', 'e']

    @pytest.mark.asyncio
    async def test_failure_does_not_abort_batch(self, monkeypatch):
        """单个子任务异常 → 其余照常跑完（保留既有「继续下一个」语义）。"""
        monkeypatch.setenv('BATCH_CONCURRENCY', '2')
        done = []

        def fake_start_job(job_id):
            async def _task():
                if job_id == 'boom':
                    raise RuntimeError('boom')
                done.append(job_id)
            return asyncio.create_task(_task())

        with patch('main.start_job', fake_start_job):
            await _run_batch(['ok1', 'boom', 'ok2'])

        assert sorted(done) == ['ok1', 'ok2']

    @pytest.mark.asyncio
    async def test_cancellation_propagates(self, monkeypatch):
        """取消编排本身必须上抛，不能被 except Exception 吞成"继续下一个"。"""
        monkeypatch.setenv('BATCH_CONCURRENCY', '2')

        def fake_start_job(job_id):
            async def _task():
                raise asyncio.CancelledError()
            return asyncio.create_task(_task())

        with patch('main.start_job', fake_start_job):
            with pytest.raises(asyncio.CancelledError):
                await _run_batch(['a'])
