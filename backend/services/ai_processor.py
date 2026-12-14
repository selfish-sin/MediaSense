"""
YouTube Tool V2 - AI 处理服务
核心：标准AI总结 + 自动打标签 + Token统计
使用 httpx AsyncClient 替代旧代码的 requests.post
"""
import asyncio
import json
import logging
import os
import re
import time
from typing import Optional, Tuple, Dict, Any, List

import httpx

from config import DEFAULT_MODEL
from db.model_repo import (get_model_by_key, get_default_model_key, NO_MODEL_HINT,
                           model_display_label)
from db.database import get_connection
from services import ai_cache
from services import llm_throttle
from services.prompts import (
    SUMMARY_PROMPTS, build_prompt_vars,
)
from services.httpx_errors import describe_http_error

logger = logging.getLogger(__name__)

# ★ 流读取期间的**时间型**取消轮询间隔（秒）：
#   取消检查原挂在「每 20 个正文 token / 每 20 片 reasoning」上，端点连上却不吐字
#   （半死连接）时零 token → 检查永不触发，用户点了取消要等满 4 次重试（分钟级）
#   才响应。流循环里改成按时间兜底：距上次检查超过这个间隔就查一次。
CANCEL_POLL_INTERVAL = 1.0

# 单轮（一次 HTTP 流）总超时默认值，由调用方按场景下调/上调（不再硬编码在 wait_for 里）
# ★ 这个值也是追问（chat）侧的默认口径，不要改；总结侧另有更宽的上限。
DEFAULT_ROUND_TIMEOUT = 600.0

# 总结侧单轮流硬上限（2026-12-11）：慢模型深度/分章总结在 600s 内只能吐半截，
# 硬切后整份结果被丢弃（实测 4930f2d1：600s 吐 3944 token 后失败）。
# 默认 1500s，低于 main.py 的整体外壳；env 可调，过小/非法回退默认。
DEFAULT_SUMMARY_ROUND_TIMEOUT = 1500.0
# 流式空闲超时：连续这么久没收到任何一行（含 keep-alive / reasoning）就判半死连接。
# 与硬上限配合：持续吐字的慢模型不杀，卡住不动的快速失败。
DEFAULT_STREAM_IDLE_TIMEOUT = 120.0
# main.py 里 ai_process 的整体外壳（多批 + 汇总可能各用一次单轮预算）。
DEFAULT_SUMMARY_TOTAL_TIMEOUT = 3600.0


def _env_timeout(name: str, default: float, minimum: float,
                 allow_disable: bool = False) -> float:
    """读取超时类 env；非法/过小回退默认，不让配置错误打断任务。

    allow_disable=True 时显式 0/负值表示关闭该检测（仅空闲检测支持）。
    """
    try:
        raw = os.environ.get(name, '')
        value = float(raw) if raw not in ('', None) else default
    except (TypeError, ValueError):
        return default
    if allow_disable and value <= 0:
        return 0.0
    if value < minimum:
        return default
    return value


def summary_round_timeout() -> float:
    """总结侧单轮硬上限（函数内读 env，改配置无需重启）。"""
    return _env_timeout('AI_SUMMARY_ROUND_TIMEOUT_SECONDS',
                        DEFAULT_SUMMARY_ROUND_TIMEOUT, 30.0)


def stream_idle_timeout() -> float:
    """流式空闲上限（env 显式 <=0 关闭空闲检测）。"""
    return _env_timeout('AI_STREAM_IDLE_TIMEOUT_SECONDS',
                        DEFAULT_STREAM_IDLE_TIMEOUT, 5.0, allow_disable=True)


def summary_total_timeout() -> float:
    """总结整体外壳（多批/汇总共用），低于 60s 视为误配回退默认。"""
    return _env_timeout('AI_SUMMARY_TOTAL_TIMEOUT_SECONDS',
                        DEFAULT_SUMMARY_TOTAL_TIMEOUT, 60.0)


class StreamIdleTimeout(TimeoutError):
    """连接还开着但长时间不吐任何行：与整体超时区分，文案才能指向根因。"""

    def __init__(self, idle_seconds: float):
        super().__init__(f'流式空闲超过 {idle_seconds:g}s')
        self.idle_seconds = idle_seconds


def ai_batch_concurrency() -> int:
    """同一任务内「分批/分块」的 AI 并发数（`AI_BATCH_CONCURRENCY`，默认 2，钳制 1~4）。

    ★ 2026-11-01：AI 总结占单任务总耗时约 60%（实测：60 分钟视频 362s 里 ~219s 在
      等一次流式吐 2 万字），而分批阈值 80000 字让 2 万字转写永远走单路串行。
      有界并发让"切块"不再只是为了塞进上下文，也成为提速手段。
    ★ 上限 4：再多是 provider 限流（429）的净伤害——失败重试比排队更慢。
      1 = 逐字节恢复旧串行行为（回滚开关）。
    ★ 函数内读 env：测试/运维改环境变量后立刻生效，不需要重载模块。
    """
    try:
        raw = int(os.environ.get('AI_BATCH_CONCURRENCY', '2'))
    except (TypeError, ValueError):
        raw = 2
    return max(1, min(4, raw))


class BatchChunkFailed(Exception):
    """并行分批中某一批返回失败哨兵。

    并行时不能就地抛出（其余在飞批次还在跑，就地抛会留下未 await 的 task），
    因此携带批号/哨兵/已消耗 token，由 gather 之后统一汇总成一条可行动错误。
    """

    def __init__(self, index: int, content: str, in_tok: int = 0, out_tok: int = 0):
        super().__init__(f'batch {index + 1} failed')
        self.index = index
        self.content = content
        self.in_tok = in_tok
        self.out_tok = out_tok


def _usage_of(usage_state: Optional[dict]) -> Tuple[int, int]:
    """从调用方传入的 usage_state 读回本次调用已累计的 (in_tok, out_tok)。"""
    if not usage_state:
        return 0, 0
    return int(usage_state.get('in_tok') or 0), int(usage_state.get('out_tok') or 0)


class TaskCancelledError(Exception):
    """任务被用户取消时抛出的异常"""
    pass


class OutputTruncatedError(RuntimeError):
    """输出被 max_tokens 截断，正文为空（2026-11-01）。

    ★ 与"渠道不可用"不是一回事：这是**本侧预算**给的太小（思考型模型的 reasoning
      也计入 max_tokens），换模型往往同样被截断。因此：
      - 兜底环照常换下一个候选（换到预算敏感度低的模型可能就能出正文）；
      - 但**不给该渠道记降权**，否则我们自己配错一次就把好模型拉黑 60s。
    """


def _check_cancelled(job_id: str):
    """检查任务是否已被取消，是则抛出 TaskCancelledError"""
    if job_id:
        from socket_handlers import check_cancelled
        if check_cancelled(job_id):
            raise TaskCancelledError(f"任务 {job_id} 已被用户取消")


async def _iter_lines_with_idle(raw_lines, idle_seconds: float, job_id: str):
    """逐行读流，兼顾「取消要快」和「慢模型不能被误杀」。

    ★ 原实现直接用 `async for line in resp.aiter_lines()`：既没有空闲判定，
      流一行不发时取消检查也等不到下一行。这里每次最多等 CANCEL_POLL_INTERVAL
      就在**独立 task** 上收一行（不反复取消 `__anext__`，避免损坏流迭代器），
      期间按时间查取消；连续 idle_seconds 没有任何行才抛 StreamIdleTimeout。
    """
    iterator = raw_lines.__aiter__()
    line_task = asyncio.create_task(iterator.__anext__())
    last_line_at = time.monotonic()
    last_cancel_check = last_line_at
    try:
        while True:
            done, _ = await asyncio.wait({line_task}, timeout=CANCEL_POLL_INTERVAL)
            now = time.monotonic()
            if now - last_cancel_check >= CANCEL_POLL_INTERVAL:
                last_cancel_check = now
                _check_cancelled(job_id)
            if line_task in done:
                try:
                    line = line_task.result()
                except StopAsyncIteration:
                    return
                last_line_at = time.monotonic()
                # 取下一行的动作先挂上：消费当前行时网络等待并行进行
                line_task = asyncio.create_task(iterator.__anext__())
                yield line
            elif idle_seconds > 0 and now - last_line_at >= idle_seconds:
                raise StreamIdleTimeout(idle_seconds)
    finally:
        if not line_task.done():
            line_task.cancel()
        await asyncio.gather(line_task, return_exceptions=True)


def _build_headers(model_cfg: Dict[str, Any]) -> Dict[str, str]:
    """构建API请求头"""
    headers = {'Content-Type': 'application/json'}
    auth_type = model_cfg.get('auth_type', 'bearer')
    api_key = model_cfg.get('api_key', '')
    if auth_type == 'bearer' and api_key:
        headers['Authorization'] = f"Bearer {api_key}"
    elif auth_type == 'direct' and api_key:
        headers['Authorization'] = api_key
    return headers


def _client_verify(model_cfg: Dict[str, Any]) -> bool:
    """模型配置勾选 skip_ssl_verify（自签名证书/IP 直连中转）时关闭 httpx 证书校验"""
    return not bool(model_cfg.get('skip_ssl_verify'))


# ============ 核心 AI 调用 ============

async def _emit_cached_content(
    cached: Dict[str, Any],
    sio=None,
    job_id: str = '',
    round_label: str = '',
    final: bool = True,
    state: Optional[dict] = None,
) -> Tuple[str, int, int]:
    """缓存命中：把上次结果按流式的姿势推给前端（分片 + 让出事件循环），
    行为与真实流一致（前端 token 累积 + 末尾校准），但不产生任何 token 消耗。"""
    content = cached.get('content', '')
    if state is not None:
        state['emitted'] = bool(content)
        state['content'] = content
    if sio and content:
        from socket_handlers import emit_ai_token, emit_log
        await emit_log(sio, job_id,
                       f"⚡ AI 缓存命中（{cached.get('model') or '未知模型'}，"
                       f"{cached.get('created_at', '')} 生成）——相同内容直接复用上次结果，不重复调用")
        step = 240
        for i in range(0, len(content), step):
            _check_cancelled(job_id)
            await emit_ai_token(sio, job_id, content[i:i + step], done=False)
            await asyncio.sleep(0)  # 让出事件循环，socket 有机会刷出
        if final:
            await emit_ai_token(sio, job_id, content, done=True)
    if round_label:
        logger.info(f'[{job_id}] {round_label} 完成（AI 缓存命中，token 消耗 0）')
    return content, 0, 0


