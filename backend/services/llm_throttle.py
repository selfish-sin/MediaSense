"""LLM 调用的 provider 级闸门：在飞上限 + 429 冷却降权。

**为什么需要（2026-11-01 实测）**：追问首选 `阶跃星辰 step-5-preview` 直接返回
`429 concurrency reached, current: 6, limit: 5` —— 这个并发是**账号/Key 级**的，
第三方中转或多人共用同一 Key 时我们既看不见也控制不了「别人占了多少」。
我们只做两件能控制的事：

1. **不主动把上限打穿**：同 host 的在飞请求数有闸（`LLM_INFLIGHT_PER_HOST`）。
   此前 job 并发 2 × 批量并发 2 × 分批并发 2 叠起来，对同一 provider 最多能同时
   压上 8 路，而多数中转的账号级上限只有 4~5 —— 等于自己在制造 429。
2. **撞过一次就短期降权**：命中的 host 进冷却窗（`LLM_429_COOLDOWN`），候选解析
   时排到最后。不丢弃（仍要能兜底），只是不再让每次追问都先白撞一次 429
   （实测那次白等了 1 分 43 秒才换到可用模型）。

**粒度取 endpoint 的 host**：provider 按 Key/网关计并发，我们拿不到 Key 维度的
并发统计，host 是最接近且不会误伤的粒度（同 host 多模型的配额通常也共享）。

**不介入**：建连失败 / 超时 / 5xx 不算 429，不触发冷却——它们各自有重试或兜底，
把网络抖动也当成配额耗尽会让整套降权机制失去意义。
"""
from __future__ import annotations

import asyncio
import functools
import logging
import os
import time
from contextlib import asynccontextmanager
from typing import Dict, Iterable, List, Optional
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

# 同 host 在飞上限；0 = 关闭闸门（回到"上层并发多大就压多大"）
_DEFAULT_INFLIGHT = 4
# 429 后的冷却秒数；0 = 关闭降权
_DEFAULT_COOLDOWN = 60.0


def _inflight_limit() -> int:
    """每次读 env（测试与运维都要能热改，别在导入期定死）。"""
    try:
        raw = os.getenv('LLM_INFLIGHT_PER_HOST')
        return max(0, int(raw)) if raw is not None else _DEFAULT_INFLIGHT
    except (TypeError, ValueError):
        return _DEFAULT_INFLIGHT


def _cooldown_seconds() -> float:
    try:
        raw = os.getenv('LLM_429_COOLDOWN')
        return max(0.0, float(raw)) if raw is not None else _DEFAULT_COOLDOWN
    except (TypeError, ValueError):
        return _DEFAULT_COOLDOWN


def host_of(endpoint: str) -> str:
    """endpoint → provider 标识（host:port）。取不到时退回整串，保证 key 稳定。"""
    try:
        netloc = urlparse(endpoint or '').netloc
    except ValueError:
        netloc = ''
    return netloc or (endpoint or '')


# host → Semaphore（懒创建）；host → 冷却截止时间（monotonic）
_semaphores: Dict[str, asyncio.Semaphore] = {}
_semaphore_limit: Dict[str, int] = {}
_cooldown_until: Dict[str, float] = {}


def _semaphore(host: str) -> Optional[asyncio.Semaphore]:
    limit = _inflight_limit()
    if limit <= 0:
        return None
    sem = _semaphores.get(host)
    # env 改了就以新上限重建（旧信号量上的等待者不受影响，只是不再接收新请求）
    if sem is None or _semaphore_limit.get(host) != limit:
        sem = asyncio.Semaphore(limit)
        _semaphores[host] = sem
        _semaphore_limit[host] = limit
    return sem


@asynccontextmanager
async def guard(endpoint: str):
    """同 host 在飞闸门。**必须覆盖整段流式读取**——provider 侧按连接是否结束计数。"""
    sem = _semaphore(host_of(endpoint))
    if sem is None:
        yield
        return
    await sem.acquire()
    try:
        yield
    finally:
        sem.release()


