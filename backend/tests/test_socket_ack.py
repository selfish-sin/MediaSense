"""Socket 事件的 ack 回包（2026-11-02）

背景：`continue_summary` 此前是 fire-and-forget —— 前端 emit 后立刻把界面切成「总结中」，
连接抖动 / 任务已超时离开预览态 / job_id 打错时，界面都会谎报已确认。
现在 handler 返回 dict，前端拿到回执再改状态；这里锁住两条契约：
  1) 只有真的在等着确认（`_preview_events` 里有这个任务）才回 ok=True；
  2) 不在预览态时回 ok=False + 可行动原因，绝不假装成功。
"""
import asyncio

import socket_handlers


class _FakeSio:
    """只实现 register_socket_events 需要的 `on` 装饰器"""

    def __init__(self):
        self.handlers = {}

    def on(self, event):
        def decorator(fn):
            self.handlers[event] = fn
            return fn
        return decorator


def _handlers():
    sio = _FakeSio()
    socket_handlers.register_socket_events(sio)
    return sio.handlers


def test_continue_summary_acks_false_when_not_waiting():
    handlers = _handlers()
    res = asyncio.run(handlers['continue_summary']('sid', {'job_id': 'no-such-job'}))
    assert res == {
        'ok': False,
        'error': '该任务已不在等待确认（可能已超时自动继续、已被取消或已开始总结）',
    }


def test_continue_summary_acks_false_without_job_id():
    handlers = _handlers()
    res = asyncio.run(handlers['continue_summary']('sid', {}))
    assert res['ok'] is False
    assert '任务 ID' in res['error']


def test_continue_summary_acks_true_and_wakes_waiter():
    handlers = _handlers()
    event = asyncio.Event()
    socket_handlers._preview_events['job-ack'] = event
    try:
        res = asyncio.run(handlers['continue_summary']('sid', {'job_id': 'job-ack'}))
        assert res == {'ok': True}
        assert event.is_set()
    finally:
        socket_handlers.pop_preview_event('job-ack')


def test_continue_summary_persists_edited_text():
    handlers = _handlers()
    event = asyncio.Event()
    socket_handlers._preview_events['job-edit'] = event
    try:
        from unittest.mock import patch
        with patch('db.job_repo.update_job') as mock_update:
            res = asyncio.run(handlers['continue_summary'](
                'sid', {'job_id': 'job-edit', 'edited_text': '改过的转录'}))
        assert res == {'ok': True}
        mock_update.assert_called_once_with('job-edit', edited_preview_text='改过的转录')
    finally:
        socket_handlers.pop_preview_event('job-edit')