@llm_throttle.limited(lambda model_cfg, *a, **kw: (model_cfg or {}).get('endpoint', ''))
async def _call_ai(
    model_cfg: Dict[str, Any],
    prompt: str,
    timeout: float = 120.0,
    sio=None,
    job_id: str = '',
    round_label: str = '',
    final: bool = True,
    max_retries: int = 3,
    state: Optional[dict] = None,
    bypass_cache: bool = False,
    usage_state: Optional[dict] = None,
    round_timeout: float = DEFAULT_ROUND_TIMEOUT,
    idle_timeout: Optional[float] = None,
) -> Tuple[str, int, int]:
    """单次AI调用（支持流式输出+批量推送+断连重试），返回(content, input_tokens, output_tokens)

    max_retries: 流式断连时最大重试次数（指数退避: 2s → 4s → 8s）
    round_timeout: 单轮流的总超时（默认 600s）；多次重试各自适用本值。
    idle_timeout: 连续多久没有任何流行就判半死连接（None=读 env，<=0 关闭）。

    ★ state（可选出参，2026-10-05）：调用方传入可变 dict，本函数回填
      - state['emitted']: 本次调用是否已经向前端推送过正文 token
      - state['content']: 成功时的完整正文
      兜底编排（_call_ai_with_fallback）据此执行"只在一字未吐时才换模型"——
      已经吐字再换模型会让前端出现「A 的半截 + B 的完整」的混血文档。

    ★ usage_state（可选出参，2026-10-13）：调用方传入可变 dict，本函数在**流读取
      过程中**就把已累计的 usage 回填（usage_state['in_tok']/['out_tok']）。
      失败分支（超时/断连）会直接返回这批真实数值而不是 0：此前协程被丢弃时
      局部变量一起消失，token_usage 表系统性少记，真实账单高于系统显示。
      换候选重跑时把本 dict 传给下一次调用即可跨候选累计。

    ★ AI 结果缓存（2026-10-06）：默认开启；键 = endpoint+model_id+temperature+max_tokens+prompt。
      命中直接复用上次成功结果（token 消耗 0）；bypass_cache=True 跳过（显式重跑语义）。
      只有成功且非空的结果入池——失败/零输出下次仍是真重试。
    """
    # 重试安全必须由本次调用维护，不能依赖调用方是否需要 state 出参。
    if state is None:
        state = {}
    state['emitted'] = False
    state['content'] = ''
    idle = stream_idle_timeout() if idle_timeout is None else idle_timeout
    headers = _build_headers(model_cfg)
    payload = {
        "model": model_cfg.get('model_id', model_cfg.get('key', DEFAULT_MODEL)),
        "messages": [{"role": "user", "content": prompt}],
        "temperature": model_cfg.get('temperature', 0.3),
        "stream": True,  # 启用流式输出
    }
    max_tokens = model_cfg.get('max_tokens')
    if max_tokens:
        payload["max_tokens"] = max_tokens

    # ★ AI 结果缓存：命中即复用（2026-10-06）
    cache_key = ''
    if prompt:
        cache_key = ai_cache.make_key(
            'llm', model_cfg.get('endpoint', ''),
            model_cfg.get('model_id', model_cfg.get('key', '')),
            payload.get('temperature', 0.3), max_tokens or '', prompt,
        )
        cached = None if bypass_cache else ai_cache.cache_get(cache_key)
        if cached:
            return await _emit_cached_content(
                cached, sio=sio, job_id=job_id, round_label=round_label,
                final=final, state=state,
            )

    try:
        async def _stream():
            """在带总超时的协程内完成流式读取，避免 API 半死不活时永久挂起"""
            # ★ 断连重试会把整段重跑一遍：前几次尝试已经烧掉的 token 必须计入本次
            #   返回，否则「重试成功」只记最后一轮的量，账单仍然对不上。
            #   每次进入 _stream 都重新读基线（上次尝试已把用量写进 usage_state）。
            prior_in, prior_out = _usage_of(usage_state)
            content_parts = []
            in_tok = 0
            out_tok = 0
            token_count = 0
            reasoning_count = 0
            emitted_chars = 0
            last_cancel_check = time.monotonic()

            def _sync_usage():
                """把本次尝试已累计的 token 立刻回填到调用方的 usage_state。
                失败分支的协程会被丢弃，局部变量随之消失——不回填等于漏记账。
                没收到 usage 时按已吐字符数粗估（与成功路径 len//2 同一口径）。"""
                if usage_state is None:
                    return
                usage_state['in_tok'] = prior_in + in_tok
                usage_state['out_tok'] = prior_out + (out_tok or emitted_chars // 2)

            # ★ 批量推送缓冲区：每 BATCH_TOKENS 个 token 或每 BATCH_INTERVAL 秒发送一次
            _BATCH_TOKENS = 10
            _BATCH_INTERVAL = 0.05  # 50ms
            token_buffer = []
            thinking_buffer = []
            last_flush_time = time.monotonic()
            batch_flush_count = 0
            # ★ 流结束状态（2026-12-13）：此前完全不看 finish_reason / [DONE]，
            #   半句话（finish_reason=length 或 EOF）也被当成功写缓存（评审 P1-1）。
            finish = {'reason': None, 'done': False}

            async with httpx.AsyncClient(timeout=timeout, verify=_client_verify(model_cfg)) as client:
                async with client.stream("POST", model_cfg['endpoint'], headers=headers, json=payload) as resp:
                    if resp.status_code >= 400:
                        # ★ 流式响应必须先读完整 body，错误处理（describe_http_error）才能读取
                        #   response.text 透出服务端真实原因；否则访问未读的流会抛
                        #   ResponseNotRead（"Attempted to access streaming response content..."），
                        #   把 4xx/5xx 真实原因（如无权访问分组）掩盖成莫名其妙的流错误
                        await resp.aread()
                        # ★ 429 = 账号级并发/配额打满 → 该 host 短期降权（2026-11-01）
                        if resp.status_code == 429:
                            llm_throttle.note_rate_limited(
                                model_cfg['endpoint'],
                                getattr(resp, 'headers', {}).get('retry-after'),
                            )
                    resp.raise_for_status()
                    async for line in _iter_lines_with_idle(resp.aiter_lines(), idle, job_id):
                        # ★ 时间型取消轮询：端点连上却不吐字（半死连接）时零 token，
                        #   挂在 token 计数上的检查永远不触发，用户取消要等满重试才生效。
                        _now = time.monotonic()
                        if _now - last_cancel_check >= CANCEL_POLL_INTERVAL:
                            last_cancel_check = _now
                            _check_cancelled(job_id)
                        if not line.startswith("data: "):
                            continue
                        data_str = line[6:]
                        if data_str.strip() == "[DONE]":
                            finish['done'] = True
                            break
                        try:
                            chunk = json.loads(data_str)
                            # ★ 兼容部分接口（如阿里云 MaaS）发送 choices 为空数组的 usage/keep-alive chunk：
                            #   dict.get(key, default) 只在 key 缺失时返回默认值，choices=[] 时会越界
                            choices = chunk.get('choices') or []
                            delta = choices[0].get('delta', {}) if choices else {}
                            # 结束原因只在最后一片有值；length=被输出上限截断
                            if choices and choices[0].get('finish_reason'):
                                finish['reason'] = choices[0]['finish_reason']
                            text_piece = delta.get('content', '')
                            reasoning_piece = delta.get('reasoning_content', '')
                            if reasoning_piece:
                                reasoning_count += 1
                                # ★ 思考型模型可能连续几分钟只吐 reasoning——取消检查不能
                                #   只挂在正文 token 上（此前思考期取消要等流自然结束才生效，
                                #   实测 d5615485：取消后打标签仍继续烧了一次 API）
                                if reasoning_count % 20 == 0:
                                    _check_cancelled(job_id)
                                if sio:
                                    thinking_buffer.append(reasoning_piece)
                                    if len(thinking_buffer) >= _BATCH_TOKENS:
                                        from socket_handlers import emit_ai_thinking
                                        await emit_ai_thinking(sio, job_id, ''.join(thinking_buffer), done=False)
                                        thinking_buffer = []
                            if text_piece:
                                content_parts.append(text_piece)
                                emitted_chars += len(text_piece)
                                token_count += 1
                                if state is not None:
                                    state['emitted'] = True
                                # ★ 每 20 个 token 检查一次取消标记（避免高频检查影响性能）
                                if token_count % 20 == 0:
                                    _check_cancelled(job_id)
                                # 每片都回填：断连/超时可能发生在任何一片之后
                                _sync_usage()

                                # ★ 批量推送：累积 token，满足条件时批量发送
                                # 注意：前端只认 data.token（字符串），故每次 flush 拼接成字符串发出
                                if sio:
                                    token_buffer.append(text_piece)
                                    now = time.monotonic()
                                    should_flush = (
                                        len(token_buffer) >= _BATCH_TOKENS
                                        or (now - last_flush_time) >= _BATCH_INTERVAL
                                    )
                                    if should_flush:
                                        from socket_handlers import emit_ai_token
                                        await emit_ai_token(sio, job_id, ''.join(token_buffer), done=False)
                                        batch_flush_count += 1
                                        token_buffer = []
                                        last_flush_time = now
                            # 从最后一个 chunk 提取 usage
                            usage = chunk.get('usage')
                            if usage:
                                in_tok = usage.get('prompt_tokens', 0)
                                out_tok = usage.get('completion_tokens', 0)
                                _sync_usage()
                        except json.JSONDecodeError:
                            continue

            # ★ 冲刷剩余缓冲区（可能还有不足批量的 token）
            if sio and token_buffer:
                from socket_handlers import emit_ai_token
                await emit_ai_token(sio, job_id, ''.join(token_buffer), done=False)
                batch_flush_count += 1
            if sio and thinking_buffer:
                from socket_handlers import emit_ai_thinking
                await emit_ai_thinking(sio, job_id, ''.join(thinking_buffer), done=True)
                thinking_buffer = []
            return content_parts, in_tok, out_tok, batch_flush_count, finish

        # ★ 流式调用 + 断连重试（指数退避: 2s → 4s → 8s）
        for retry in range(max_retries + 1):
            # ★ 每次重试前查一次取消：零输出的断连重试在整轮里可能耗时数分钟，
            #   退避 sleep 期间用户点取消也不该白等。
            _check_cancelled(job_id)
            try:
                content_parts, in_tok, out_tok, batch_flush_count, finish = await asyncio.wait_for(
                    _stream(), timeout=round_timeout)
                break  # 成功
            except asyncio.TimeoutError as e:
                # ★ 已吐正文的超时：不能把半截当成功，但要说清"钱花了、结果没留"（2026-12-11）
                partial = bool(state.get('emitted'))
                if isinstance(e, StreamIdleTimeout):
                    detail = f'超时（模型连续 {e.idle_seconds:g}s 未输出内容）'
                else:
                    detail = f'超时（单轮上限 {round_timeout:g}s）'
                if partial:
                    detail += ('；已收到部分正文，为避免半截文档未写入结果'
                               '——可换更快模型或降低总结深度后重试')
                logger.error(f'AI调用{detail if partial else f"超时（单轮总超时 {round_timeout}s）"}: {e}')
                if sio:
                    from socket_handlers import emit_log
                    await emit_log(sio, job_id,
                                   f'❌ AI{detail}' if partial else 'AI处理超时（已自动终止，请重试）')
                # ★ 失败也返回已烧掉的 token（2026-10-13）：此前恒 0，token_usage 系统性少记
                content = (f'[处理失败: {detail}]' if partial or isinstance(e, StreamIdleTimeout)
                           else '[处理失败: 超时]')
                return content, *_usage_of(usage_state)
            except (httpx.RemoteProtocolError, httpx.ReadError, httpx.ConnectError, httpx.ReadTimeout, ConnectionError) as e:
                # ★ 已吐字就不再重试（2026-10-05）：重试会从头再流一遍，
                #   而第一遍的半截已经推给前端了 → 前端变成「断连前的半截 + 重试的完整」，
                #   一份文档里混了两次生成的文本。宁可失败让用户重试，也不产出混血文档。
                #   零输出时（连接握手就断了）重试/换模型才是安全的。
                if state is not None and state.get('emitted'):
                    logger.error(f'AI流式在已输出正文后断开，放弃重试: {e}')
                    if sio:
                        from socket_handlers import emit_log
                        await emit_log(sio, job_id, f'❌ AI连接中断（已输出部分内容，不再重试以免内容重复）: {e}')
                    # 已吐出的正文是真的花了钱，照实记账（缺 usage 时按字符数粗估）
                    return '[处理失败: 连接中断（已输出部分内容）]', *_usage_of(usage_state)
                if retry < max_retries:
                    wait = 2 ** retry  # 1, 2, 4 (retry 0: 1s, retry 1: 2s, retry 2: 4s)
                    logger.warning(f'AI流式断连，{wait}s后重试 ({retry+1}/{max_retries}): {e}')
                    if sio:
                        from socket_handlers import emit_log
                        await emit_log(sio, job_id, f'⚠ AI连接断开，{wait}秒后重试 ({retry+1}/{max_retries})')
                    await asyncio.sleep(wait)
                    continue
                else:
                    logger.error(f'AI调用失败（已重试{max_retries}次）: {e}')
                    if sio:
                        from socket_handlers import emit_log
                        await emit_log(sio, job_id, f'❌ AI连接失败（已重试{max_retries}次）: {e}')
                    return '[处理失败: 连接断开]', *_usage_of(usage_state)
            except TaskCancelledError:
                # ★ 用户取消必须向上抛，不能被下面的通用 except 吞成
                #   '[处理失败: ...]' 哨兵串（否则 main.py 会把 cancelled 记成 failed）
                raise
            except httpx.HTTPStatusError as e:
                # ★ 服务端返回的 4xx/5xx：透出响应体里的真实原因（如 model_not_found、
                #   密钥无效、余额不足），而不是裸的 "Client error '404 Not Found' for url ..."
                detail = describe_http_error(e)
                logger.error(f'AI调用失败（HTTP {e.response.status_code}）: {detail}')
                if sio:
                    from socket_handlers import emit_log
                    await emit_log(sio, job_id, f'AI处理失败: {detail}')
                return f'[处理失败: {detail}]', *_usage_of(usage_state)
            except Exception as e:
                # 非网络错误（如 JSON 解析失败等），不重试
                logger.error(f'AI调用失败: {e}')
                if sio:
                    from socket_handlers import emit_log
                    await emit_log(sio, job_id, f'AI处理失败: {e}')
                return f'[处理失败: {e}]', *_usage_of(usage_state)

        content = ''.join(content_parts)
        if state is not None:
            state['content'] = content

        # ★ 截断与结束标志检查（2026-12-13，评审 P1-1）：
        #   此前不看 finish_reason / [DONE]，半句话也会当成功返回并写缓存。
        #   - finish_reason=length：确定的截断，按失败收口（保留已收到的字数说明），不写缓存；
        #   - 既无 [DONE] 也无 finish_reason：供应商协议可能本来就不发，正文保留但标「待核」，
        #     并且不写缓存（下次仍是真调用，避免把可疑结果当权威复用）。
        finish_reason = (finish or {}).get('reason')
        if finish_reason in ('length', 'max_tokens'):
            detail = (f'输出被截断（finish_reason={finish_reason}，已收到 {len(content)} 字但未写入结果）；'
                      '可在模型管理页调大 max_tokens，或改用更低篇幅/更快模型后重试')
            logger.error(f'[{job_id}] AI{detail}')
            if sio:
                from socket_handlers import emit_log
                await emit_log(sio, job_id, f'❌ AI{detail}')
            return f'[处理失败: {detail}]', *_usage_of(usage_state)

        unterminated = not (finish or {}).get('done') and not finish_reason
        if unterminated:
            logger.warning(f'[{job_id}] AI 流结束但未收到 [DONE]/finish_reason，按待核处理（不写缓存）')
            if sio:
                from socket_handlers import emit_log
                await emit_log(
                    sio, job_id,
                    '⚠ AI 流结束但未收到结束标志（部分供应商协议如此）；正文已保留，本次不写缓存')

        # ★ 成功结果入缓存池（2026-10-06）：空/失败/待核不入池，下次重试仍是真重试
        if cache_key and content.strip() and not unterminated:
            ai_cache.cache_put(
                cache_key, 'llm',
                model_cfg.get('model_id', model_cfg.get('key', '')),
                content, meta={'model_key': model_cfg.get('key', '')},
            )

        # 如果 usage 没拿到，估算
        if not out_tok:
            out_tok = len(content) // 2  # 粗略估算
        # 断连重试前几次尝试烧掉的 token 一并计入（usage_state 是跨尝试累计口径）
        if usage_state is not None:
            in_tok, out_tok = _usage_of(usage_state)

        # 推送完成信号（附带完整内容，前端用作最终校准）
        if sio:
            from socket_handlers import emit_ai_token, emit_log
            if final:
                await emit_ai_token(sio, job_id, content, done=True)
            if round_label:
                await emit_log(sio, job_id, f'{round_label} 完成 | token: in={in_tok} out={out_tok} (批量推送{batch_flush_count}次)')

        return content, in_tok, out_tok
    except TaskCancelledError:
        # ★ 用户取消：透传给上层（_process_job_impl 会把任务标记为 cancelled）
        raise
    except httpx.HTTPStatusError as e:
        detail = describe_http_error(e)
        logger.error(f'AI调用失败（HTTP {e.response.status_code}）: {detail}')
        if sio:
            from socket_handlers import emit_log
            await emit_log(sio, job_id, f'AI处理失败: {detail}')
        return f'[处理失败: {detail}]', *_usage_of(usage_state)
    except Exception as e:
        logger.error(f'AI调用失败: {e}')
        if sio:
            from socket_handlers import emit_log
            await emit_log(sio, job_id, f'AI处理失败: {e}')
        return f'[处理失败: {e}]', *_usage_of(usage_state)


# ============ 兜底编排（2026-10-05）============
# 失败哨兵：_call_ai 全失败路径都返回 '[处理失败: ...]' 字符串而非抛异常（既有契约，
# main.py 靠它把"AI 失败"路由成任务失败而不是把错误当总结写盘）。这里集中判定，避免各处 startswith 漏改。
_FAIL_SENTINEL = '[处理失败'


def is_call_failed(content: str) -> bool:
    """AI 调用是否以失败哨兵结束。"""
    return isinstance(content, str) and content.lstrip().startswith(_FAIL_SENTINEL)


def _strip_sentinel(content: str) -> str:
    """失败哨兵里的原因（供调用链展示），非失败则原样返回。"""
    if not is_call_failed(content):
        return content
    reason = content.lstrip()[len(_FAIL_SENTINEL):].strip().lstrip(':： ').strip()
    return reason.rstrip(']').strip() or '未知原因'


async def _call_ai_with_fallback(
    model: str,
    prompt: str,
    timeout: float = 120.0,
    sio=None,
    job_id: str = '',
    round_label: str = '',
    final: bool = True,
    max_retries: int = 3,
    call_chain: Optional[list] = None,
    bypass_cache: bool = False,
    round_timeout: float = DEFAULT_ROUND_TIMEOUT,
    idle_timeout: Optional[float] = None,
) -> Tuple[str, int, int, str]:
    """流式 AI 调用 + 兜底环编排。返回 (content, in_tok, out_tok, 实际使用的模型 key)。

    换模型规则（**只在一字未吐时才换**）：
    - 候选顺序 = [本次所选模型] + 兜底环其余模型（model_repo.resolve_ai_candidates 单点）
    - 触发条件：本次调用返回失败哨兵
    - **已向前端吐过字 → 绝不换模型**：换过去会变成「A 的半截 + B 的完整」混血文档，
      对术语准确性要求高的场景是净损害。此时直接返回失败，让用户显式重试。
    - 零输出时换模型是安全的：最常见的失败（503 账号池耗尽 / 429 / 鉴权 / 端点错）
      都是请求一进去就被拒、根本没开始流。
    - 每个候选只试一次，不回头（见 model_repo.resolve_ai_candidates 的语义说明）。
    - 用户取消直接上抛，绝不换模型。

    call_chain（可选 list）：每次尝试都追加 {model, ok, reason}，供任务结果展示实际调用链。
    """
    from db.model_repo import resolve_ai_candidates, model_display_labels

    candidates = resolve_ai_candidates(model)
    # ★ 日志一律用「引擎-名称」（模型管理页的叫法），不打印内部 key：
    #   两套叫法会让用户以为日志里的 ID 是错的/硬编码（2026-10-18）
    labels = model_display_labels(candidates)
    if len(candidates) > 1:
        logger.info(f'[{job_id}] 兜底环生效，候选顺序: '
                    f'{" → ".join(labels.get(c, c) for c in candidates)}')

    content, in_tok, out_tok = '', 0, 0
    used = candidates[0]
    # 失败原因**独立于 call_chain 累积**：call_chain 是可选出参，不传时
    # 真实原因不能跟着丢（否则上层只拿到"全部失败"而看不到"为什么"）。
    failures: list = []
    # ★ 跨候选累计的 token（2026-10-13）：换模型重跑是真的又烧了一次，
    #   此前只回传最后一个候选的用量，token_usage 表系统性少记。
    usage_state: dict = {}

    for idx, cand in enumerate(candidates):
        cand_label = labels.get(cand, cand)
        if idx > 0:
            # 换模型决策同时落盘（logger）与推送（socket）：纯 socket 日志服务端排障时不可见
            logger.info(f'[{job_id}] 换模型重试（候选 {idx + 1}/{len(candidates)}）：{cand_label}')
            if sio:
                from socket_handlers import emit_log
                await emit_log(sio, job_id, f'🔄 自动换模型重试（候选 {idx + 1}/{len(candidates)}）：{cand_label}')

        model_cfg = get_model_by_key(cand)
        if not model_cfg:
            reason = f'模型 {cand_label} 不存在'
            logger.warning(f'[{job_id}] {reason}')
            failures.append((cand, reason))
            if call_chain is not None:
                call_chain.append({'model': cand, 'ok': False, 'reason': reason})
            continue

        state: dict = {}
        try:
            content, in_tok, out_tok = await _call_ai(
                model_cfg, prompt, timeout=timeout, sio=sio, job_id=job_id,
                round_label=round_label, final=final, max_retries=max_retries,
                state=state, bypass_cache=bypass_cache, usage_state=usage_state,
                round_timeout=round_timeout, idle_timeout=idle_timeout,
            )
        except TaskCancelledError:
            # 用户取消：绝不换模型重试
            failures.append((cand, '用户取消'))
            if call_chain is not None:
                call_chain.append({'model': cand, 'ok': False, 'reason': '用户取消'})
            raise

        # ★ 零正文也视为失败（2026-10-06）：思考型模型（如 minimax）可能只吐
        #   reasoning_content 就正常结束流，content=''——is_call_failed('') 是 False，
        #   此前空串被当成"成功"一路走到落库，任务 completed 但总结为空（实测 41ea670a）。
        #   空内容必然未吐过正文（emitted 只在正文 piece 时置位），换模型是安全的。
        if not content.strip() and not is_call_failed(content):
            content = '[处理失败: 模型返回空内容（可能只输出了思考过程）]'

        if not is_call_failed(content):
            used = cand
            if call_chain is not None:
                call_chain.append({'model': cand, 'ok': True, 'reason': ''})
            if idx > 0 and sio:
                from socket_handlers import emit_log
                await emit_log(sio, job_id, f'✅ 已自动切换到模型 {cand_label} 完成')
            return content, in_tok, out_tok, used

        reason = _strip_sentinel(content)
        failures.append((cand, reason))
        if call_chain is not None:
            call_chain.append({'model': cand, 'ok': False, 'reason': reason})

        if state.get('emitted'):
            # 已吐字：换模型会造成内容混血，放弃兜底
            logger.warning(f'[{job_id}] 模型 {cand_label} 在已输出内容后失败，不再换模型: {reason}')
            return content, in_tok, out_tok, cand

        # ★ 零正文失败 → 该渠道短期降权（2026-11-01）：不只 429，空内容/鉴权/5xx 同性质，
        #   短期内再打它还是同样结果。降权后 resolve_ai_candidates 会把它排到末位，
        #   下个任务/下次追问不再先白撞一遍。
        # ★ 但「被 max_tokens 截断」例外：那是本侧预算配错，不是渠道故障，
        #   给它记降权会让我们自己配错一次就把好模型拉黑 60s。
        if 'max_tokens' not in reason:
            llm_throttle.note_unusable(model_cfg.get('endpoint', ''), reason)

        if idx == len(candidates) - 1:
            break
        content, in_tok, out_tok = '', 0, 0

    tried = '、'.join(c for c in candidates)
    # 汇总所有候选的失败原因：调用方（打标签/结果页）要看到真实原因而非只有状态码
    joined = '；'.join(f'{k}: {why}' for k, why in failures) or '未知原因'
    if sio:
        from socket_handlers import emit_log
        await emit_log(sio, job_id, f'❌ 兜底环内所有候选模型均失败（已尝试: {tried}）')
        await emit_log(sio, job_id, f'   失败原因：{joined}')
    return f'[处理失败: 兜底环内全部模型失败（{tried}）——{joined}]', in_tok, out_tok, used


# ============ 标准 AI 处理 ============
CONTENT_PLACEHOLDER = '{{CONTENT}}'


def _inject_content(template: str, body: str) -> str:
    """把内容注入提示词模板——**唯一**注入约定（2026-10-13 修复 P0-2）。

    约定与前端对用户的承诺一致（`CustomPromptPanel.vue:151`
    「可用 {{CONTENT}} 标记内容插入位置；不写则内容追加在末尾」）：
      1. 模板含 `{{CONTENT}}` → 就地替换（多个占位符全替换，同 str.replace 语义）；
      2. 模板不含 → 正文追加在末尾，形如 `模板\n\n【待处理内容】\n{body}`。

    ★ 修复前单批路径只有 `str.replace()`，而对不存在的占位符它是**静默 no-op**：
      用户用「提示词覆盖」写了不含占位符的提示词时，发给模型的 prompt 里没有任何
      视频内容，模型凭空写总结，任务照样 completed、结果写盘入库，用户看不出来。
      分批路径上一轮已单独补过保护、本次两条路径统一走本函数，
      消灭「两条路径行为分叉」这个缺陷类别（而不是只补一处）。
    ★ 本函数只决定**内容怎么注入**；模板正文与拼装段序是用户资产，一个字不动。
    """
    if CONTENT_PLACEHOLDER in template:
        return template.replace(CONTENT_PLACEHOLDER, body)
    return f'{template}\n\n【待处理内容】\n{body}'


# ============ 分批合批（2026-10-18，2026-12-13 改显式声明） ============
# 病根：长文本硬切后**每一批都用同一份模板**（只加「[第 i/N 部分]」前缀），于是
# N 批 = N 份「整体综述」+ N 份「整体评价」，章节编号每批从「第一章」重来。
# 修法（只作用于分章类形态）：分批阶段只写章节正文（### 级），全篇栏目（## 级）
# 等章节齐了再单独生成一次，然后按模板顺序装配（综述在前、评价在后）。
# 2026-12-13：全篇栏目不再从模板的 `## ` 行解析（旧实现把示例大章标题也算进去，
# 装配出「## 第一部分 …（本栏目未生成）」）；改为 prompt_builder.OUTPUT_BATCH_SPEC
# 显式声明，可选栏目与禁评立场也在那一份里裁决。
_BATCH_DIGEST_LIMIT = 40000

_CN_DIGITS = "零一二三四五六七八九"
_CHAPTER_ORDINAL_RE = re.compile(
    r'^(?:第[一二三四五六七八九十百零\d]+[章部分节]\s*|[（(]?\d+[)）.、]\s*|[-·•]\s*)'
)


def _cn_num(n: int) -> str:
    """1-99 的汉字序号（章节编号用）。"""
    if n <= 9:
        return _CN_DIGITS[n]
    if n == 10:
        return "十"
    if n < 20:
        return "十" + _CN_DIGITS[n % 10]
    tens, ones = divmod(n, 10)
    return _CN_DIGITS[tens] + "十" + (_CN_DIGITS[ones] if ones else "")


def _output_batch_plan(dimensions: Optional[Dict[str, str]]) -> Optional[dict]:
    """该维度组合的分批装配计划；非分章形态返回 None。

    2026-12-13：改为读 prompt_builder.OUTPUT_BATCH_SPEC 的显式声明。
    旧实现从模板抓所有 `## ` 行，把示例大章标题也当全篇栏目（已实测复现占位符）。
    """
    from services.prompt_builder import output_batch_plan
    return output_batch_plan(dimensions)


def _batch_chapter_directive(idx: int, total: int, whole_titles: list) -> str:
    titles = '、'.join(t.lstrip('# ') for t in whole_titles)
    return f"""

【分批约束（第 {idx}/{total} 批）】
本次只处理全文的这一部分：只写这一部分的分章正文，用 `### ` 开头写章节标题，**不要自己加序号**（合并时统一编号）。
不要输出任何 `## ` 开头的行（全篇栏目由合并阶段统一生成：{titles}），也不要在开头或结尾写说明、总结、下一步预告。
只写这一部分实际出现的内容，不推测、不补写其他部分。"""


def _renumber_chapters(text: str, numbering: str = "chapter") -> str:
    """把各批的 ### 章节按出现顺序统一编号，去掉模型自带的序号。

    numbering：chapter=「第一章」；ordinal=「1.」（阅读类形态用它，避免把病程节点叫成章）。
    """
    out, idx = [], 0
    for ln in text.splitlines():
        if ln.startswith("### "):
            idx += 1
            title = _CHAPTER_ORDINAL_RE.sub("", ln[4:].strip()).strip()
            prefix = f"{idx}." if numbering == "ordinal" else f"第{_cn_num(idx)}章"
            out.append(f"### {prefix} {title}".rstrip())
        else:
            out.append(ln)
    return '\n'.join(out)


def _split_h2_sections(text: str) -> dict:
    """按 ## 级标题切段：{ '## 整体综述': '正文…' }（正文不含标题行）。"""
    sections, title, buf = {}, None, []
    for ln in text.splitlines():
        if ln.startswith("## "):
            if title:
                sections[title] = '\n'.join(buf).strip()
            title, buf = ln.strip(), []
        elif title:
            buf.append(ln)
    if title:
        sections[title] = '\n'.join(buf).strip()
    return sections


_DIGEST_HEAD_RATIO = 2 / 3   # 2026-11-18：超出上限时留头 2/3、留尾 1/3，中段显式省略


def _digest_sample(merged: str, limit: int = _BATCH_DIGEST_LIMIT) -> str:
    """合批摘要取样：不再静默砍掉尾部（结尾修正往往正是全篇结论要用的）。

    未超限原样返回；超限保留头 2/3 + 尾 1/3，并在中间插入省略说明，
    让模型知道「中段缺失」，不给它「全文都在这里」的错觉。
    """
    if len(merged) <= limit:
        return merged
    head_len = int(limit * _DIGEST_HEAD_RATIO)
    tail_len = max(limit - head_len, 0)
    omitted = len(merged) - head_len - tail_len
    notice = (f'\n\n…（此处省略约 {omitted} 字，原文共 {len(merged)} 字；'
              '省略的是中段，全篇结论可能受影响，缺依据就写「未发现」）…\n\n')
    return merged[:head_len].rstrip() + notice + merged[-tail_len:].lstrip()


def _build_batch_digest_prompt(dimensions: Dict[str, str], merged: str,
                               whole_titles: list, custom_prompt: str = "",
                               optional_titles=()) -> str:
    """合批汇总：只补全篇栏目，不重写章节。"""
    from services.prompt_builder import build_modular_prompt
    titles = '、'.join(t.lstrip('# ') for t in whole_titles)
    optional = [t.lstrip('# ') for t in (optional_titles or ())]
    optional_note = (
        f"\n- 其中「{'」「'.join(optional)}」可省略：没有可写内容就整节不写，"
        "不要用「未发现……」占位。" if optional else ""
    )
    digest = _digest_sample(merged)
    instruction = f"""【分批汇总】
全文较长，已按部分整理出下面的章节正文。现在只缺全篇栏目，请**只写这些栏目**：{titles}。

要求：
- 不要重写、复述或改写章节正文；不要输出任何 `### ` 开头的行。
- 栏目顺序照模板；只依据下面的章节正文，没有依据的地方如实写「未发现……」，不编造。{optional_note}
- 直接输出栏目正文，不写开头说明、结尾套话。

【已整理的章节正文】
{digest}"""
    return build_modular_prompt(
        dimensions=dimensions, content=instruction, custom_prompt=custom_prompt,
    )


def _assemble_batched(merged_chapters: str, whole_text: str, whole_titles: list,
                      container: str = "", optional_titles=()) -> str:
    """按声明顺序装配：首个 ## 栏目在前，章节正文居中，其余栏目随后。

    container：章节正文的容器标题（如「## 跟着原片展开」），空串=不插。
    optional_titles：可省略的栏目——缺失时静默跳过，不写「（本栏目未生成）」；
    必写栏目缺失才保留占位提示（用户看得到、可重试补齐）。
    """
    got = _split_h2_sections(whole_text)
    optional = set(optional_titles or ())
    parts = []
    first = whole_titles[0] if whole_titles else ""
    if first:
        body = got.get(first, "").strip()
        if body:
            parts.append(f"{first}\n{body}")
        elif first not in optional:
            parts.append(f"{first}\n（本栏目未生成）")
    if container and merged_chapters.strip():
        parts.append(f"{container}\n{merged_chapters}")
    else:
        parts.append(merged_chapters)
    for t in whole_titles[1:]:
        body = got.get(t, "").strip()
        if body:
            parts.append(f"{t}\n{body}")
        elif t not in optional:
            parts.append(f"{t}\n（本栏目未生成）")
    return '\n\n'.join(p for p in parts if p.strip())


async def ai_process(
    text: str,
    summary_type: str = 'summary',
    custom_prompt: str = '',
    model: str = '',
    sio=None,
    job_id: str = '',
    summary_options: Optional[Dict[str, Any]] = None,
    dimensions: Optional[Dict[str, str]] = None,
    ctx: Optional[dict] = None,
    bypass_cache: bool = False,
) -> Tuple[str, int, int]:
    """
    标准单轮/分批AI处理
    返回：(result_text, input_tokens, output_tokens)

    支持两种提示词模式：
    1. 模块化（推荐）：传入 dimensions 字典（7维），由 prompt_builder 拼装
    2. 回退：使用 summary_type 查找 SUMMARY_PROMPTS（保留兼容）

    ★ ctx（可选出参，2026-10-05）：传入可变 dict，回填 ctx['call_chain']
      = 实际 AI 调用链（每次尝试的模型/成败/原因），供任务结果展示。

    ★ bypass_cache（2026-10-06）：True 跳过 AI 结果缓存（显式重跑语义，如"重新总结"）；
      常规任务管线保持 False——同内容重复提交直接复用上次结果。
    """
    model = model or get_default_model_key()
    model_cfg = get_model_by_key(model)
    if not model_cfg:
        raise Exception(NO_MODEL_HINT if not model else f'模型 {model} 不存在')

    opts = summary_options or {}

    # ★ 决定 prompt 构建方式：模块化优先
    use_modular = bool(dimensions)

    if use_modular:
        from services.prompt_builder import build_modular_prompt, dimensions_to_legacy_summary_type
        # 兼容 custom_prompt：作为额外指引传入
        user_custom = custom_prompt or opts.get("custom_prompt", "")
        # 兼容 edited_prompt：用户可能直接编辑了完整 prompt
        edited_prompt = opts.get("edited_prompt", "")
        # ★ 完全自定义提示词库（来自 TemplatesView 的 full_override 模板）
        full_override = opts.get("full_override", "")
        if edited_prompt:
            prompt_template = edited_prompt
            # 仍需注入 CONTENT（统一走 _inject_content：无占位符则追加在末尾）
            prompt = _inject_content(prompt_template, text)
        else:
            prompt = build_modular_prompt(
                dimensions=dimensions,
                content=text,
                custom_prompt=user_custom,
                full_override=full_override,
            )
        if sio:
            from socket_handlers import emit_progress, emit_log
            await emit_progress(sio, job_id, 'ai', 0,
                                f'正在调用 AI ({model_display_label(model)})...')
            legacy_label = dimensions_to_legacy_summary_type(dimensions)
            await emit_log(sio, job_id, f'模块化提示词 | 等效类型: {legacy_label}')
    else:
        if sio:
            from socket_handlers import emit_progress, emit_log
            await emit_progress(sio, job_id, 'ai', 0,
                                f'正在调用 AI ({model_display_label(model)})...')
            await emit_log(sio, job_id, f'总结类型: {summary_type}')

        # 旧路径：从 SUMMARY_PROMPTS 查找（保留兼容）
        type_prompt = SUMMARY_PROMPTS.get(summary_type, SUMMARY_PROMPTS['summary'])
        edited_prompt = opts.get("edited_prompt", "")
        if summary_type == 'custom' and custom_prompt:
            prompt_template = type_prompt.replace('{{CUSTOM_PROMPT}}', custom_prompt)
        elif edited_prompt:
            prompt_template = edited_prompt
        else:
            prompt_template = type_prompt

        # 注入模板变量
        vars_map = build_prompt_vars(opts)
        for var, val in vars_map.items():
            prompt_template = prompt_template.replace(var, val)

        # 替换内容占位符（统一注入约定：无占位符则追加在末尾）
        prompt = _inject_content(prompt_template, text)

    # ★ full_override 模式：提示词设计为整文处理（如"书记员全文记录"），分块会破坏连贯性
    _has_full_override = bool(opts and isinstance(opts, dict) and str(opts.get("full_override", "")).strip())
    if _has_full_override:
        chunks = [text]
        if sio and len(text) > 80000:
            from socket_handlers import emit_log
            await emit_log(sio, job_id, f'full_override 模式：整文送入（{len(text)} 字符），不分块')
    else:
        # 分批处理（自适应 chunk 大小：根据目标字数调整，避免小目标浪费 token 或大目标截断）
        # 2026-12-14：篇幅并入 depth；历史任务残留的 word_count 键仍作兜底，
        # 新维度组合按 depth 语义档推导切块阈值（quick≈brief / standard≈normal / deep≈full）。
        _DEPTH_CHUNK = {"quick": "brief", "standard": "normal", "deep": "full", "none": "none"}
        word_count_raw = None
        if dimensions and isinstance(dimensions, dict):
            word_count_raw = dimensions.get("word_count")  # 历史键
            if not word_count_raw:
                word_count_raw = _DEPTH_CHUNK.get(str(dimensions.get("depth") or "").strip())
        if not word_count_raw and opts and isinstance(opts, dict):
            word_count_raw = opts.get("word_count")
        # 2026-10-22：篇幅档换代（语义档），切块阈值跟着补；旧数字档保留给历史任务。
        # 不限 / 无效 → 150000（此前注释这么写、代码却兜底 80000，与「详尽」撞在同一档）
        _WC_MAP = {
            # 语义档（auto 跟随深度，取 deep 口径；brief/normal/full 各自一档）
            "brief": 20000, "normal": 40000, "full": 80000,
            "auto": 80000, "unlimited": 150000,
            # 历史数字档
            "500": 20000, "1000": 30000, "3000": 40000,
            "5000": 60000, "10000": 80000, "20000": 120000,
        }
        try:
            wc_key = str(word_count_raw).strip()
            max_chars = 150000 if wc_key in ("", "不限", "unlimited") else _WC_MAP.get(wc_key, 80000)
        except Exception:
            max_chars = 80000
        if len(text) > max_chars:
            chunks = [text[i:i+max_chars] for i in range(0, len(text), max_chars)]
            if sio:
                from socket_handlers import emit_log
                await emit_log(sio, job_id, f'文本较长，分 {len(chunks)} 批处理')
        else:
            chunks = [text]

    # 预先按批次占位：并行时各批完成顺序不定，必须按批号回填才能保持合并顺序
    results = [''] * len(chunks)
    total_in = 0
    total_out = 0
    # ★ 跨批次记忆：某批次在环上换到了 cand 并成功，后续批次直接从 cand 起步
    #   （否则每批都从环头开始重试一遍已失效的模型，兜底环反而拖慢任务）
    #   ★ 并行分支没有这条语义（批次同时起跑），只在串行分支生效——见下方注释。
    preferred_model = model
    call_chain: list = []

    # ★ 分批合批（2026-10-18）：只有分章类形态启用——全篇栏目（综述/评价等）
    #   由一次汇总调用生成，避免每批各写一份。用户编辑过整篇提示词时不介入
    #   （栏目结构不可知，贸然拆批会改坏他自己的模板）。
    batch_plan = None
    if (len(chunks) > 1 and use_modular
            and not edited_prompt and not (opts or {}).get("full_override")):
        batch_plan = _output_batch_plan(dimensions)

    def _build_chunk_prompt(i: int, chunk: str) -> str:
        """第 i 批的完整提示词（纯函数：串行/并行两条路径共用，杜绝再次漂移）。"""
        if len(chunks) <= 1:
            return prompt
        chunk_body = f'[第 {i+1}/{len(chunks)} 部分]\n\n{chunk}'
        if edited_prompt:
            # ★ 用户编辑过的完整提示词（2026-10-13 修复 A3）：分批复用分支此前
            #   只认 dimensions/custom_prompt/full_override，把 edited_prompt 丢了——
            #   长视频上用户改过的文字完全不生效，短视频却生效（行为不一致）。
            #   ★ P0-2：注入与单批路径共用 `_inject_content`（有占位符则替换，
            #   无占位符则按 UI 承诺把本批内容附在末尾）。
            p = _inject_content(edited_prompt, chunk_body)
        elif use_modular:
            from services.prompt_builder import build_modular_prompt
            p = build_modular_prompt(
                dimensions=dimensions,
                content=chunk_body,
                custom_prompt=custom_prompt or opts.get("custom_prompt", ""),
                full_override=opts.get("full_override", ""),
            )
        else:
            p = _inject_content(prompt_template, chunk_body)
        # 分章形态：本批只写章节正文，全篇栏目留给合批阶段（否则 N 批 N 份综述）
        if batch_plan:
            p += _batch_chapter_directive(i + 1, len(chunks), batch_plan["titles"])
        return p

    def _batch_failed_message(i: int, content: str) -> str:
        """分批失败的可行动文案（单批失败契约，2026-10-13 修复 A1 的原文口径）。"""
        detail = _strip_sentinel(content)
        return (f'第 {i + 1}/{len(chunks)} 批 AI 处理失败：{detail}；'
                f'分批总结已中止，不写入残缺结果（本次已消耗 token 已记账）。'
                f'可重试该任务，或在「模型管理」换用可用模型/检查 Key 与额度后重新总结。')

    async def _raise_batch_failure(failures: list):
        """失败收尾的单一出口：记日志/推日志/回填调用链/记账，再抛出。"""
        msg = '；'.join(f[1] for f in failures)
        logger.error(f'[{job_id}] {msg}')
        if sio:
            from socket_handlers import emit_log
            # 多条失败时逐条推，避免一行上百字挤在日志面板里看不清
            for _i, _m in failures:
                await emit_log(sio, job_id, f'❌ {_m}')
        # 调用链照实回填（排障要看"这次到底调了谁、哪一批挂了"）
        if isinstance(ctx, dict):
            ctx['call_chain'] = call_chain
        _record_token_usage(model, total_in, total_out, job_id)
        # ★ 抛在 emit_ai_token(done=True) 之前：不能把失败状态推成"AI 完成"，
        #   更不能把半截合并结果播给前端。
        raise Exception(msg)

    # ★ 有界并发（2026-11-01）：串行时 AI 阶段是单任务 60% 耗时的主要来源。
    #   `AI_BATCH_CONCURRENCY=1` 走原串行分支（逐字节等价，便于回滚与对照）。
    batch_parallel = len(chunks) > 1 and ai_batch_concurrency() > 1

    if batch_parallel:
        sem = asyncio.Semaphore(ai_batch_concurrency())
        # 每批独立调用链：并行下共享一个 list 会让链顺序变成"完成顺序"，
        # 排障时看不出是第几批挂的。收口时按批次顺序拼接。
        per_chunk_chain: List[list] = [[] for _ in chunks]
        used_models: List[str] = [''] * len(chunks)
        finished = 0

        async def _run_one(i: int, chunk: str):
            nonlocal finished
            async with sem:
                _check_cancelled(job_id)
                content, in_tok, out_tok, used_model = await _call_ai_with_fallback(
                    # ★ 并行下没有「前一批成功就从它起步」的记忆语义（批次同时起跑），
                    #   每批都从候选环头开始；这是并行换来的代价，换来的是整体耗时减半。
                    model, _build_chunk_prompt(i, chunk), timeout=120.0,
                    sio=sio, job_id=job_id, round_label=f'批次 {i+1}/{len(chunks)}',
                    final=False, call_chain=per_chunk_chain[i],
                    bypass_cache=bypass_cache,
                    round_timeout=summary_round_timeout(),
                )
                if is_call_failed(content):
                    raise BatchChunkFailed(i, content, in_tok, out_tok)
                results[i] = content
                used_models[i] = used_model
                finished += 1
                if sio:
                    from socket_handlers import emit_progress
                    await emit_progress(
                        sio, job_id, 'ai', int(10 + finished / len(chunks) * 80),
                        f'AI处理中... ({finished}/{len(chunks)} 批已完成，并发 {ai_batch_concurrency()})')
                return in_tok, out_tok

        gathered = await asyncio.gather(
            *(_run_one(i, c) for i, c in enumerate(chunks)),
            return_exceptions=True,
        )
        failures: list = []
        for item in gathered:
            if isinstance(item, BaseException):
                if isinstance(item, BatchChunkFailed):
                    total_in += item.in_tok
                    total_out += item.out_tok
                    failures.append((item.index,
                                     _batch_failed_message(item.index, item.content)))
                    continue
                # 取消与未知异常一律原样上抛：except 成"继续跑"会把取消吞掉
                raise item
            total_in += item[0]
            total_out += item[1]
        for chain in per_chunk_chain:
            call_chain.extend(chain)
        if failures:
            failures.sort(key=lambda f: f[0])
            await _raise_batch_failure(failures)
        # 合并阶段（分批汇总）用最后一批成功的模型，与串行的偏好语义对齐
        preferred_model = next((m for m in reversed(used_models) if m), model)
    else:
        for i, chunk in enumerate(chunks):
            # ★ 每批开始前检查取消标记
            _check_cancelled(job_id)

            pct = int(10 + (i + 1) / len(chunks) * 80)
            if sio:
                from socket_handlers import emit_progress
                await emit_progress(sio, job_id, 'ai', pct, f'AI处理中... ({i+1}/{len(chunks)})')

            content, in_tok, out_tok, used_model = await _call_ai_with_fallback(
                preferred_model, _build_chunk_prompt(i, chunk), timeout=120.0,
                sio=sio, job_id=job_id, round_label=f'批次 {i+1}/{len(chunks)}', final=False,
                call_chain=call_chain, bypass_cache=bypass_cache,
                round_timeout=summary_round_timeout(),
            )
            total_in += in_tok
            total_out += out_tok

            # ★ 契约 C：分批模式 fail-fast（2026-10-13 修复 A1）
            #   任一批返回失败哨兵就整份失败：合并时哨兵串被 '# 分批处理结果' 标题前缀
            #   顶到正文里，两处调用方的 result_text.lstrip().startswith('[处理失败')
            #   防线在分批模式下永远不成立 → 任务标 completed、残缺文档写进
            #   jobs.result_text 与 summary_history。宁可显式失败让用户重试。
            #   单批模式保持原样（调用方有哨兵防线）。
            if len(chunks) > 1 and is_call_failed(content):
                await _raise_batch_failure([(i, _batch_failed_message(i, content))])

            # 本批成功后记住它（失败的批不记忆，否则会把"已失效"传染给后续批次）
            if not is_call_failed(content):
                preferred_model = used_model
            results[i] = content

    # 合并结果
    if batch_plan:
        # ★ 分章形态：各批只产章节 → 统一编号 → 一次汇总补全篇栏目 → 按声明顺序装配。
        #   修掉「N 批 = N 份整体综述 + N 份整体评价、章节每批从第一章重来」。
        merged_chapters = _renumber_chapters('\n\n'.join(results), batch_plan["numbering"])
        _check_cancelled(job_id)
        if sio:
            from socket_handlers import emit_progress
            await emit_progress(sio, job_id, 'ai', 92, '正在汇总全篇综述与评价...')
        digest_prompt = _build_batch_digest_prompt(
            dimensions, merged_chapters, batch_plan["titles"],
            custom_prompt=custom_prompt or (opts or {}).get("custom_prompt", ""),
            optional_titles=batch_plan["optional"],
        )
        whole_text, c_in, c_out, _used = await _call_ai_with_fallback(
            preferred_model, digest_prompt, timeout=180.0,
            sio=sio, job_id=job_id, round_label='分批汇总', final=False,
            call_chain=call_chain, bypass_cache=bypass_cache,
            round_timeout=summary_round_timeout(),
        )
        total_in += c_in
        total_out += c_out
        if is_call_failed(whole_text):
            # 章节已经花钱生成了，不能因为汇总失败整份丢掉；但也不能静默——
            # 失败原因与「可重试补齐」必须出现在正文里，用户看得到。
            reason = _strip_sentinel(whole_text)
            logger.error(f'[{job_id}] 分批汇总失败：{reason}')
            if sio:
                from socket_handlers import emit_log
                await emit_log(sio, job_id, f'⚠️ 分批汇总失败：{reason}（章节正文已保留）')
            missing = '、'.join(t.lstrip('# ') for t in batch_plan["titles"])
            full_result = (f'{merged_chapters}\n\n---\n\n'
                           f'> ⚠️ 全篇栏目（{missing}）生成失败：{reason}。'
                           f'章节正文已保留，可重试本任务补齐。')
        else:
            full_result = _assemble_batched(
                merged_chapters, whole_text, batch_plan["titles"],
                container=batch_plan["container"],
                optional_titles=batch_plan["optional"],
            )
    elif len(chunks) > 1:
        full_result = f'# 分批处理结果\n\n已分 {len(chunks)} 批处理：\n\n---\n\n' + '\n\n---\n\n'.join(results)
    else:
        full_result = '\n\n'.join(results)

    if sio:
        from socket_handlers import emit_ai_token, emit_progress, emit_log
        # 最终校准信号（完整内容），前端据此停止 append
        await emit_ai_token(sio, job_id, full_result, done=True)
        await emit_progress(sio, job_id, 'ai', 100, 'AI处理完成！')
        await emit_log(sio, job_id, f'AI结果: {len(full_result)} 字符')
        await emit_log(sio, job_id, f'累计token: in={total_in} out={total_out}')

    # 更新Token统计到数据库
    _record_token_usage(model, total_in, total_out, job_id)

    # ★ 回传实际调用链：ctx['call_chain'] = [{model, ok, reason}, ...]
    #   main.py 存进任务结果，前端展示"这次实际调了谁、哪个挂了"——
    #   兜底链最怕的就是配了却看不见有没有用。
    if isinstance(ctx, dict):
        ctx['call_chain'] = call_chain

    return full_result, total_in, total_out


# ============ 转录文本 AI 校正 ============

# 时间戳标记正则：[MM:SS - MM:SS] / [MM:SS] / [HH:MM:SS ...] 等
_TS_RE = re.compile(r'\[\d{1,2}:\d{2}(?::\d{2})?\s*(?:-\s*\d{1,2}:\d{2}(?::\d{2})?)?\]')
# 说话人标记：[说话人1] / [Speaker A] 等
_SPEAKER_RE = re.compile(r'\[(?:说话人|Speaker| speaker)\s*\w+\]', re.IGNORECASE)


def _count_markers(text: str) -> int:
    """统计时间戳 + 说话人标记数量（用于校正前后完整性比对）"""
    return len(_TS_RE.findall(text)) + len(_SPEAKER_RE.findall(text))


def _split_by_boundary(text: str, max_chars: int) -> list:
    """按行边界分块，避免在时间戳/说话人标记中间硬切。

    优先在换行处切；若单行超长则在该行的标记边界切；最后兜底硬切。
    """
    if len(text) <= max_chars:
        return [text]
    chunks = []
    buf = ''
    for line in text.split('\n'):
        # 加上这行不超限 → 累积
        if len(buf) + len(line) + 1 <= max_chars:
            buf = buf + '\n' + line if buf else line
            continue
        # 当前行本身超限：先 flush buf，再把长行按标记边界切
        if buf:
            chunks.append(buf)
            buf = ''
        if len(line) <= max_chars:
            buf = line
            continue
        # 长行：在 ] 后切（标记结尾），尽量不劈开标记
        parts = re.split(r'(?<=\])', line)
        for p in parts:
            if len(buf) + len(p) <= max_chars:
                buf += p
            else:
                if buf:
                    chunks.append(buf)
                # 单个 part 仍超长 → 兜底硬切
                buf = p[:max_chars] if len(p) > max_chars else p
                if len(p) > max_chars:
                    chunks.append(buf)
                    buf = p[max_chars:]
    if buf:
        chunks.append(buf)
    return chunks


# ============ 校正提示词模板（按内容领域切换） ============
# 'default'：通用内容；'tcm'：中医/针灸类。
# 两套模板共同的核心原则："只改转写错，不改说得对"——对抗实测中校正模型会
# 用自己的领域知识整句替换原文（机械防线拦不住语义级替换），必须在提示词层约束。
_CORRECTION_PROMPTS = {
    'default': """【校正要求】
1. 只修正"明显是语音转写错误"的地方：同音错字、形近字误识别（如"终南山"→"钟南山"）、缺失的标点、明显的断句错误
2. 专有名词（人名、地名、术语、品牌、技术名词）仅在明显误听且有把握时校正；拿不准的一律保留原词
3. ★ 只改"转写错"，不改"说得对"：发言人的观点、用词和内容即使与你的认知不同，也一字不动；禁止用你自己的知识改写、补充或"圆"内容
4. 不整句重写，不合并或拆分行：输出必须与输入逐行对应，只做最小必要的修改
5. 补全缺失的标点（句号、逗号、问号等），保持中文标点规范
6. 保留所有时间戳标记（如 [MM:SS - MM:SS] 格式），不修改时间戳本身
7. 保留 [说话人X] 等说话人标记
8. 不要增删实质内容，不要添加解释、注释、总结
9. 直接输出校正后的纯文本，不要加任何前后缀说明""",
    'tcm': """【通用校正要求】
1. 修正同音错字、形近字误识别，但以"明显是语音误听"为准
2. 补全缺失的标点（句号、逗号、问号等），保持中文标点规范
3. 修正明显的断句错误，但不改变原意
4. 保留所有时间戳标记（如 [MM:SS - MM:SS] 格式），不修改时间戳本身
5. 保留 [说话人X] 等说话人标记
6. 不要增删实质内容，不要添加解释、注释、总结
7. 直接输出校正后的纯文本，不要加任何前后缀说明

【中医专项规则】
8. 穴位名按国标《GB/T 12346 腧穴名称与定位》校正明显误听（如"足山里"→"足三里"）；拿不准时保留原词
9. 方剂名、中成药名、中药名仅在明显误听时校正（如"贵之汤"→"桂枝汤"）；药量与单位（克/钱/两/毫升/贴/剂）原样保留，不换算、不改写
10. 中医术语规范：针灸手法"泻法"不写"泄法"，通称"腧穴"不写"俞穴"；但"荣卫"等古称异写是合法写法，不要强行改成"营卫"
11. 经典原文引文（《黄帝内经》《伤寒论》《金匮要略》等条文）逐字保留：不规范化异体字（"恬惔虚无"不改"恬淡虚无"）、不译成白话、不增删一字
12. ★ 只改"转写错"，不改"说得对"：发言人的医学观点、方药用量、取穴思路即使与教材不同，也一字不动；绝不用你自己的医学知识替换、补充或"圆"内容
13. 无法确定的术语一律保留原文——宁存疑，勿擅改""",
}

_CORRECTION_DOMAIN_LABELS = {'default': '通用', 'tcm': '中医'}


def _diff_lines(orig: str, corrected: str) -> list:
    """逐行对比校正前后文本（按时间戳标记出现顺序对齐），返回内容变化的行。

    每项 {'ts', 'before', 'after'}；行数不一致（模型合并/拆行了）时返回空列表——
    该批次已被标记完整性告警覆盖，细粒度 diff 无法可靠对齐。
    """
    def _parse(text):
        out = []
        for line in text.split('\n'):
            m = _TS_RE.search(line)
            if m:
                content = line[m.end():].strip()
            else:
                content = line.strip()
            # 全空行不参与对齐：校正前后尾随换行/空行差异会造成行数假性不一致
            if not m and not content:
                continue
            out.append((m.group(0) if m else '', content))
        return out

    lo, lc = _parse(orig), _parse(corrected)
    if len(lo) != len(lc):
        return []
    changed = []
    for (ts_a, c_a), (ts_b, c_b) in zip(lo, lc):
        if c_a != c_b:
            changed.append({'ts': ts_a or ts_b, 'before': c_a, 'after': c_b})
    return changed


async def correct_transcript(
    text: str,
    model: str = '',
    sio=None,
    job_id: str = '',
    domain: str = 'default',
    bypass_cache: bool = False,
    round_timeout: float = DEFAULT_ROUND_TIMEOUT,
) -> Tuple[str, int, int, dict]:
    """
    用云端模型校正语音转写文本。

    针对语音转写常见错误：同音错字、专有名词误识别、标点缺失、断句不当。
    保持原意与时间戳标记，只修正明显错误，不增删内容。
    domain: 校正提示词模板（_CORRECTION_PROMPTS 键），未知值回退 default。

    返回：(校正后文本, input_tokens, output_tokens, stats)
      stats = {
        'total_chunks': int,        # 总批次数
        'failed_chunks': int,       # 校正失败/回退原文的批次数
        'integrity_warnings': int,  # 保真校验未通过而回退原文的批次数
        'length_warnings': int,     # 长度异常变化的批次数
        'adopted_chunks': int,      # 采用校正的批次数（2.2）
        'reverted_chunks': int,     # 回退原文的批次数（2.2）
        'units': [dict],            # 逐批事实（不落正文），供 quality_detail / 复核清单
        'warnings': [str],          # 详细告警信息
      }
    """
    model = model or get_default_model_key()
    model_cfg = get_model_by_key(model)
    if not model_cfg:
        raise Exception(NO_MODEL_HINT if not model else f'模型 {model} 不存在')

    stats = {
        'total_chunks': 0, 'failed_chunks': 0,
        'integrity_warnings': 0, 'length_warnings': 0,
        'adopted_chunks': 0, 'reverted_chunks': 0, 'units': [],
        'warnings': [],
    }

    # ★ 空输入直接返回，避免无意义的 API 调用
    if not text or not text.strip():
        if sio:
            from socket_handlers import emit_log
            await emit_log(sio, job_id, '⚠ 校正输入为空，跳过 AI 校正')
        return text or '', 0, 0, stats

    if sio:
        from socket_handlers import emit_progress, emit_log
        _model_label = model_display_label(model)
        await emit_progress(sio, job_id, 'correct', 0, f'AI 校正转录文本（{_model_label}）...')
        await emit_log(sio, job_id, f'🔧 开始 AI 校正（模型: {_model_label}，领域: {_CORRECTION_DOMAIN_LABELS.get(domain, domain)}）')

    # ★ 按行/标记边界分块，避免在时间戳标记中间硬切。
    #   块必须小：实测商汤系模型流式 ~18-40 token/s，600s 单轮总超时下
    #   2 万字块（≈2.5 万输出 token）必超时，8 千字块（≈1 万 token）可在超时内完成；
    #   顺带让进度推送更细、单块失败重试代价更小
    max_chars = 8000
    chunks = _split_by_boundary(text, max_chars)
    stats['total_chunks'] = len(chunks)
    if len(chunks) > 1 and sio:
        from socket_handlers import emit_log
        await emit_log(sio, job_id, f'转录文本较长（{len(text)}字符），分 {len(chunks)} 批校正（按行边界）')

    corrected_parts = []
    all_changed = []
    total_in = 0
    total_out = 0

    async def _call_chunk(i: int, chunk: str):
        """单块校正调用（只有 IO，无共享状态——所以可以并行）。"""
        rules = _CORRECTION_PROMPTS.get(domain, _CORRECTION_PROMPTS['default'])
        prompt = f"""以下是语音识别（ASR）转录的文本。请校正其中的明显错误：

{rules}

【待校正文本】
{chunk}"""
        return await _call_ai(
            model_cfg, prompt, timeout=120.0,
            sio=sio, job_id=job_id, round_label=f'校正批次 {i+1}/{len(chunks)}',
            bypass_cache=bypass_cache, round_timeout=round_timeout,
        )

    # ★ 分块并行（2026-11-01）：校验与统计（①②③④）**必须按块顺序串行**做——
    #   它们读写同一份 stats/all_changed，并行会让计数与改动明细顺序错乱。
    #   因此拆成两段：先并发把每块的原始返回拿到，再按序做校验与记账。
    call_concurrency = ai_batch_concurrency()
    raw_calls: List[tuple] = []
    if len(chunks) > 1 and call_concurrency > 1:
        sem = asyncio.Semaphore(call_concurrency)
        finished = 0

        async def _one(idx: int, chunk: str):
            nonlocal finished
            async with sem:
                out = await _call_chunk(idx, chunk)
                finished += 1
                if sio:
                    from socket_handlers import emit_progress
                    await emit_progress(
                        sio, job_id, 'correct', int(finished / len(chunks) * 100),
                        f'AI 校正中... ({finished}/{len(chunks)} 批已完成，并发 {call_concurrency})')
                return out

        gathered = await asyncio.gather(
            *(_one(i, c) for i, c in enumerate(chunks)),
            return_exceptions=True,
        )
        # 按块顺序决定抛哪一个异常（取消/超时优先原样上抛，其余按首个失败块抛）
        for item in gathered:
            if isinstance(item, BaseException):
                raise item
        raw_calls = list(gathered)
    else:
        for i, chunk in enumerate(chunks):
            pct = int((i + 1) / len(chunks) * 100)
            if sio:
                from socket_handlers import emit_progress
                await emit_progress(sio, job_id, 'correct', pct,
                                    f'AI 校正中... ({i+1}/{len(chunks)})')
            raw_calls.append(await _call_chunk(i, chunk))

    for i, (chunk, call) in enumerate(zip(chunks, raw_calls)):
        content, in_tok, out_tok = call

        used = content
        # ① 失败标记检测：LLM 返回失败哨兵 → 回退原文
        if content.startswith('[处理失败'):
            used = chunk
            stats['failed_chunks'] += 1
            warn = f'批次 {i+1} 校正失败，保留原文'
            stats['warnings'].append(warn)
            if sio:
                from socket_handlers import emit_log
                await emit_log(sio, job_id, f'⚠ {warn}')
        else:
            # ② 保真校验（2026-11-18 / 2.1+2.2）
            #   开关开启：逐行可对齐、标记不丢、高风险改动三件套（口径见 probe-0.1-findings.md）
            #   开关关闭：保留旧的「标记数量相等」判定，行为与改动前一致
            from services.quality_flags import flag as _quality_flag
            structure_ok = True
            if _quality_flag('ENABLE_FIDELITY_CHECK'):
                from services.transcript_fidelity import check_fidelity
                report = check_fidelity(chunk, used)
                unit = report.summary()
                unit['unit_index'] = i
                stats['units'].append(unit)
                if report.adoption_status != 'adopted':
                    stats['integrity_warnings'] += 1
                    stats['reverted_chunks'] += 1
                    used = chunk  # 未通过 → 回退原文，防污染下游总结
                    structure_ok = False
                    reason = next(
                        (x.detail for x in report.issues
                         if x.kind in ('marker_lost', 'low_similarity', 'high_risk',
                                       'empty_output', 'parse_error')),
                        '高风险或结构异常',
                    )
                    warn = f'批次 {i+1} 保真校验未通过（{reason}），完整性/高风险不达标，回退原文'
                    stats['warnings'].append(warn)
                    if sio:
                        from socket_handlers import emit_log
                        await emit_log(sio, job_id, f'⚠ {warn}')
                else:
                    stats['adopted_chunks'] += 1
                    restructure = [x for x in report.issues if x.kind == 'restructure']
                    if restructure and sio:
                        from socket_handlers import emit_log
                        await emit_log(
                            sio, job_id,
                            f'ℹ 批次 {i+1} 行结构变化但标记未丢，按采用处理（{restructure[0].detail}）')
            else:
                # 旧口径：时间戳/说话人标记数量必须一致
                orig_count = _count_markers(chunk)
                corr_count = _count_markers(used)
                if orig_count != corr_count:
                    stats['integrity_warnings'] += 1
                    stats['reverted_chunks'] += 1
                    structure_ok = False
                    warn = f'批次 {i+1} 标记完整性异常（原文 {orig_count} 个 → 校正后 {corr_count} 个），可能丢失时间戳/说话人标记，回退原文'
                    stats['warnings'].append(warn)
                    if sio:
                        from socket_handlers import emit_log
                        await emit_log(sio, job_id, f'⚠ {warn}')
                    used = chunk  # 标记丢失 → 回退原文，防污染下游总结

            # ③ 长度异常检测：变化超 ±30% 标记可疑（加标点会变长，但不应剧变）
            #   注意：仅告警不回退（标点补全合理地会增长），除非同时触发完整性问题
            if structure_ok:  # 未被回退的才做长度告警
                delta = (len(used) - len(chunk)) / max(len(chunk), 1)
                if abs(delta) > 0.30:
                    stats['length_warnings'] += 1
                    warn = f'批次 {i+1} 长度变化 {delta:+.0%}（{len(chunk)}→{len(used)}），请人工复核'
                    stats['warnings'].append(warn)
                    if sio:
                        from socket_handlers import emit_log
                        await emit_log(sio, job_id, f'⚠ {warn}')

        # ④ 逐句改动明细：按时间戳对齐 diff，供结果页「改动明细」与日志复核
        #   （回退原文的批次 used==chunk，diff 自然为空，不会被记成改动）
        all_changed.extend(_diff_lines(chunk, used))
        corrected_parts.append(used)
        total_in += in_tok
        total_out += out_tok

    full_corrected = '\n'.join(corrected_parts)

    # 改动明细入 stats（持久化到 jobs 表；超量截断防 JSON 膨胀）
    stats['changed_count'] = len(all_changed)
    stats['changed_lines'] = all_changed[:100]
    stats['changed_truncated'] = len(all_changed) > 100

    if sio:
        from socket_handlers import emit_progress, emit_log
        await emit_progress(sio, job_id, 'correct', 100, 'AI 校正完成')
        summary = f'✅ 校正完成 | 原文 {len(text)} 字符 → 校正后 {len(full_corrected)} 字符 | 改动 {stats["changed_count"]} 处 | token in={total_in} out={total_out}'
        if stats['failed_chunks'] or stats['integrity_warnings'] or stats['length_warnings']:
            summary += f' | ⚠ 失败{stats["failed_chunks"]}/完整性{stats["integrity_warnings"]}/长度{stats["length_warnings"]} 批次需复核'
        await emit_log(sio, job_id, summary)
        # 改动摘要直接进日志，语义级替换从静默变可见
        if stats['changed_count'] == 0:
            await emit_log(sio, job_id, '✅ 校对零改动：原文没有需要修正的内容')
        else:
            for d in stats['changed_lines'][:15]:
                b = d['before'][:60] + ('…' if len(d['before']) > 60 else '')
                a = d['after'][:60] + ('…' if len(d['after']) > 60 else '')
                await emit_log(sio, job_id, f"✏️ {d['ts']} 「{b}」→「{a}」")
            if stats['changed_count'] > 15:
                await emit_log(sio, job_id, f'…共 {stats["changed_count"]} 处改动，完整明细见结果页「转录文本」tab')

    _record_token_usage(model, total_in, total_out, job_id)
    return full_corrected, total_in, total_out, stats


# 校正失败自动换模型：候选由 db.model_repo.resolve_ai_candidates 统一解析（本次模型 + 兜底环）
# CORRECTION_MAX_FALLBACKS 历史常量已随兜底环改造废弃（2026-10-05）——不再由校正路径自带
# 独立的隐式候选与条数上限，四个 AI 入口共用同一条环。


async def correct_transcript_with_fallback(
    text: str,
    model: str,
    sio=None,
    job_id: str = '',
    domain: str = 'default',
    fallback_models: Optional[List[str]] = None,
    max_fallbacks: Optional[int] = None,
    bypass_cache: bool = False,
    total_timeout: float = 1800.0,
    round_timeout: float = DEFAULT_ROUND_TIMEOUT,
) -> Tuple[str, int, int, dict, str]:
    """correct_transcript 的多模型兜底包装：所选模型不可用时自动换下一个候选。

    ★ 2026-10-05 候选来源改为**统一兜底环**（db.model_repo.resolve_ai_candidates）：
      校正不再用"其余全部有密钥的模型"这套隐式候选，也不再自带条数上限，
      四个 AI 入口（总结/校正/打标签/思维导图）共用同一条用户可排序的环。
      fallback_models / max_fallbacks 保留为**可选覆盖**（仅测试与临时编排用），
      两者都为 None 时走兜底环；显式传入时以传入为准。

    模型"不可用"判定（满足其一即换模型重试）：
    - 调用抛异常（端点/密钥/模型不存在等）；
    - 整批无效：failed_chunks + integrity_warnings == total_chunks > 0，
      即没有任何批次产出可用校正文本（流式不可用的模型每批都拿不到内容）。
    部分批次失败不算不可用——那些批次已逐批回退原文，整体结果仍可用，stats 会告警。
    用户取消（TaskCancelledError）直接上抛，绝不换模型重试。

    ★ total_timeout（2026-10-13）：与 ai_process 同级的**整体超时外壳**。此前只有
      单轮上限，长转录按块累加可以挂数小时；超限按可行动文案抛异常。
      round_timeout：单轮流上限（透传给 correct_transcript → _call_ai）。
      <=0 关闭对应超时。

    返回 (校正后文本, input_tokens, output_tokens, stats, 实际使用的模型 key)。
    token 为**跨候选累计**（换模型重跑是真的又烧了一次，此前只回传最后一个候选）。
    所有候选都不可用时抛出异常（由调用方按"校正失败不影响主流程"兜底）。
    """
    if fallback_models is None:
        from db.model_repo import resolve_ai_candidates
        candidates = resolve_ai_candidates(model)
    else:
        candidates = [model] + [k for k in fallback_models if k != model]
        if max_fallbacks is not None:
            candidates = candidates[:max_fallbacks + 1]
    # 日志统一「引擎-名称」（与模型管理页同一叫法），不打印内部 key
    from db.model_repo import model_display_labels
    labels = model_display_labels(candidates)
    last_error: Optional[Exception] = None
    # ★ 跨候选累计的 token（2026-10-13）：失败候选跑掉的 token 也是真金白银
    spent_in = 0
    spent_out = 0

    async def _try_candidates():
        nonlocal last_error, spent_in, spent_out
        for idx, cand in enumerate(candidates):
            cand_label = labels.get(cand, cand)
            if idx > 0:
                # 换模型决策同时落盘（logger）与推送（socket）：纯 socket 日志服务端排障时不可见
                logger.info(f'[{job_id}] 校正换模型重试（候选 {idx + 1}/{len(candidates)}）：{cand_label}')
                if sio:
                    from socket_handlers import emit_log
                    await emit_log(sio, job_id, f'🔄 自动换模型重试（候选 {idx + 1}/{len(candidates)}）：{cand_label}')
            try:
                corrected, in_tok, out_tok, stats = await correct_transcript(
                    text, model=cand, sio=sio, job_id=job_id, domain=domain,
                    bypass_cache=bypass_cache, round_timeout=round_timeout,
                )
            except TaskCancelledError:
                raise
            except Exception as e:
                last_error = e
                logger.warning(f'[{job_id}] 校正模型 {cand_label} 抛异常：{e}')
                if sio:
                    from socket_handlers import emit_log
                    await emit_log(sio, job_id, f'⚠ 模型 {cand_label} 校正失败：{e}')
                continue

            spent_in += in_tok
            spent_out += out_tok

            total = stats.get('total_chunks', 0)
            dead = stats.get('failed_chunks', 0) + stats.get('integrity_warnings', 0)
            if total > 0 and dead >= total:
                last_error = Exception(f'模型 {cand_label} 全部批次校正无效（失败 {stats.get("failed_chunks", 0)}/完整性 {stats.get("integrity_warnings", 0)}/共 {total} 批）')
                logger.warning(f'[{job_id}] {last_error}，视为该模型不可用')
                if sio:
                    from socket_handlers import emit_log
                    await emit_log(sio, job_id, f'⚠ {last_error}，视为该模型不可用')
                continue

            if idx > 0 and sio:
                from socket_handlers import emit_log
                await emit_log(sio, job_id, f'✅ 已自动切换到模型 {cand_label} 完成校正')
            return corrected, spent_in, spent_out, stats, cand

        raise Exception(
            f'所有候选模型均无法完成校正'
            f'（尝试: {"、".join(labels.get(c, c) for c in candidates)}）；最后原因: {last_error}'
        )

    # ★ 整体超时外壳（2026-10-13）：与 ai_process 的 1800s 同级，防止长转录
    #   按块累加挂数小时；超限抛可行动异常（不是裸 TimeoutError）。
    try:
        if total_timeout and total_timeout > 0:
            return await asyncio.wait_for(_try_candidates(), timeout=total_timeout)
        return await _try_candidates()
    except asyncio.TimeoutError:
        msg = (f'AI 校正整体超时（超过 {int(total_timeout)}s 已自动终止，'
               f'单轮流上限 {int(round_timeout)}s）；可把文本拆小分批校正，'
               f'或在「模型管理」换用更快的模型后重试')
        logger.error(f'[{job_id}] {msg}')
        if sio:
            from socket_handlers import emit_log
            await emit_log(sio, job_id, f'❌ {msg}')
        raise Exception(msg)


# ============ 非流式 AI 调用（2026-10-05）============
async def _post_chat_once(
    model_cfg: Dict[str, Any],
    payload: dict,
    timeout: float,
    bypass_cache: bool = False,
    sio=None,
    job_id: str = '',
) -> Tuple[str, int, int]:
    """单次非流式 chat/completions，返回 (content, in_tok, out_tok)。

    与 _call_ai 的差别：**失败一律抛异常**（不返回哨兵串）。非流式路径（打标签、
    思维导图）的调用方本来就把失败转成"这一项没产出"，由编排层决定换不换模型，
    这里再套一层哨兵只会让真实原因被 startswith 匹配反复误判。

    ★ AI 结果缓存（2026-10-06）：键 = endpoint+model_id+整个 payload（含提示词）。
    """
    import httpx as _httpx
    try:
        payload_sig = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError):
        payload_sig = repr(payload)
    cache_key = ai_cache.make_key(
        'llm_once', model_cfg.get('endpoint', ''),
        model_cfg.get('model_id', model_cfg.get('key', '')), payload_sig,
    )
    if not bypass_cache:
        cached = ai_cache.cache_get(cache_key)
        if cached:
            if sio:
                from socket_handlers import emit_log
                await emit_log(sio, job_id,
                               f"⚡ AI 缓存命中（{cached.get('model') or '未知模型'}，"
                               f"{cached.get('created_at', '')} 生成）——相同内容直接复用上次结果，不重复调用")
            return cached.get('content', ''), 0, 0

    headers = _build_headers(model_cfg)
    async with _httpx.AsyncClient(timeout=timeout, verify=_client_verify(model_cfg)) as client:
        async with llm_throttle.guard(model_cfg['endpoint']):
            resp = await client.post(model_cfg['endpoint'], headers=headers, json=payload)
        if resp.status_code == 429:
            llm_throttle.note_rate_limited(
                model_cfg['endpoint'], getattr(resp, 'headers', {}).get('retry-after'),
            )
        resp.raise_for_status()
        data = resp.json()
        # 链式安全取值：中转/推理类模型可能 200 但没有 content 字段（实测 2026-10-05）
        choice = (data.get('choices') or [{}])[0]
        content = choice.get('message', {}).get('content', '')
        usage = data.get('usage') or {}
        # ★ 输出被预算截断要说清是**我们的配置问题**（2026-11-01）：
        #   思考型模型（minimax/glm/step）的 max_tokens 通常把 reasoning 也算进去，
        #   预算给太小（实测打标签写死 100）→ 思考把额度吃完、正文为空、finish_reason=length。
        #   此前被记成"模型返回空内容"，于是 3 家不同厂商在同一步骤一起被判定"不可用"，
        #   还连累它们被降权——真正该改的是我们的 max_tokens。
        if not (content or '').strip() and (choice.get('finish_reason') or '') == 'length':
            raise OutputTruncatedError(
                f'输出被 max_tokens 截断（本次 max_tokens={payload.get("max_tokens")}，'
                f'思考过程把额度用完了）。这是本侧预算问题，不是渠道故障；'
                f'请调大该步骤的 max_tokens 或改用非思考型模型。'
            )
        if cache_key and (content or '').strip():
            ai_cache.cache_put(
                cache_key, 'llm',
                model_cfg.get('model_id', model_cfg.get('key', '')),
                content, meta={'model_key': model_cfg.get('key', '')},
            )
        return content or '', usage.get('prompt_tokens', 0), usage.get('completion_tokens', 0)