def limited(endpoint_of):
    """函数级装饰器：被装饰的协程整体占用一个同 host 名额。

    用装饰器而不是在函数体里 `async with guard(...)`，是为了避免为了加一层作用域
    去重排几十行流式解析代码的缩进（那里每行都有注释说明，动缩进风险远大于收益）。
    装饰对象必须是"一次完整请求"粒度的协程，比如 `_call_ai` / `_post_chat_once`。

    `endpoint_of(*args, **kwargs) -> endpoint`：从入参里取 endpoint。
    """
    def decorator(fn):
        @functools.wraps(fn)
        async def wrapper(*args, **kwargs):
            try:
                endpoint = endpoint_of(*args, **kwargs)
            except Exception:  # 取不到 endpoint 就不闸（宁可放过，不可因闸门本身报错）
                endpoint = ''
            async with guard(endpoint):
                return await fn(*args, **kwargs)

        return wrapper

    return decorator


def note_unusable(endpoint: str, reason: str = '', retry_after=None) -> None:
    """记一次「这个渠道当前不可用」：进冷却窗，候选解析时排到最后。

    ★ 不只 429（2026-11-01 追加）：近 7 天 30 次换模型事件里 **30 次都是默认模型
      minimax 返回空内容**（思考型模型只吐 reasoning 就正常结束流）。这类"200 但零正文"
      与 429 是同一性质——短期内再打它一次还是同样的结果，却让每个任务/每次追问
      都先白撞一遍。把它一并纳入降权，才是"不用人工维护顺序"的做法。
    """
    host = host_of(endpoint)
    cooldown = _cooldown_seconds()
    if cooldown <= 0:
        return
    wait = cooldown
    # 服务端给了 Retry-After 就按它来（通常比我们的默认值更准）
    try:
        if retry_after is not None:
            wait = max(cooldown, float(retry_after))
    except (TypeError, ValueError):
        pass
    until = time.monotonic() + wait
    if until > _cooldown_until.get(host, 0.0):
        _cooldown_until[host] = until
        why = f'（{reason[:60]}）' if reason else ''
        logger.warning(f'LLM 渠道降权：{host} 冷却 {wait:.0f}s{why}（后续候选排到末位）')


def note_rate_limited(endpoint: str, retry_after=None) -> None:
    """记一次 429（含 body 里的配额错误）：语义同 `note_unusable`。"""
    note_unusable(endpoint, 'HTTP 429', retry_after=retry_after)


def cooling_remaining(endpoint: str) -> float:
    """该 endpoint 所属 host 还剩多少秒冷却；0 表示可用。"""
    remain = _cooldown_until.get(host_of(endpoint), 0.0) - time.monotonic()
    return remain if remain > 0 else 0.0


def rank_candidates(candidates: Iterable[str], endpoint_of) -> List[str]:
    """把冷却中的 host 排到末尾（稳定排序，其余相对顺序一字不动）。

    `endpoint_of(model_key) -> endpoint`：由调用方提供（候选解析点持有 DB 会话）。
    ★ 只降权、不剔除——兜底环的意义就是"总能试到一个"，剔除会让唯一可用模型消失。
    """
    items = list(candidates)
    if _cooldown_seconds() <= 0 or not items:
        return items
    hot: List[str] = []
    cold: List[str] = []
    for key in items:
        try:
            endpoint = endpoint_of(key)
        except Exception:  # 查不到模型的 endpoint 不要因此改变顺序
            endpoint = ''
        (cold if endpoint and cooling_remaining(endpoint) > 0 else hot).append(key)
    return hot + cold


def snapshot() -> Dict[str, object]:
    """运维/测试用：当前冷却中的 host 与剩余秒数。"""
    now = time.monotonic()
    return {
        'cooling': {
            host: round(until - now, 1)
            for host, until in _cooldown_until.items()
            if until > now
        },
        'inflight_limit': _inflight_limit(),
        'cooldown_seconds': _cooldown_seconds(),
    }


def reset() -> None:
    """测试用：清掉全部闸门与冷却（模块级单例，跨用例会互相污染）。"""
    _semaphores.clear()
    _semaphore_limit.clear()
    _cooldown_until.clear()