async def run_with_fallback(
    model: str,
    step_name: str,
    timeout: float,
    build_payload: Any,
    sio=None,
    job_id: str = '',
    call_chain: Optional[list] = None,
    on_success: Optional[Any] = None,
    bypass_cache: bool = False,
):
    """非流式 AI 步骤的统一兜底编排：依次试候选模型，异常即换下一个。

    与流式的区别：这里**没有"已吐字"约束**——非流式要么整段拿到、要么什么都没拿到，
    换模型永远是安全的（这是打标签/思维导图能放心兜底的前提）。

    build_payload(model_cfg) -> payload：按候选模型配置拼请求体。
    on_success(content, model_key, in_tok, out_tok) -> Any：成功后的处理与返回值。
    返回 on_success 的结果；全部候选失败则抛出最后一个异常。
    """
    from db.model_repo import resolve_ai_candidates, model_display_labels

    candidates = resolve_ai_candidates(model)
    # 与流式路径同一规则：日志用「引擎-名称」，不打印内部 key
    labels = model_display_labels(candidates)
    if len(candidates) > 1:
        logger.info(f'[{job_id}] {step_name} 兜底环生效，候选顺序: '
                    f'{" → ".join(labels.get(c, c) for c in candidates)}')

    last_error: Optional[Exception] = None
    last_detail: str = ''
    for idx, cand in enumerate(candidates):
        cand_label = labels.get(cand, cand)
        # ★ 每个候选尝试前查取消（2026-10-06 排查）：非流式路径此前全程不查取消，
        #   思考期取消的任务会继续把打标签/导图的剩余候选烧完（实测 d5615485）
        _check_cancelled(job_id)
        model_cfg = get_model_by_key(cand)
        if not model_cfg:
            last_error = Exception(f'模型 {cand_label} 不存在')
            last_detail = '模型不存在'
            if call_chain is not None:
                call_chain.append({'model': cand, 'ok': False, 'reason': last_detail})
            continue
        if idx > 0:
            logger.info(f'[{job_id}] {step_name} 换模型重试（候选 {idx + 1}/{len(candidates)}）：{cand_label}')
            if sio:
                from socket_handlers import emit_log
                await emit_log(sio, job_id, f'🔄 {step_name}自动换模型重试（候选 {idx + 1}/{len(candidates)}）：{cand_label}')
        try:
            content, in_tok, out_tok = await _post_chat_once(
                model_cfg, build_payload(model_cfg), timeout,
                bypass_cache=bypass_cache, sio=sio, job_id=job_id,
            )
        except TaskCancelledError:
            raise
        except OutputTruncatedError as e:
            # ★ 我方 max_tokens 太小，不是渠道故障 → 换候选但不降权（2026-11-01）
            last_error = e
            last_detail = str(e)
            logger.warning(f'[{job_id}] {step_name} 模型 {cand_label} 输出被截断: {last_detail}')
            if call_chain is not None:
                call_chain.append({'model': cand, 'ok': False, 'reason': last_detail})
            continue
        except Exception as e:
            last_error = e
            # ★ 存**人话版**原因而不是原始异常：原始 httpx 异常 str() 只会得到
            #   "403 Forbidden"，而 describe_http_error 能拿到服务端真实原因
            #   （如"无权访问 xxx 分组""账号池耗尽"）。最终抛给上层/推给前端的是这个 detail，
            #   否则一次具体的鉴权/额度失败会被降级成人看不懂的状态码。
            last_detail = describe_http_error(e) if isinstance(e, httpx.HTTPStatusError) else str(e)
            logger.warning(f'[{job_id}] {step_name} 模型 {cand_label} 失败: {last_detail}')
            # 该渠道短期降权（与流式路径同一规则，2026-11-01）
            llm_throttle.note_unusable(model_cfg.get('endpoint', ''), last_detail)
            if call_chain is not None:
                call_chain.append({'model': cand, 'ok': False, 'reason': last_detail})
            continue

        # ★ 零正文视为该候选失败（与流式路径同一不变量）：思考型模型可能只吐
        #   reasoning 就正常返回，content=''——换下一个候选，而不是把空串当结果
        if not (content or '').strip():
            last_error = Exception('模型返回空内容（可能只输出了思考过程）')
            last_detail = str(last_error)
            logger.warning(f'[{job_id}] {step_name} 模型 {cand_label} 返回空内容，视为失败换下一候选')
            llm_throttle.note_unusable(model_cfg.get('endpoint', ''), last_detail)
            if call_chain is not None:
                call_chain.append({'model': cand, 'ok': False, 'reason': last_detail})
            continue

        if call_chain is not None:
            call_chain.append({'model': cand, 'ok': True, 'reason': ''})
        if idx > 0 and sio:
            from socket_handlers import emit_log
            await emit_log(sio, job_id, f'✅ {step_name}已自动切换到模型 {cand_label} 完成')
        return on_success(content, cand, in_tok, out_tok) if on_success else content

    raise Exception(
        f'{step_name}所有候选模型均失败'
        f'（尝试: {"、".join(labels.get(c, c) for c in candidates)}）；'
        f'最后原因: {last_detail or last_error}'
    )


# ============ 思维导图 ============

async def generate_mindmap(
    result_text: str,
    title: str = '',
    model: str = '',
    sio=None,
    job_id: str = '',
    bypass_cache: bool = False,
) -> str:
    """基于总结结果生成 markmap 兼容的 Markdown 思维导图

    调用一次 LLM，把总结文本转为层级化 Markdown。
    返回可直接传给 markmap 渲染的 Markdown 字符串。
    """
    model = model or get_default_model_key()
    model_cfg = get_model_by_key(model)
    if not model_cfg:
        raise Exception(NO_MODEL_HINT if not model else f'模型 {model} 不存在')

    # 截断过长的输入，思维导图不需要完整总结
    text_snippet = result_text[:8000] if len(result_text) > 8000 else result_text

    prompt = f"""你是一个思维导图生成专家。请根据以下视频总结内容，生成一个结构清晰的思维导图（纯 Markdown 格式，用于 markmap 渲染）。

视频标题：{title or '未命名'}

总结内容：
{text_snippet}

请严格按以下规则输出：
1. 第一行必须是 # 标题（作为根节点）
2. 使用 ## 作为一级分支（如：内容概要、章节要点、核心观点、关键概念）
3. 使用 ### 作为二级分支
4. 使用 - 作为叶子节点（具体要点）
5. 每个叶子节点不超过 20 个中文字，简洁有力
6. 层级不超过 4 层
7. 只输出 Markdown 内容，不要加任何解释、前言、后记"""

    # ★ 非流式调用：导图 prompt 短，不走流式，避免智谱断连
    def _build(cfg: dict) -> dict:
        return {
            "model": cfg.get('model_id', cfg.get('key', '')),
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.3,
            # ★ 4096 → 8192（2026-11-01）：思考型模型的 reasoning token 也计入 max_tokens
            #   （实测 11-01 16:05 minimax 生成导图返回空内容、finish_reason=length）。
            #   导图要输出整棵树，思考吃掉一半额度就不够。
            "max_tokens": 8192,
        }

    def _on_ok(content: str, used_model: str, in_tok: int, out_tok: int) -> str:
        _record_token_usage(used_model, in_tok, out_tok, job_id)
        return content

    try:
        return await run_with_fallback(
            model, '思维导图', 120.0, _build, sio=sio, job_id=job_id, on_success=_on_ok,
            bypass_cache=bypass_cache,
        )
    except httpx.HTTPStatusError as e:
        detail = describe_http_error(e)
        logger.error(f'思维导图生成失败: {detail}')
        if sio:
            from socket_handlers import emit_log
            await emit_log(sio, job_id, f'⚠ 思维导图生成失败: {detail}')
        return ''
    except Exception as e:
        logger.error(f'思维导图生成失败: {e}')
        if sio:
            from socket_handlers import emit_log
            await emit_log(sio, job_id, f'⚠ 思维导图生成失败: {e}')
        return ''


# ============ 自动打标签 ============
async def generate_tags(
    text: str,
    model: str = '',
    sio=None,
    job_id: str = '',
    bypass_cache: bool = False,
) -> Optional[List[str]]:
    """用AI分析文本生成3-5个分类标签（走统一兜底环：任一候选失败自动换下一个）

    ★ 返回值语义（2026-10-13 契约 A，原为「失败也返回 []」）——调用方必须能分清
      「调用失败」和「模型没吐出标签」，否则会把"打标签挂了"当成"没有标签"而
      清空已有标签并返回成功：
      - list（非空）：成功且有标签
      - []：调用成功但模型没吐出合法标签数组（解析不出，不算失败）
      - None：**调用失败**（兜底环内全部候选抛异常）
    """
    prompt = f"""请分析以下视频转录文本的内容主题，返回 3-5 个分类标签。
标签要求：
- 每个标签 2-5 个字
- 覆盖：学科领域、内容类型、关键主题
- 可包含思想史、学派、思想家相关标签
- 示例：哲学、现象学、黑格尔、学术讲座
- 只输出 JSON 数组，不要其他内容：["标签1","标签2","标签3"]

转录文本（前 3000 字）：
{text[:3000]}"""

    def _build(model_cfg: dict) -> dict:
        return {
            "model": model_cfg.get('model_id', model_cfg.get('key', DEFAULT_MODEL)),
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.1,
            # ★ 原为 100（2026-11-01 订正）：思考型模型的 reasoning 也算进 max_tokens，
            #   100 的额度被思考吃完 → 正文为空、finish_reason=length。日志实证：
            #   近 7 天 33/35 次「返回空内容」全发生在打标签这一步，且 minimax / stepfun /
            #   书生 三家一起中招——不是三家都坏，是我们给的预算太小。
            #   打标签本身已于同日下线调用，此处保留正确值以免将来复用时再踩。
            "max_tokens": 512,
        }

    def _parse(content: str, used_model: str, in_tok: int, out_tok: int) -> List[str]:
        # ★ token 记账（2026-10-13）：打标签此前**从不记账**（全项目只有 3 处调用
        #   _record_token_usage，它不在其中），真实账单高于系统显示。记**实际使用**
        #   的模型 key 而非请求的那个，与 generate_mindmap 的 _on_ok 同一口径。
        _record_token_usage(used_model, in_tok, out_tok, job_id)
        # 清理 markdown 代码块包裹
        cleaned = content.strip()
        if cleaned.startswith('```'):
            cleaned = re.sub(r'^```\w*\n?', '', cleaned)
            cleaned = re.sub(r'\n?```$', '', cleaned)
        # 提取 JSON 数组
        match = re.search(r'\[.*?\]', cleaned, re.DOTALL)
        if match:
            try:
                tags = json.loads(match.group())
                return [t for t in tags if isinstance(t, str)][:5]
            except json.JSONDecodeError:
                logger.warning(f'打标签：模型返回的 JSON 数组无法解析: {match.group()[:80]}')
        return []

    try:
        return await run_with_fallback(
            model, '打标签', 30.0, _build, sio=sio, job_id=job_id,
            on_success=_parse, bypass_cache=bypass_cache,
        )
    except TaskCancelledError:
        # ★ 必须排在 except Exception 之前（2026-10-13）：TaskCancelledError 是
        #   Exception 子类，被当成普通失败吞成 None 会丢掉取消语义——上层因此把
        #   用户取消的任务继续跑完（或记成"只是没打上标签"）。
        raise
    except Exception as e:
        # 失败返回 None（= 调用失败），不是 []（= 调用成功但没标签）：调用方据此
        # 区分"打标签挂了"和"确实没有标签"，不再清空已有标签后当成功。
        logger.warning(f'[{job_id}] 自动打标签失败（调用失败，返回 None）: {e}')
        if sio:
            from socket_handlers import emit_log
            await emit_log(sio, job_id,
                           f'⚠ 打标签失败（未产出任何标签）: {e}；可稍后重试或在模型管理页换用可用模型')
        return None


# ============ Token 统计 ============
def _record_token_usage(model_key: str, input_tokens: int, output_tokens: int, job_id: str = ''):
    """记录Token使用到数据库"""
    conn = get_connection()
    try:
        conn.execute("""
            INSERT INTO token_usage (job_id, model_key, input_tokens, output_tokens)
            VALUES (?, ?, ?, ?)
        """, (job_id, model_key, input_tokens, output_tokens))
        conn.commit()
    except Exception as e:
        logger.warning(f'Token统计写入失败: {e}')
    finally:
        conn.close()
