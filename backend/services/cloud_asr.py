"""
云端 ASR 转录服务（双 provider 共存，2026-09-12）

- mimo（默认，付费主力）：小米 MiMo-v2.5-ASR，chat/completions 音频多模态姿势。
  messages 只放音频 {"type":"input_audio","input_audio":{"data":"data:audio/mpeg;base64,..."}}，
  **禁带 text 部分**（网关注入提示词，带文本 400）；文本取 choices[0].message.content。
  ¥0.5/小时，10min 素材实测 9.4s，术语最准。
- xingchen（免费档，简单视频用）：硅基流动 XingChenASR-V3.2-Ultra，OpenAI multipart
  /audio/transcriptions 姿势（同旧 SenseVoice 接口），响应 {'text': ...}。
  实测单片 1.7~4.7s 稳定无抖动（SenseVoice 同基建 46~83s，已退役）。

本地仍做静音切分：分片 3~30s；时间轴由分片边界 + 句级后处理提供。
契约与本地 Whisper 引擎一致：返回 (srt_path, txt_path, seg_count)。

错误语义（必须可见可行动，禁止静默吞错）：
- CloudASRConfigError：401/402/403/404 配置与计费类错误（401 密钥无效、402 余额不足、
  403 无权限、404 模型不存在），重试无意义，立即抛给调用方回退并给修复指引
- CloudASRUnavailableError：400/429/5xx/网络错误退避重试耗尽（400 可能是单片内容问题，
  重试耗尽后跳过交给本地补录，不能上升为整体配置失败）
- **例外（2026-11-15）**：400 且响应体命中额度/计费关键词（代金券/余额/欠费/quota/credit…）
  → 按配置错误立即抛，不重试（`_looks_like_billing_error`）
- **付费档只能显式选择**（2026-09-15 收紧）：自动路径（B站字幕抽查、未显式指定 provider 的调用）
  的 provider 走 `preferred_provider()` 单点，**只返回免费槽位**；免费档不可用返回 None
  （调用方回退本地），绝不静默落到付费档（历史泄漏：抽查漏传 provider → 默认 mimo 付费档，
  付费额度在用户不知情时被逐任务消耗）。付费档由用户显式选引擎 `cloud` 时经
  `transcriber._transcribe_by_engine` 传 `provider_for_engine('cloud')` 进入。
分片级韧性（长视频数百片，单片抖动不应整体回退本地）：
- 单片 Unavailable 失败 → 备用引擎补录（XingChen 免费 → firered → Whisper，
  _rescue_failed_chunks），补不回才留空洞
- 全部分片失败且补录无收获 → 抛 CloudASRUnavailableError，调用方整体回退本地 Whisper
- 部分失败 → 返回补录后的结果并在日志/进度条告警
"""
import base64
import json
import logging
import math
import os
import random
import re
import shutil
import subprocess
import threading
import time
import uuid
from concurrent.futures import CancelledError, ThreadPoolExecutor, as_completed
from concurrent.futures import TimeoutError as _FutTimeoutError
from pathlib import Path
from typing import Callable, List, Optional, Tuple

import httpx

from services.transcriber import (
    TranscriptionCancelledError,
    _format_duration,
    _format_mmss,
    _format_srt_time,
    _get_audio_duration_seconds,
)

logger = logging.getLogger(__name__)

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_FFMPEG_BIN = str(_PROJECT_ROOT / "bin" / "ffmpeg.exe")

def _env_float(name: str, default: float) -> float:
    """读正浮点 env，非法/非正值回落默认——一个拼错的 env 不能让整个 import 崩掉。"""
    raw = os.getenv(name)
    if raw in (None, ''):
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        logger.warning(f'环境变量 {name}={raw!r} 不是合法数字，回落默认 {default}')
        return default
    if value <= 0:
        logger.warning(f'环境变量 {name}={raw!r} 必须为正数，回落默认 {default}')
        return default
    return value


def _env_int(name: str, default: int, low: int = 0) -> int:
    """读整数 env（允许 0 = 关闭），非法/越界回落默认。"""
    raw = os.getenv(name)
    if raw in (None, ''):
        return default
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        logger.warning(f'环境变量 {name}={raw!r} 不是合法整数，回落默认 {default}')
        return default
    if value < low:
        logger.warning(f'环境变量 {name}={raw!r} 必须 ≥{low}，回落默认 {default}')
        return default
    return value


# 分片参数：句级字幕粒度（env 可调，2026-10-21 起可管理）
# ★ 下限从 3s 提到 8s：静音探测修好之后，3s 下限会把正常换气切成一堆 3~5s 碎片，
#   请求数暴涨（长视频每次请求都要过限流阀），反而更容易 429；8s 让片均落在 8~30s。
_SEG_MIN = _env_float('ASR_CHUNK_MIN_SECONDS', 8.0)   # 短于该值的静音间隔不切（并入前段）
_SEG_MAX = _env_float('ASR_CHUNK_MAX_SECONDS', 30.0)  # 上限：无静音可切时强制等分
if _SEG_MIN > _SEG_MAX:
    logger.warning(
        f'ASR_CHUNK_MIN_SECONDS({_SEG_MIN}) > ASR_CHUNK_MAX_SECONDS({_SEG_MAX})，'
        f'按下限=上限处理'
    )
    _SEG_MIN = _SEG_MAX
_SILENCE_NOISE_DB = -35  # 静音判定阈值
_SILENCE_MIN_D = 0.5     # 静音最短时长
# 超过该时长却探测到 0 段静音 → 打可行动告警（正常语音不可能全程无停顿）
_SILENCE_WARN_MIN_DURATION = 120.0

# API 调用
# 旧 SenseVoice 是排队式推理（单片延迟 1s~360s 随机抖动）；mimo 中位 ~4s，
# ReadTimeout，重试后多数即返回 200）：单次超时放宽到 180s，env ASR_CLOUD_TIMEOUT 可调
_TIMEOUT_PER_CALL = 180.0
_MAX_RETRIES = 3
_BACKOFF_CAP = 8.0
# 有界并发：SiliconFlow 限流为账号级 RPM/TPM（L0 免费档 RPM 1000），
# 8 路并发 + 429 退避重试自适应兜底；env ASR_CLOUD_CONCURRENCY 可调（上限 16）
_DEFAULT_CONCURRENCY = 8
# 429 后 provider 级全局冷却默认秒数（实测 MiMo 限流窗口约 45s，20s 起步 + 退避可覆盖）
_DEFAULT_COOLDOWN = 20.0
# 取消/失败后等待在飞分片线程收尾的上限（秒）。超过就放弃等待并记日志：
# 一次在飞的云端请求最长 _call_timeout()（默认 180s），不能为收尾把「取消」卡成更久。
_INFLIGHT_DRAIN_TIMEOUT = _env_float('ASR_CLOUD_DRAIN_SECONDS', 30.0)

# ============ 段级重试（2026-11-03） ============
# 原先只有「单片 3 次重试」：provider 级瞬时故障（网络瞬断 / 429 冷却窗盖住全部重试 /
# 5xx 抖动）会让所有片在同一个故障窗口里全灭，然后整条转录直接降级本地 Whisper——
# 并发上传的成果全部作废，本地还慢一个数量级。下面这组参数让它在换引擎前先在
# **同一 provider 上整段再来一轮**（默认 1 次），仍失败才交给补录/回退。
_ASR_ROUNDS = _env_int('ASR_CLOUD_ROUNDS', 1)                      # 初次之外的额外重试轮数（0=关）
_ASR_ROUND_COOLDOWN = _env_float('ASR_CLOUD_ROUND_COOLDOWN', 8.0)  # 整段重试前的冷却（等故障窗口过去）
_ASR_ROUND_MIN_FAIL_RATIO = _env_float('ASR_CLOUD_ROUND_MIN_FAIL_RATIO', 0.5)
_ASR_BREAK_STREAK_MIN = _env_int('ASR_CLOUD_BREAK_STREAK', 4, low=1)
# 分片导出与时长探测的并发（2026-11-03）：长音频 185 片逐片串行 = 2~3 分钟纯等待，
# 而每片是独立的 16k 单声道 mp3（导出）或一次 ffprobe（探测），彼此无依赖。
# 1 = 精确回退旧的串行行为（低配机器或因导出失败排查时用）。
_EXPORT_WORKERS = _env_int('ASR_CHUNK_EXPORT_WORKERS', 4, low=1)
# 值得整段重试的失败类型：provider 级瞬时故障。
# bad_audio(400)/empty(200 空文本) 是内容或模型输出问题，换个时间点重试也是同样结果，
# 白白多等一轮不如直接交补录（补录会换引擎，成功率更高）。
_ROUND_RETRY_KINDS = ('network', 'rate_limit', 'server', 'aborted', 'unknown')


def _chunk_retry_rounds() -> int:
    """整段重试轮数（初次之外）。0 = 关闭，行为与改造前一致。"""
    return max(0, _ASR_ROUNDS)


def _chunk_round_cooldown() -> float:
    """整段重试前的冷却秒数：给瞬时故障一个过去的时间窗。"""
    return max(0.0, _ASR_ROUND_COOLDOWN)

# 富文本标签（<|HAPPY|> / <|BGM|> / <|zh|> 等）防御性清洗（多 provider 通用）
_RICH_TAG_RE = re.compile(r'<\|[A-Za-z_]+\|>')
# silencedetect 输出解析
_SILENCE_START_RE = re.compile(r'silence_start:\s*([\d.]+)')
_SILENCE_END_RE = re.compile(r'silence_end:\s*([\d.]+)')
# 分片补录用 Whisper 提示词（与字幕抽查同语义：锁简体防中文幻觉英文）
_ZH_RESCUE_PROMPT = '以下是简体中文。'

# 句级字幕切分：云端 API 只回纯文本、无时间戳，若把整个分片文本塞进一条字幕，
# SRT 会退化成「一片一行」（3~30s 一坨），与本地 Whisper 的句级体验明显退化。
# 写盘前按句末标点切句、再按字符数比例把分片时长分配给各句——不增加任何
# API 调用/成本，纯本地后处理，即可把字幕粒度拉回句级。
_SUB_SENT_END = '。！？!?…；;'   # 句末标点（含中英）
_SUB_CLOSERS = '”"』」）)】]'      # 句末标点后可能跟随的收尾符号，一并并入前句
_SUB_MIN_CHARS = 4               # 短于该长度的碎片并入前句，避免字幕抖动
_SUB_MAX_CHARS = 40              # 单条字幕硬上限：无标点长句在此强制断开
_SUB_HARD_BREAK = '，,、 '        # 强制断句时优先选择的次级停顿符


class CloudASRConfigError(Exception):
    """云端 ASR 配置类错误（401/403/404/未配置），修复前重试无意义。"""


class CloudASRUnavailableError(Exception):
    """云端 ASR 暂不可用（429/5xx/网络），重试耗尽后抛出。

    kind（2026-11-03）是失败分类，供上层判定「值不值得整段再来一遍」：
    - network / rate_limit / server：provider 级瞬时故障，重试一轮有机会自愈；
    - bad_audio（400）/ empty（200 空文本）：内容或模型输出问题，换时间点重试同样结果；
    - aborted：被本轮熔断主动撤下，从未发出请求。
    """

    def __init__(self, message: str, kind: str = 'unknown') -> None:
        super().__init__(message)
        self.kind = kind


_DEFAULT_FREE_ENDPOINT = 'https://api.siliconflow.cn/v1/audio/transcriptions'
_DEFAULT_FREE_MODEL = 'XingChenAGI/XingChenASR-V3.2-Ultra'
_DEFAULT_PAID_ENDPOINT = 'https://api.xiaomimimo.com/v1/chat/completions'
_DEFAULT_PAID_MODEL = 'mimo-v2.5-asr'

# 内置 provider 的简短运行时标签（日志/进度条用；自定义 provider 取 DB 里的名称）
_PROVIDER_LABELS = {
    'mimo': 'MiMo-ASR',
    'xingchen': 'XingChen-ASR',
    'groq': 'Groq-Whisper',
    'cloudflare': 'Cloudflare-Whisper',
    'teleai': '天翼星辰-ASR',
}

# 免费槽位内置 provider → config.py 属性名与默认端点/模型（2026-11-15 扩到四家）。
# 这是「DB 缺行时的读取兜底 + 首次播种初值」的唯一映射表：加一家免费服务商只改这里。
# 选型依据（2026-11-15 实测端点可达 + 官方配额）：都在免费档，且 Groq/Gitee 走 OpenAI
# multipart 姿势（零代码接入），Cloudflare 走自家 JSON+base64 姿势（见 _request_cloudflare）。
_FREE_PROVIDER_SPECS = {
    'xingchen': {
        'enabled': 'ASR_FREE_ENABLED', 'endpoint': 'ASR_FREE_ENDPOINT',
        'api_key': 'ASR_FREE_API_KEY', 'model': 'ASR_FREE_MODEL',
        'default_endpoint': _DEFAULT_FREE_ENDPOINT,
        'default_model': _DEFAULT_FREE_MODEL,
        'api': 'multipart',
    },
    'groq': {
        'enabled': 'ASR_GROQ_ENABLED', 'endpoint': 'ASR_GROQ_ENDPOINT',
        'api_key': 'ASR_GROQ_API_KEY', 'model': 'ASR_GROQ_MODEL',
        'default_endpoint': 'https://api.groq.com/openai/v1/audio/transcriptions',
        'default_model': 'whisper-large-v3-turbo',
        'api': 'multipart',
    },
    'gitee': {
        # 2026-11-17 退役：该账号实测所有 ASR 模型返回 400「无可用代金券」（免费额度未生效），
        # 保留 spec 只为老库兜底读配置；`asr_repo.RETIRED_PROVIDERS` 会清掉 DB 行。
        'enabled': 'ASR_GITEE_ENABLED', 'endpoint': 'ASR_GITEE_ENDPOINT',
        'api_key': 'ASR_GITEE_API_KEY', 'model': 'ASR_GITEE_MODEL',
        'default_endpoint': 'https://ai.gitee.com/v1/audio/transcriptions',
        'default_model': 'whisper-large-v3',
        'api': 'multipart',
    },
    'cloudflare': {
        'enabled': 'ASR_CF_ENABLED', 'endpoint': 'ASR_CF_ENDPOINT',
        'api_key': 'ASR_CF_API_KEY', 'model': 'ASR_CF_MODEL',
        # account_id 与模型名都拼在 URL 上（Cloudflare 没有独立的 model 表单字段）
        'default_endpoint': ('https://api.cloudflare.com/client/v4/accounts/'
                             '<account_id>/ai/run/@cf/openai/whisper-large-v3-turbo'),
        'default_model': '@cf/openai/whisper-large-v3-turbo',
        'api': 'cloudflare',
    },
}

# 付费槽位（cloud）内置 provider。stepfun 走 OpenAI multipart（模型 2.5-asr，¥0.15~0.45/h）；
# stepfun3 走阶跃自家的 SSE 接口（stepaudio-3-asr-max，¥7.50/h，2026-11-23 11:59 前限免）。
# 为什么分两个 provider：3-max **不在** /v1/audio/transcriptions 的支持列表里（文档只列
# stepaudio-2.5-asr / step-asr），只能用 /v1/audio/asr/sse，姿势不同（JSON+base64）。
_PAID_PROVIDER_SPECS = {
    'stepfun': {
        'enabled': 'ASR_STEPFUN_ENABLED', 'endpoint': 'ASR_STEPFUN_ENDPOINT',
        'api_key': 'ASR_STEPFUN_API_KEY', 'model': 'ASR_STEPFUN_MODEL',
        'default_endpoint': 'https://api.stepfun.com/v1/audio/transcriptions',
        'default_model': 'stepaudio-2.5-asr',
        'api': 'multipart',
    },
    'stepfun3': {
        'enabled': 'ASR_STEPFUN3_ENABLED', 'endpoint': 'ASR_STEPFUN3_ENDPOINT',
        'api_key': 'ASR_STEPFUN3_API_KEY', 'model': 'ASR_STEPFUN3_MODEL',
        'default_endpoint': 'https://api.stepfun.com/v1/audio/asr/sse',
        'default_model': 'stepaudio-3-asr-max',
        'api': 'stepfun_sse',
    },
    # 2026-12-14：天翼星辰 largeFileTrans（算法 2202034）作为**内置种子**加入，
    # 目的仅是让它在模型管理页 ASR 引擎列表里"看得见"（默认停用、Key 为空，不参与路由）。
    # 真正启用仍需用户在管理页填自己的 Key + extra_json 里的公网托管配置。
    # 只收公网 file_link，姿势 teleai_async；回查地址由提交响应动态给出，不写死。
    'teleai': {
        'enabled': 'ASR_TELEAI_ENABLED', 'endpoint': 'ASR_TELEAI_ENDPOINT',
        'api_key': 'ASR_TELEAI_API_KEY', 'model': 'ASR_TELEAI_MODEL',
        'default_endpoint': 'https://api-maas.teleai.com.cn/aipaas/voice/v1/tts/largeFileTrans',
        'default_model': '2202034',
        'api': 'teleai_async',
    },
}

# multipart 姿势的**逐 provider 额外表单字段**（2026-11-17）：阶跃的 response_format 是
# 必填项，缺了直接 400；而其它家（硅基/Groq）不一定认这个字段，所以不能全局加。
_PROVIDER_EXTRA_FORM = {
    'stepfun': {'response_format': 'json'},
}

# 明确不接受 language 表单字段的 provider：阶跃 transcriptions 的参数表里没有 language，
# 多传未知字段有 400 风险（Groq/硅基都支持，不受影响）。
_PROVIDER_NO_LANGUAGE = frozenset({'stepfun'})


def _config_provider_cfg(provider: str = 'mimo') -> dict:
    """纯 config.py 读取（不查库）。

    两个用途：①DB 无该 provider 时的读取兜底；②内置 provider 首次播种的初始值。
    不查库是为了避免 db → services 的循环导入。getattr 容错便于测试 monkeypatch。
    """
    import config as _config
    spec = _FREE_PROVIDER_SPECS.get(provider) or _PAID_PROVIDER_SPECS.get(provider)
    if spec:
        return {
            'enabled': bool(getattr(_config, spec['enabled'], True)),
            'endpoint': getattr(_config, spec['endpoint'], spec['default_endpoint']),
            'api_key': getattr(_config, spec['api_key'], ''),
            'model': getattr(_config, spec['model'], spec['default_model']),
            'api': spec['api'],
        }
    return {
        'enabled': bool(getattr(_config, 'ASR_CLOUD_ENABLED', False)),
        'endpoint': getattr(_config, 'ASR_CLOUD_ENDPOINT', _DEFAULT_PAID_ENDPOINT),
        'api_key': getattr(_config, 'ASR_CLOUD_API_KEY', ''),
        'model': getattr(_config, 'ASR_CLOUD_MODEL', _DEFAULT_PAID_MODEL),
        'api': 'chat',
    }


def _provider_cfg(provider: str = 'mimo') -> dict:
    """云端 provider 配置的**唯一读取点**：DB 优先，未命中回退 config.py。

    - DB（`asr_providers` 表，模型管理页可改）命中即返回，改配置无需重启服务；
    - 未命中（表未初始化/回滚到旧版本）回退 config.py，行为与改造前一致。

    返回结构固定：enabled / endpoint / api_key / model / api / name / engine /
    concurrency / timeout / rate_limit_qps / cooldown_seconds / max_retries。
    后六项是 2026-10-21 起可管理的限流与重试参数（NULL = 用槽位/全局默认）。
    """
    from db import asr_repo
    row = asr_repo.get_provider(provider)
    if row:
        data = dict(row)
        return {
            'enabled': bool(data.get('enabled')),
            'endpoint': data.get('endpoint') or '',
            'api_key': data.get('api_key') or '',
            'model': data.get('model') or '',
            # 请求姿势决定请求体构造与响应解析分支（见 _do_request / _extract_asr_text）
            # 未知值一律落 chat（与改造前一致），避免脏数据把请求构造打进死分支
            'api': data.get('api') if data.get('api') in (
                'multipart', 'cloudflare', 'stepfun_sse', 'unisound_async', 'teleai_async') else 'chat',
            'name': data.get('name') or provider,
            # 管理台粘贴的额外请求体 JSON（目前只对 unisound_async 生效）
            'extra_json': data.get('extra_json') or '',
            'engine': data.get('engine') or 'cloud',
            'provider': provider,
            'extra_form': _PROVIDER_EXTRA_FORM.get(provider, {}),
            'concurrency': data.get('concurrency'),
            'timeout': data.get('timeout'),
            'rate_limit_qps': data.get('rate_limit_qps'),
            'cooldown_seconds': data.get('cooldown_seconds'),
            'max_retries': data.get('max_retries'),
        }
    cfg = _config_provider_cfg(provider)
    cfg['name'] = _PROVIDER_LABELS.get(provider, provider)
    cfg['engine'] = 'cloud_free' if provider in _FREE_PROVIDER_SPECS else 'cloud'
    cfg['provider'] = provider
    cfg['extra_form'] = _PROVIDER_EXTRA_FORM.get(provider, {})
    cfg['extra_json'] = ''
    cfg.update({'concurrency': None, 'timeout': None, 'rate_limit_qps': None,
                'cooldown_seconds': None, 'max_retries': None})
    return cfg


# 语种 → 该语种优先的免费档 provider（2026-11-15 用户要求）。
#
# 背景：中文口语/专业词上 Whisper 系明显弱于电信星辰（实测「核磁」→「贺赐/核词」、
# 「彩超」→「菜炒/采钞」，还会出现整句重复循环），但英文/多语种恰好反过来。
# 所以：**只有用户显式选英文时才切到 Groq**，其余一律按槽位顺序（中文主力 XingChen）。
# 想加语种偏好只改这张表；被点名的 provider 必须「启用 + 已配置」，否则回退槽位顺序
# ——绝不因为没填 Key 就让整条链没有 provider。
_LANG_PREFERRED_PROVIDERS = {'en': ('groq',)}


def _lang_preferred_provider(engine: str, language: Optional[str]) -> Optional[str]:
    """按显式语种挑免费档 provider（仅 cloud_free 槽位有意义，回退返回 None）。"""
    if engine != 'cloud_free' or not language:
        return None
    from db import asr_repo
    lang = str(language).strip().lower()[:2]
    for candidate in _LANG_PREFERRED_PROVIDERS.get(lang, ()):
        row = asr_repo.get_provider(candidate)
        if not row or not row.get('enabled') or row.get('engine') != 'cloud_free':
            continue
        if not cloud_asr_configured(candidate):
            continue
        return candidate
    return None


def resolve_provider_override(engine: str, provider: str) -> str:
    """复合值 `engine::provider` 里的 provider 校验（工作台直选具体服务商用）。

    只有「存在 + 属于该槽位 + 已启用 + 端点/密钥齐全」才生效；否则返回空串，
    由调用方回落到槽位首选，并打 warning——不静默丢弃用户选择，也不静默换成别的服务商。
    """
    if not provider:
        return ''
    from db import asr_repo
    row = asr_repo.get_provider(provider)
    if not row:
        logger.warning(f'指定的 ASR provider 不存在（{provider}），回落到槽位首选')
        return ''
    if row.get('engine') != engine:
        logger.warning(
            f'ASR provider {provider} 属于 {row.get("engine")} 槽位，与所选引擎 {engine} 不符，已忽略')
        return ''
    if not row.get('enabled') or not cloud_asr_configured(provider):
        logger.warning(f'ASR provider {provider} 未启用或端点/密钥不完整，回落到槽位首选')
        return ''
    return provider


def provider_for_engine(engine: str, language: Optional[str] = None,
                        override: str = '') -> Optional[str]:
    """引擎槽位（cloud / cloud_free）→ 运行时首选 provider key；槽位无可用 provider 返回 None。

    单点：transcriber 的引擎路由与分片补录链都经此取 provider，不要在别处硬编码 provider 名。
    `language`（显式语种）只影响 cloud_free 槽位的取舍：英文优先 Groq，其余按 sort_order。
    `override`（工作台直选的具体 provider）：校验通过时**优先于**槽位首选与语种偏好。
    """
    if override:
        chosen = resolve_provider_override(engine, override)
        if chosen:
            return chosen
    from db import asr_repo
    preferred = _lang_preferred_provider(engine, language)
    if preferred:
        return preferred
    return asr_repo.get_provider_for_engine(engine)


def preferred_provider(language: Optional[str] = None) -> Optional[str]:
    """**自动路径**（B站字幕抽查、未显式指定 provider 的调用）的云端 provider 单点。

    ★ 策略（2026-09-15 收紧，勿放宽回「免费档不可用就用付费档」）：
    **只返回免费槽位（`cloud_free`）的可用 provider**；免费档未配置/停用/缺密钥 → 返回 None，
    调用方直接回退本地 Whisper。

    为什么不再回退付费槽位：抽查是「每个任务都会发生」的隐式调用，付费档作为默认兜底
    曾让付费额度在用户毫不知情时被逐任务消耗（历史泄漏：抽查漏传 provider → 默认 mimo）。
    付费档**只能由用户显式选择引擎 `cloud`** 触发，不在本函数职责内
    （要停用免费档就在「模型管理 → ASR 模型」停用它）。
    """
    key = provider_for_engine('cloud_free', language=language)
    if key and cloud_asr_configured(key):
        return key
    return None


def provider_label(provider: str) -> str:
    """运行时显示名：内置用简短标签（进度条/日志），自定义 provider 用其名称。"""
    if provider in _PROVIDER_LABELS:
        return _PROVIDER_LABELS[provider]
    from db import asr_repo
    row = asr_repo.get_provider(provider)
    return (row or {}).get('name') or provider


def _asr_cfg() -> dict:
    """默认云端 provider（mimo 槽位的首选 provider）配置，供 /api/asr/status 等使用。"""
    return _provider_cfg(provider_for_engine('cloud') or 'mimo')


def cloud_asr_configured(provider: str = 'mimo') -> bool:
    """指定云端 provider 是否已配置可用（开关开 + 端点 + 密钥齐全）。"""
    cfg = _provider_cfg(provider)
    return cfg['enabled'] and bool(cfg['endpoint']) and bool(cfg['api_key'])


def _coerce_int(raw, default: int, low: int = 1, high: int = 16) -> int:
    try:
        return max(low, min(int(raw), high))
    except (TypeError, ValueError):
        return default


# 槽位默认并发（2026-10-21 实测依据）：
#   付费档 MiMo：单任务 8 路时 0 次 429；两个长任务（2×8=16 路）同时启动后
#   1 秒内开始 100% 429（568/715 次请求）。上限窗口约 8~10 路，留一半余量取 4。
#   免费档 SiliconFlow：账号级 RPM 高，8 路实测稳定（188 片补录零失败）。
_SLOT_DEFAULT_CONCURRENCY = {'cloud': 4, 'cloud_free': 8}


def _effective_concurrency(provider: Optional[str] = None) -> int:
    """实际并发路数：provider.concurrency → env（显式运维覆盖）→ 槽位默认 → config 兜底。

    单点：分片线程池与补录线程池都走这里，不要再各自读 env。

    为什么槽位默认优先于 config.py 的 `ASR_CLOUD_CONCURRENCY`：那是历史遗留的**全局**
    值（本机为 8），无法区分"用户显式设置"与"当年随手写的默认值"；若让它压过槽位默认，
    付费档会继续按 8 路跑（两任务叠加 = 16 路，正是 429 风暴的直接原因）。
    真要用全局值强行覆盖，设环境变量 `ASR_CLOUD_CONCURRENCY`（进程级、显式）。
    """
    cfg = _provider_cfg(provider) if provider else {}
    raw = cfg.get('concurrency')
    if raw:
        return _coerce_int(raw, _DEFAULT_CONCURRENCY)
    env_raw = os.getenv('ASR_CLOUD_CONCURRENCY')
    # 用「非空」判断而非真值：env 显式设 0 要按旧语义钳到 1（0 不代表"走默认"）
    if env_raw is not None and env_raw != '':
        return _coerce_int(env_raw, _DEFAULT_CONCURRENCY)
    engine = cfg.get('engine') or ''
    if engine in _SLOT_DEFAULT_CONCURRENCY:
        return _SLOT_DEFAULT_CONCURRENCY[engine]
    # 无槽位信息（provider=None，兼容入口/历史调用）：沿用 config 全局值
    import config as _config
    cfg_raw = getattr(_config, 'ASR_CLOUD_CONCURRENCY', None)
    if cfg_raw is not None and cfg_raw != '':
        return _coerce_int(cfg_raw, _DEFAULT_CONCURRENCY)
    return _DEFAULT_CONCURRENCY


def _concurrency(provider: Optional[str] = None) -> int:
    """兼容入口（历史调用/测试）：不传 provider 时按全局默认。"""
    return _effective_concurrency(provider)


def _call_timeout(provider: Optional[str] = None) -> float:
    """单次云端调用超时秒数：provider.timeout → env ASR_CLOUD_TIMEOUT → 180s。"""
    if provider:
        raw = _provider_cfg(provider).get('timeout')
        try:
            value = float(raw)
            if value > 0:
                return value
        except (TypeError, ValueError):
            pass
    raw = os.getenv('ASR_CLOUD_TIMEOUT')
    try:
        value = float(raw)
        return value if value > 0 else _TIMEOUT_PER_CALL
    except (TypeError, ValueError):
        return _TIMEOUT_PER_CALL


def _provider_max_retries(provider: Optional[str] = None) -> int:
    """单片重试次数：provider.max_retries → 默认 3。"""
    if provider:
        raw = _provider_cfg(provider).get('max_retries')
        try:
            value = int(raw)
            if value > 0:
                return min(value, 10)
        except (TypeError, ValueError):
            pass
    return _MAX_RETRIES


# ============ provider 级共享限流（令牌桶 + 429 全局冷却） ============

class _ProviderThrottle:
    """同一 provider 的所有并发分片共享一个限流器。

    为什么需要（2026-10-21 实测）：429 后每片各自按 1s/2s 退避重试，**没有全局协调**，
    16 片在同一秒一起重试 → QPS 冲到 21（高于在飞线程数，即重试叠加）→ 限流窗口
    从数十秒被拖成 45 秒，568 次请求全撞 429，最终 60% 的分片由免费档补录。
    这里做两件事：
    1. `rate_limit_qps > 0` 时用令牌桶把**总**发出速率压到配置值（重试也要取令牌）；
    2. 收到 429 立刻进入 provider 级冷却窗（`cooldown_seconds`），冷却期内所有分片
       在 acquire 处等待，不再齐射。

    qps 未配置（NULL/0）时不限速，保持旧行为——只有并发数约束。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tokens = 0.0
        self._last_refill = time.monotonic()
        self._qps = 0.0
        self._cooldown = _DEFAULT_COOLDOWN
        self._cooldown_until = 0.0
        self._max_in_flight = 0
        self.in_flight = 0
        self.total = 0
        self.success = 0
        self.failures = 0
        self.rate_limited = 0
        self.last_status = 0
        self.last_429_at = 0.0
        self.peak_in_flight = 0
        self._configured = False

    def configure(self, qps=None, cooldown=None, max_in_flight=None) -> None:
        """更新配置。**只有首次配置**才预置 1 个令牌。

        ★ 复查修正（2026-10-21）：原实现每次 configure 都 `_tokens = max(_tokens, 1.0)`
        并把 `_last_refill` 重置为当前时刻。而 `transcribe_file` **每片都会 configure**，
        等于每个请求都白送一个令牌、且累积时间被反复清零 —— 配了 `rate_limit_qps`
        也完全不限速。令牌桶必须在锁内按单调时钟自然累积，配置更新只改参数。
        """
        with self._lock:
            try:
                self._qps = max(0.0, float(qps or 0))
            except (TypeError, ValueError):
                self._qps = 0.0
            try:
                self._cooldown = max(0.0, float(
                    cooldown if cooldown is not None else _DEFAULT_COOLDOWN))
            except (TypeError, ValueError):
                self._cooldown = _DEFAULT_COOLDOWN
            try:
                self._max_in_flight = max(0, int(max_in_flight or 0))
            except (TypeError, ValueError):
                self._max_in_flight = 0
            if not self._configured:
                # 首次：给 1 个令牌，避免 qps=1 时白等 1 秒才发第一个请求
                self._tokens = 1.0
                self._last_refill = time.monotonic()
                self._configured = True

    def acquire(self, cancel_event: Optional[threading.Event] = None) -> None:
        """取一个发送许可（冷却中/令牌不足/在飞已满时阻塞，可被 cancel_event 打断）。

        ★ `max_in_flight` 是**跨任务**的总闸：两个云端任务各起 4 路线程池时，
        打同一 provider 的在飞请求总数仍被压到 4——只限单任务线程池等于没限
        （2026-10-21 实测：两个任务各 8 路叠打即 100% 429）。
        """
        while True:
            with self._lock:
                now = time.monotonic()
                if self._max_in_flight and self.in_flight >= self._max_in_flight:
                    wait = 0.05
                elif now < self._cooldown_until:
                    wait = self._cooldown_until - now
                elif self._qps > 0:
                    self._tokens = min(
                        self._qps, self._tokens + (now - self._last_refill) * self._qps)
                    self._last_refill = now
                    if self._tokens >= 1.0:
                        self._tokens -= 1.0
                        self.in_flight += 1
                        self.peak_in_flight = max(self.peak_in_flight, self.in_flight)
                        self.total += 1
                        return
                    wait = (1.0 - self._tokens) / self._qps
                else:
                    self._last_refill = now
                    self.in_flight += 1
                    self.peak_in_flight = max(self.peak_in_flight, self.in_flight)
                    self.total += 1
                    return
            # 分片 sleep：保证取消能在 0.5s 内生效
            wait = min(max(wait, 0.02), 0.5)
            if cancel_event is not None:
                if cancel_event.wait(wait):
                    raise TranscriptionCancelledError('用户取消，转录中止')
            else:
                time.sleep(wait)

    def note_result(self, status_code: Optional[int], retry_after: Optional[float] = None) -> None:
        """记录一次请求结果；429 触发全局冷却。"""
        with self._lock:
            self.in_flight = max(0, self.in_flight - 1)
            if status_code is None:
                self.failures += 1
                return
            self.last_status = status_code
            if status_code == 429:
                self.rate_limited += 1
                self.last_429_at = time.time()
                cd = max(self._cooldown, float(retry_after or 0))
                self._cooldown_until = max(self._cooldown_until, time.monotonic() + cd)
            elif 200 <= status_code < 300:
                self.success += 1
            else:
                self.failures += 1

    def snapshot(self) -> dict:
        with self._lock:
            return {
                'in_flight': self.in_flight,
                'total': self.total,
                'success': self.success,
                'failures': self.failures,
                'rate_limited': self.rate_limited,
                'last_status': self.last_status,
                'cooldown_remaining': round(max(0.0, self._cooldown_until - time.monotonic()), 1),
                'qps_limit': round(self._qps, 2),
                'cooldown_seconds': round(self._cooldown, 1),
                'max_in_flight': self._max_in_flight,
                'peak_in_flight': self.peak_in_flight,
            }


_throttles: dict = {}
_throttles_lock = threading.Lock()


def _throttle(provider: str) -> _ProviderThrottle:
    """provider → 单例限流器（跨任务共享：两个任务同时打同一家时也受同一套节流）。"""
    with _throttles_lock:
        throttle = _throttles.get(provider)
        if throttle is None:
            throttle = _ProviderThrottle()
            _throttles[provider] = throttle
        return throttle


def reset_throttles() -> None:
    """清空限流器（测试隔离用；生产不需调用）。"""
    with _throttles_lock:
        _throttles.clear()


def throttle_snapshot(provider: str) -> dict:
    """供 /api/asr/overview 展示：冷却中/在飞数/累计 429。"""
    with _throttles_lock:
        throttle = _throttles.get(provider)
    return throttle.snapshot() if throttle else {
        'in_flight': 0, 'total': 0, 'success': 0, 'failures': 0,
        'rate_limited': 0, 'last_status': 0, 'cooldown_remaining': 0.0,
        'qps_limit': 0.0, 'cooldown_seconds': 0.0,
    }


def _retry_after_seconds(resp) -> Optional[float]:
    """读 Retry-After 响应头（秒）。服务端限流窗口的权威值，优先于本地退避。"""
    try:
        raw = resp.headers.get('Retry-After')
        if not raw:
            return None
        return max(0.0, float(str(raw).strip()))
    except (AttributeError, TypeError, ValueError):
        return None


def _backoff_delay(attempt: int, retry_after: Optional[float] = None) -> float:
    """第 attempt 次重试前的等待：Retry-After 优先，否则指数退避 + ±25% 抖动。

    抖动是防同步重试风暴的关键：16 片同时失败时，无抖动会让它们在**同一毫秒**
    再次齐射（2026-10-21 实测 QPS 21 > 在飞 16 就是这个形态）。
    """
    if retry_after is not None:
        return min(max(retry_after, 0.2), 60.0)
    base = min(2 ** attempt, _BACKOFF_CAP)
    return base + base * random.uniform(0.0, 0.25)


def strip_rich_tags(text: str) -> str:
    """清洗富文本标签并归一化空白。"""
    if not text:
        return ''
    cleaned = _RICH_TAG_RE.sub(' ', text)
    return re.sub(r'\s+', ' ', cleaned).strip()


def _hard_split_long(sentence: str) -> List[str]:
    """把无标点长句在次级停顿符（逗号/顿号/空格）附近断开（纯函数）。"""
    parts: List[str] = []
    start = 0
    n = len(sentence)
    while n - start > _SUB_MAX_CHARS:
        end = start + _SUB_MAX_CHARS
        window = sentence[start:end]
        cut = -1
        # 从窗口末尾往回找最近的次级停顿符（保证不切得太短）
        for j in range(len(window) - 1, _SUB_MIN_CHARS - 1, -1):
            if window[j] in _SUB_HARD_BREAK:
                cut = start + j + 1
                break
        if cut <= start:
            cut = end
        parts.append(sentence[start:cut].strip())
        start = cut
    if start < n:
        parts.append(sentence[start:].strip())
    return [p for p in parts if p]


def split_sentences(text: str) -> List[str]:
    """把一段纯文本切成句级片段（纯函数，单测覆盖）。

    规则：
    1. 以句末标点（``。！？!?…；;``）或换行断句；英文句点仅在后面是空白/结尾时算句末
       （避免把小数/缩写切开）；句末标点后紧跟的引号括号并入前句
    2. 过短片段（< ``_SUB_MIN_CHARS``）并入前句，避免字幕碎片
    3. 超长无标点句子（> ``_SUB_MAX_CHARS``）在次级停顿符附近强制断开

    返回去除空白后的句列表；空输入返回 ``[]``。无标点时整段 = 1 句（行为不变）。
    """
    if not text:
        return []
    raw = text.strip()
    if not raw:
        return []

    chunks: List[str] = []
    buf: List[str] = []
    n = len(raw)
    i = 0
    while i < n:
        ch = raw[i]
        buf.append(ch)
        is_end = ch in _SUB_SENT_END or ch == '\n'
        if not is_end and ch == '.':
            nxt = raw[i + 1] if i + 1 < n else ''
            is_end = nxt == '' or nxt.isspace()
        if is_end:
            # 吸收句末标点之后的收尾符号（引号/括号等）
            while i + 1 < n and raw[i + 1] in _SUB_CLOSERS:
                i += 1
                buf.append(raw[i])
            chunks.append(''.join(buf).strip())
            buf = []
        i += 1
    if buf:
        chunks.append(''.join(buf).strip())

    # 合并：累积到 _SUB_MIN_CHARS 才落一条（过短碎片并向后，避免出现
    # 「嗯。」这类残缺字幕行；行尾残余若仍过短则并回前一条）
    merged: List[str] = []
    buf = ''
    for s in (c for c in chunks if c):
        buf += s
        if len(buf) >= _SUB_MIN_CHARS:
            merged.append(buf)
            buf = ''
    if buf:
        if merged:
            merged[-1] += buf
        else:
            merged.append(buf)

    out: List[str] = []
    for s in merged:
        out.extend(_hard_split_long(s) if len(s) > _SUB_MAX_CHARS else [s])
    return out


def distribute_times(start: float, end: float, sentences: List[str]) -> List[Tuple[float, float, str]]:
    """把 [start, end] 按句子字符数比例分配给各句（纯函数，单测覆盖）。

    返回 ``[(seg_start, seg_end, text), ...]``。单句或总字数为 0 时原样返回整段。
    保证首句起点 == start、末句终点 == end、各区间单调不重叠。
    """
    if not sentences:
        return []
    total = sum(len(s) for s in sentences)
    span = max(0.0, end - start)
    if total <= 0 or len(sentences) == 1:
        return [(start, end, sentences[0])]
    out: List[Tuple[float, float, str]] = []
    acc = start
    for k, s in enumerate(sentences):
        # 末句强制对齐 end，避免浮点误差累积导致时间轴漂移
        seg_end = end if k == len(sentences) - 1 else round(acc + span * (len(s) / total), 3)
        if seg_end < acc:  # 兜底：极端比例下不让区间倒退
            seg_end = acc
        out.append((acc, seg_end, s))
        acc = seg_end
    return out


def parse_silences(stderr_text: str, total_duration: Optional[float] = None) -> List[Tuple[float, float]]:
    """解析 ffmpeg silencedetect 的 stderr 输出，返回 [(silence_start, silence_end), ...]。

    末段静音若延伸到文件结束没有 silence_end，用 total_duration 补齐。
    """
    starts = [float(m) for m in _SILENCE_START_RE.findall(stderr_text or '')]
    ends = [float(m) for m in _SILENCE_END_RE.findall(stderr_text or '')]
    silences: List[Tuple[float, float]] = []
    for i, s in enumerate(starts):
        e = ends[i] if i < len(ends) else (total_duration if total_duration else s)
        silences.append((s, e))
    return silences


def plan_cuts(total_duration: float, silence_midpoints: List[float]) -> List[float]:
    """把静音中点加工成实际切点列表（纯函数，单测覆盖）。

    规则：
    1. 相邻切点间距 ≥ _SEG_MIN（过近的静音不切，避免字幕碎片）
    2. 相邻切点间距 > _SEG_MAX 时强制等分（无静音的长语音也能保证分片粒度）
    3. 切点严格落在 (0, total_duration) 内
    返回切点（含 total_duration 收尾），调用方按 [prev, next] 组装分片区间。
    """
    if total_duration <= 0:
        return []
    candidates = sorted({round(t, 3) for t in silence_midpoints if 0 < t < total_duration})

    # 规则 1：过滤过近切点
    kept: List[float] = []
    last = 0.0
    for t in candidates:
        if t - last >= _SEG_MIN:
            kept.append(t)
            last = t

    # 规则 2：长区间强制等分
    cuts: List[float] = []
    last = 0.0
    for t in kept + [total_duration]:
        span = t - last
        if span > _SEG_MAX:
            n = math.ceil(span / _SEG_MAX)
            step = span / n
            for k in range(1, n):
                cuts.append(round(last + k * step, 3))
        cuts.append(round(t, 3))
        last = t
    return cuts


def _ffmpeg_bin() -> str:
    # 自带优先、PATH 兜底：与其他模块一致，避免系统 ffmpeg 被卸载/换版本后行为漂移
    if os.path.exists(_FFMPEG_BIN):
        return _FFMPEG_BIN
    return shutil.which('ffmpeg') or _FFMPEG_BIN


def detect_silences(audio_path: str, total_duration: Optional[float]) -> List[Tuple[float, float]]:
    """跑 ffmpeg silencedetect，返回静音区间列表。失败按无静音处理（切点走强制等分）。

    ★ 2026-10-21 修复（静音探测静默全灭）：`text=True` 在中文 Windows 上按 locale
      （cp936/GBK）解码 ffmpeg 的 **UTF-8** stderr，而 stderr 里带中文文件名/元数据，
      解码在 subprocess 的 reader 线程里抛 UnicodeDecodeError —— 异常既不上抛也不进
      `result.stderr`，拿到空串 → 解析出 0 段静音 → **全程 30s 强制等分硬切**，且无任何
      告警。实测同一 47min 音频：中文名 0 段静音 / 同名 ASCII 副本 169 段。
      修法：显式 `encoding='utf-8'`（ffmpeg 输出恒为 UTF-8）+ `errors='replace'` 兜底。
      同类写法在 local_asr / screenshot / format_converter / asr_admin 一并修正。
    """
    cmd = [
        _ffmpeg_bin(), '-v', 'info', '-nostats',
        '-i', audio_path,
        '-af', f'silencedetect=noise={_SILENCE_NOISE_DB}dB:d={_SILENCE_MIN_D}',
        '-f', 'null', '-',
    ]
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, encoding='utf-8', errors='replace',
            timeout=300,
        )
        silences = parse_silences(result.stderr, total_duration)
        if not silences and (total_duration or 0) > _SILENCE_WARN_MIN_DURATION:
            # 可行动告警：区分「真的全程无静音」与「探测链路坏了」——后者会让切点
            # 100% 落在语音中间（切词），是用户可感知的字幕错字来源。
            logger.warning(
                f'静音探测返回 0 段（音频 {_format_duration(total_duration)}，'
                f'阈值 {_SILENCE_NOISE_DB}dB/{_SILENCE_MIN_D}s）：'
                f'将全程按 {_SEG_MAX:.0f}s 强制等分切分（可能切在词中）——'
                f'如内容正常有声请检查 ffmpeg 是否可用/音轨是否过轻'
            )
        elif silences:
            logger.info(
                f'静音探测完成：{len(silences)} 段静音（阈值 '
                f'{_SILENCE_NOISE_DB}dB/{_SILENCE_MIN_D}s）'
            )
        return silences
    except Exception as e:
        logger.warning(f'静音探测失败（按无静音处理，切点走强制等分）: {e}')
        return []


def _is_chunk_file(name: str, chunk_tag: str) -> bool:
    """是否为该音频的分片文件名：``{chunk_tag}{纯数字}.mp3``。

    逐字面比较，**不经 glob/fnmatch**（媒体名含 ``[ ] * ?`` 时会被当模式串），
    也不只按前缀判定（``{prefix}_cloud_`` 是 ``{prefix}_cloud_notes.mp3`` 的前缀）。
    """
    if not name.startswith(chunk_tag) or not name.endswith('.mp3'):
        return False
    return name[len(chunk_tag):-len('.mp3')].isdigit()


def export_chunks(
    audio_path: str,
    cuts: List[float],
    progress_callback: Optional[Callable] = None,
) -> Tuple[List[str], Optional[List[float]]]:
    """按切点逐片导出 16k 单声道 mp3 分片，返回 (分片路径有序列表, 每片实测时长秒列表)。

    逐片 `-ss` 导出而非 `-f segment` 一次切完：ffmpeg 8.1 的 segment muxer 带
    上百个切点时病态慢（30s 音频要 8~20s，而同参数普通导出 170 倍速），55min
    音频 111 片必撞导出超时（2026-10-05 两个长任务同时超时回退本地实测）；
    逐片路径每片 <1s。cuts 含收尾切点（=计划总时长）；尾片不传 -t，自动延伸
    到实际 EOF（ffprobe 时长与实际音频存在毫秒级偏差）。单片场景（cuts 只有
    收尾切点）整段转码。每片 ≤30s → ≤200KB，远小于 API 单次 ≤50MB 限制。

    每片时长用 ffprobe 实测（mp3 帧对齐使实测略长于计划值），时间轴以实测为准；
    任一片探测失败返回 None，调用方退化为计划切点区间。单片场景直接返回 None
    （单片区间即 [0, 总时长]，无必要探测）。

    progress_callback 沿用调用方的阶段刻度：导出位于 4%（静音探测完成）与
    8%（开始云端转录）之间，按片推进 4→8，消除导出期间的进度盲区。
    """
    src = Path(audio_path)
    out_dir = src.parent
    prefix = src.stem
    # ★ 分片一律按显式路径拼，绝不用 glob 反查文件名（2026-10-17）：
    #   媒体名来自视频标题，标题里的 [ ] 会被 glob/fnmatch 当成字符集。
    #   真机实例「[拉康研讨班3]第一期13-15节：超越心理学」138 片全部导出成功，
    #   却因 `glob(f'{prefix}_cloud_*.mp3')` 命中 0 个 → 判成"分片为空"，
    #   整条云端链路降级本地 FireRed，并且残留分片永远清不掉。
    chunk_tag = f'{prefix}_cloud_'
    # 清残留：同名音频重复转录时，上次残留分片会被混入。
    # 判定走 _is_chunk_name（尾部必须纯数字），不能只 startswith——同目录若有
    # 标题恰为「{prefix}_cloud」的媒体，它的分片名也以上述前缀开头，会被误删。
    for old in out_dir.iterdir():
        if old.is_file() and _is_chunk_file(old.name, chunk_tag):
            old.unlink(missing_ok=True)

    # 第 i 片区间 [starts[i], starts[i+1])；尾片开区间到实际 EOF
    starts = [0.0] + list(cuts)
    total = len(starts) - 1
    export_start = time.time()
    # ★ B4 修复（2026-10-13）：分片路径在导出**之前**就登记，导出循环抛错（含
    #   subprocess.TimeoutExpired / OSError）时立刻清掉已落盘的残片。
    #   此前清理只发生在 transcribe_audio_cloud 的 finally，而 export_chunks 在那之前
    #   调用 → 导出中途失败会把 20MB 左右的 xxx_cloud_NNN.mp3 留在 job_dir（该目录可经
    #   /api/download/file 对外服务）。
    planned_paths = [out_dir / f'{prefix}_cloud_{i:03d}.mp3' for i in range(total)]

    def _export_one(i: int) -> None:
        """导出第 i 片（失败抛 CloudASRUnavailableError，由调用方统一清理）。"""
        out_path = planned_paths[i]
        cmd = [_ffmpeg_bin(), '-y', '-v', 'error', '-ss', f'{starts[i]:.3f}']
        if i < total - 1:
            cmd += ['-t', f'{starts[i + 1] - starts[i]:.3f}']
        cmd += ['-i', audio_path, '-ac', '1', '-ar', '16000',
                '-c:a', 'libmp3lame', '-b:a', '48k', str(out_path)]
        # ffmpeg 输出为 UTF-8；显式编码，否则中文路径下 stderr 解码崩、错误信息全丢
        result = subprocess.run(cmd, capture_output=True, text=True,
                                encoding='utf-8', errors='replace', timeout=300)
        if result.returncode != 0 or not out_path.exists() or out_path.stat().st_size == 0:
            raise CloudASRUnavailableError(
                f'ffmpeg 分片导出失败（第 {i + 1}/{total} 片，音频: {src.name}，'
                f'ffmpeg: {(result.stderr or "").strip()[-200:]}），无法继续云端转录'
            )

    # 逐片串行导出在长音频上是纯固定开销：185 片 × 每片 <1s ≈ 2~3 分钟，全卡在
    # 「导出分片」这一步（2026-11-03）。每片是独立的 16k 单声道 mp3，彼此无依赖，
    # 并发导出即可（默认 4 路，ASR_CHUNK_EXPORT_WORKERS=1 精确回退旧行为）。
    export_workers = max(1, min(_EXPORT_WORKERS, total))
    pool = (ThreadPoolExecutor(max_workers=export_workers, thread_name_prefix='asr-export')
            if export_workers > 1 else None)
    try:
        if pool is None:
            for i in range(total):
                _export_one(i)
                if progress_callback:
                    progress_callback(4 + int((i + 1) / total * 4), f'导出分片 {i + 1}/{total}...')
        else:
            done = 0
            futures = {pool.submit(_export_one, i): i for i in range(total)}
            for future in as_completed(futures):
                future.result()   # 任一片失败立即抛出，交给下面统一清理残片
                done += 1
                if progress_callback:
                    progress_callback(4 + int(done / total * 4), f'导出分片 {done}/{total}...')
    except BaseException:
        # 先撤掉未开始的导出任务再清残片，否则在飞的 ffmpeg 会在清理后继续写文件
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)
        leftover = 0
        for p in planned_paths:
            try:
                if p.exists():
                    p.unlink(missing_ok=True)
                    leftover += 1
            except OSError as e:
                logger.warning(f'清理残留分片失败（{p.name}: {e}），请手动删除')
        if leftover:
            logger.warning(f'分片导出中断，已清理 {leftover} 个残留分片（{prefix}_cloud_*.mp3）')
        raise
    finally:
        if pool is not None:
            pool.shutdown(wait=False)

    # 导出循环已逐片校验过 returncode/存在/非空，这里只按登记路径复核一遍落地情况
    chunks = [p for p in planned_paths if p.exists()]
    if len(chunks) != total:
        raise CloudASRUnavailableError(
            f'ffmpeg 分片导出失败（音频: {src.name}，只落地 {len(chunks)}/{total} 片），'
            f'无法继续云端转录'
        )
    if total == 1:
        return [str(chunks[0])], None
    # 时长探测也逐片串行（每片一次 ffprobe ≈100ms，185 片 ≈18s），一并并发；
    # 语义不变：任一片探测失败 → 整体退化为计划切点区间
    if export_workers > 1:
        with ThreadPoolExecutor(max_workers=export_workers,
                                thread_name_prefix='asr-probe') as probe_pool:
            probed = list(probe_pool.map(
                lambda c: _get_audio_duration_seconds(str(c)), chunks))
    else:
        probed = [_get_audio_duration_seconds(str(c)) for c in chunks]
    durations: List[float] = []
    for c, d in zip(chunks, probed):
        if not d:
            logger.warning(f'分片时长探测失败（{c.name}），按计划切点区间处理')
            durations = []
            break
        durations.append(d)
    logger.info(f'分片导出完成：{len(chunks)} 片，耗时 {time.time() - export_start:.1f}s')
    return [str(c) for c in chunks], (durations or None)


class _StreamResult:
    """把 SSE 流式结果包成 `httpx.Response` 的形状（status_code / text / json()），
    让 transcribe_file 的状态码分支、重试与额度判定完全复用，不必为流式再写一套。"""

    def __init__(self, status_code: int, text: str):
        self.status_code = status_code
        self.text = text

    def json(self) -> dict:
        return {'text': self.text}


def _request_stepfun_sse(cfg: dict, path: str, timeout: float):
    """阶跃星辰 SSE 转写（`POST /v1/audio/asr/sse`，JSON + base64，事件流返回）。

    与 multipart 的三处不同：模型名在 `audio.input.transcription.model`、音频是 base64 JSON、
    结果要从 `transcript.text.done` 事件里取（拿不到时退回拼接 delta 增量）。
    非 200 直接返回原始响应体，交给上层的 401/402/429 分支处理。
    """
    audio_b64 = base64.b64encode(Path(path).read_bytes()).decode()
    fmt = 'mp3' if str(path).lower().endswith('.mp3') else 'wav'
    transcription = {'model': cfg['model'], 'enable_itn': True}
    if cfg.get('language'):
        transcription['language'] = cfg['language']
    body = {'audio': {'data': audio_b64,
                      'input': {'transcription': transcription, 'format': {'type': fmt}}}}

    events = []
    with httpx.Client(timeout=timeout) as client:
        with client.stream(
            'POST', cfg['endpoint'],
            headers={'Authorization': f"Bearer {cfg['api_key']}",
                     'Accept': 'text/event-stream'},
            json=body,
        ) as resp:
            if resp.status_code != 200:
                return _StreamResult(resp.status_code,
                                     resp.read().decode('utf-8', 'replace'))
            for line in resp.iter_lines():
                if not line or not line.startswith('data:'):
                    continue
                raw = line[5:].strip()
                if not raw or raw == '[DONE]':
                    continue
                try:
                    evt = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                events.append(evt)
                if evt.get('type') == 'transcript.text.done':
                    break

    text = ''
    for evt in events:
        if evt.get('type') == 'transcript.text.done':
            text = evt.get('text') or evt.get('transcript') or ''
    if not text:
        text = ''.join(e.get('delta') or '' for e in events
                       if e.get('type') == 'transcript.text.delta')
    return _StreamResult(200, text)


def _request_unisound_async(cfg: dict, path: str, timeout: float) -> httpx.Response:
    """云知声 U2-ASR 异步转写：上传 → 建任务 → 轮询结果。

    官方 `u2-asr` 没有 OpenAI 兼容的 chat/completions 音频入口：模型 ID 对了但请求体
    必须给 file_id 或 file_url（2026-12-04 实测 `100001 exactly one of file_id or
    file_url required`）。这里用官方文档的三步链路：

    1. POST {endpoint}/files/upload，purpose=a2t_async_input → file.file_id
    2. POST {endpoint}/audio/asr/tasks，{file_id, model, format, sample_rate, channel} → task_id
    3. GET {endpoint}/audio/asr/tasks/{task_id} 轮询 Success → results[].text

    最终合成一个形如 `{'text': ...}` 的 200 响应，交给现有重试/空文本判定管线处理；
    中间步骤的非 200 原样回传，401/404/5xx 的错误指引与别的姿势保持一致。
    上传的远端文件不删除（官方有删除接口，但短音频量小；避免多一次写操作）。
    """
    base = (cfg.get('endpoint') or '').rstrip('/')
    headers = {'Authorization': f"Bearer {cfg['api_key']}"}
    url = f'{base}/files/upload'

    # 配置错误必须在任何网络请求之前暴露：非法 JSON 不该先上传音频再失败。
    extra = {}
    raw_extra = (cfg.get('extra_json') or '').strip()
    if raw_extra:
        try:
            parsed_extra = json.loads(raw_extra)
        except json.JSONDecodeError as e:
            raise CloudASRConfigError(
                f'云知声「额外请求体 JSON」不是合法 JSON（第 {e.lineno} 行第 {e.colno} 列）：{e.msg}'
                '——请在「模型管理 → ASR 模型」中修正') from e
        if not isinstance(parsed_extra, dict):
            raise CloudASRConfigError('云知声「额外请求体 JSON」必须是 JSON 对象 {...}')
        extra = parsed_extra

    with httpx.Client(timeout=timeout) as client:
        with open(path, 'rb') as f:
            uploaded = client.post(
                url, headers=headers,
                data={'purpose': 'a2t_async_input'},
                files={'file': (Path(path).name, f, 'audio/mpeg')},
            )
        if uploaded.status_code != 200:
            return uploaded
        try:
            upload_body = uploaded.json() or {}
        except ValueError:
            return httpx.Response(502, text='云知声上传响应非 JSON', request=uploaded.request)
        file_id = (upload_body.get('file') or {}).get('file_id')
        if not file_id:
            return httpx.Response(400, json=upload_body, request=uploaded.request)

        url = f'{base}/audio/asr/tasks'
        # 生成字段放后面覆盖：粘贴示例里的 file_id 不能拿去当本次上传的凭证。
        body = {
            **extra,
            'file_id': file_id,
            'model': cfg.get('model') or 'u2-asr',
            'format': 'mp3',
            'sample_rate': 16000,
            'channel': 1,
        }
        lang_map = {'zh': 'zh-CN', 'en': 'en-US'}
        if cfg.get('language') in lang_map:
            body['language'] = lang_map[cfg['language']]
        created = client.post(url, headers=headers, json=body)
        if created.status_code != 200:
            return created
        try:
            create_body = created.json() or {}
        except ValueError:
            return httpx.Response(502, text='云知声建任务响应非 JSON', request=created.request)
        task_id = create_body.get('task_id')
        if not task_id:
            return httpx.Response(400, json=create_body, request=created.request)

        url = f'{base}/audio/asr/tasks/{task_id}'
        deadline = time.monotonic() + max(timeout, 1.0)
        while True:
            if time.monotonic() >= deadline:
                raise httpx.TimeoutException('云知声异步转写轮询超时', request=httpx.Request('GET', url))
            polled = client.get(url, headers=headers)
            if polled.status_code != 200:
                return polled
            try:
                data = polled.json() or {}
            except ValueError:
                return httpx.Response(502, text='云知声任务查询响应非 JSON', request=polled.request)
            status = data.get('status')
            if status == 'Success':
                text = ''.join((item.get('text') or '') for item in (data.get('results') or []))
                return httpx.Response(200, json={'text': text}, request=polled.request)
            if status == 'Failed':
                return httpx.Response(500, json=data, request=polled.request)
            # Waiting / Processing：1s 间隔，时间预算由调用方的 timeout 控制
            time.sleep(1.0)


def _teleai_code(payload: dict) -> Optional[int]:
    """天翼星辰 code 字段可能是 int（回查 10000）也可能是字符串（提交 "10000"），统一成 int。"""
    raw = (payload or {}).get('code')
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


# 允许从 extra_json 透传到提交请求体的可选字段；生成字段永不在此列（见下）。
_TELEAI_PASSTHROUGH = (
    'enable_punc', 'enable_itn', 'enable_s2t', 'enable_sd', 'enable_text_smooth',
    'hotwords', 'sample_rate', 'num_channels',
)

# 多账号轮询：api_key 可按逗号/分号/换行/空白分隔填多个 key，每个**任务**取一个。
# 并发分片下必须线程安全；计数器进程级单调即可，取模落到当前 key 列表。
_teleai_key_seq = 0
_teleai_key_lock = threading.Lock()


def _teleai_pick_key(cfg: dict) -> str:
    """从 cfg['api_key'] 里按轮询选一个 key（单 key 时行为不变）。

    分隔支持逗号、分号、换行与空白；空片段忽略。空配置返回空串，交给上层
    `transcribe_file` 的「未配置」检查抛可行动错误，不在本函数吞掉。
    """
    keys = [k for k in re.split(r'[,;\s]+', str(cfg.get('api_key') or '')) if k]
    if not keys:
        return ''
    global _teleai_key_seq
    with _teleai_key_lock:
        idx = _teleai_key_seq % len(keys)
        _teleai_key_seq += 1
    return keys[idx]


def _request_teleai_async(cfg: dict, path: str, timeout: float) -> httpx.Response:
    """天翼星辰 MaaS「音频文件转写（2202034）」异步转写：提交 → 拉模式轮询 → 拼句。

    与 unisound_async 同属「合成 200 {'text': ...} 交现有管线」的异步姿势，但有两处**反文档**的
    实测差异（2026-12-13 真实探活），改动前务必知道：

    1. 提交响应**没有** `task_id`，只有 `requestId`（= 传入的 req_id）+ `resultUrl`；
       `resultUrl` 指向另一个域名（`openapi.teleagi.cn`），**必须从响应动态取**，不能硬编码
       文档里的 `/aipaas/lm/v1/asyncResult/query`（那是天翼云旧网关路径）。
    2. 回查**只需 `Authorization: Bearer <key>`**；文档要求 `X-APP-ID` + 签名，实测带上
       `X-APP-ID` 反而 401「appId 与 header appId 不一致」。此处严格只用 Bearer。

    该接口只收公网可下载的文件 URL，没有上传接口。调用方须在 `extra_json` 配好：
    - `file_link_base`：公网可访问基址（cloudflared 隧道 / 对象存储桶域名）；
    - `serve_dir`：本机被该基址托管的目录。
    本函数把分片复制成 `serve_dir/<uuid>.mp3`（避免原始标题外泄），提交其公网 URL，
    轮询结束（含异常）在 finally 删除副本。缺参/非法 JSON 在任何网络请求前抛可行动错误。
    `api_key` 支持多个 key（逗号/分号/换行/空白分隔）：每个任务由 `_teleai_pick_key` 轮询选一个，
    同一任务的提交与回查用同一个 key；QPS 由管理页的 provider 级令牌桶统一控制。
    """
    raw_extra = (cfg.get('extra_json') or '').strip()
    extra = {}
    if raw_extra:
        try:
            parsed = json.loads(raw_extra)
        except json.JSONDecodeError as e:
            raise CloudASRConfigError(
                f'天翼星辰「额外请求体 JSON」不是合法 JSON（第 {e.lineno} 行第 {e.colno} 列）：{e.msg}'
                '——请在「模型管理 → ASR 模型」中修正') from e
        if not isinstance(parsed, dict):
            raise CloudASRConfigError('天翼星辰「额外请求体 JSON」必须是 JSON 对象 {...}')
        extra = parsed

    base = str(extra.get('file_link_base') or '').strip().rstrip('/')
    serve_dir = str(extra.get('serve_dir') or '').strip()
    if not base or not serve_dir:
        raise CloudASRConfigError(
            '天翼星辰 provider 缺少公网托管配置：请在「模型管理 → ASR 模型」的「额外请求体」里填 '
            '{"file_link_base": "https://你的公网基址", "serve_dir": "本机被托管的目录"}'
            '（该接口只收公网 file_link，不提供上传；本机可用 http.server + cloudflared 隧道）')
    if not base.startswith(('http://', 'https://')):
        raise CloudASRConfigError(
            f'天翼星辰 file_link_base 必须是 http:// 或 https:// 开头的公网地址（当前 {base!r}）')

    serve_path = Path(serve_dir)
    try:
        serve_path.mkdir(parents=True, exist_ok=True)
        copy_name = f'{uuid.uuid4().hex}.mp3'
        copy_path = serve_path / copy_name
        shutil.copyfile(path, copy_path)
    except OSError as e:
        raise CloudASRConfigError(
            f'天翼星辰无法把分片复制到托管目录 {serve_dir!r}：{e}') from e

    headers = {'Authorization': f"Bearer {_teleai_pick_key(cfg)}", 'Content-Type': 'application/json'}
    req_id = uuid.uuid4().hex[:32]
    file_link = f'{base}/{copy_name}'
    # 生成字段永远后置覆盖：extra_json 里同名值不许冒充本次 req_id / file_link。
    body = {k: extra[k] for k in _TELEAI_PASSTHROUGH if k in extra}
    body.update({
        'req_id': req_id,
        'file_link': file_link,
        'enable_callback': True,
        'return_mode': 1,
    })

    try:
        with httpx.Client(timeout=timeout) as client:
            submitted = client.post(cfg['endpoint'], headers=headers, json=body)
            if submitted.status_code != 200:
                return submitted
            try:
                submit_body = submitted.json() or {}
            except ValueError:
                return httpx.Response(502, text='天翼星辰提交响应非 JSON',
                                      request=submitted.request)
            if _teleai_code(submit_body) != 10000:
                return httpx.Response(502, json=submit_body, request=submitted.request)

            request_id = submit_body.get('requestId') or req_id
            result_url = (submit_body.get('resultUrl') or '').strip()
            if not result_url:
                return httpx.Response(
                    502,
                    json={'message': '天翼星辰提交响应缺少 resultUrl，无法回查', 'body': submit_body},
                    request=submitted.request,
                )

            deadline = time.monotonic() + max(timeout, 1.0)
            while True:
                polled = client.get(result_url, headers=headers, params={'requestId': request_id})
                if polled.status_code != 200:
                    return polled
                try:
                    data = polled.json() or {}
                except ValueError:
                    return httpx.Response(502, text='天翼星辰回查响应非 JSON',
                                          request=polled.request)
                code = _teleai_code(data)
                if code == 10000 and isinstance(data.get('result'), dict):
                    sentences = data['result'].get('sentences') or []
                    text = ''.join((item.get('texts') or '') for item in sentences
                                   if isinstance(item, dict))
                    return httpx.Response(200, json={'text': text}, request=polled.request)
                # 992008=结果未生成/已过期，10801=任务处理中：都按「未就绪」继续等，直到超时。
                if code in (992008, 10801) or data.get('status') == 10801:
                    if time.monotonic() >= deadline:
                        raise httpx.TimeoutException('天翼星辰异步转写轮询超时',
                                                     request=httpx.Request('GET', result_url))
                    time.sleep(1.0)
                    continue
                return httpx.Response(502, json=data, request=polled.request)
    finally:
        copy_path.unlink(missing_ok=True)


def _do_request(cfg: dict, path: str, timeout: float) -> httpx.Response:
    """单次云端 ASR 调用（独立函数便于测试 monkeypatch），按 provider 分派请求姿势。"""
    api = cfg.get('api')
    if api == 'multipart':
        return _request_multipart(cfg, path, timeout)
    if api == 'cloudflare':
        return _request_cloudflare(cfg, path, timeout)
    if api == 'stepfun_sse':
        return _request_stepfun_sse(cfg, path, timeout)
    if api == 'unisound_async':
        return _request_unisound_async(cfg, path, timeout)
    if api == 'teleai_async':
        return _request_teleai_async(cfg, path, timeout)
    return _request_chat(cfg, path, timeout)


def _request_cloudflare(cfg: dict, path: str, timeout: float) -> httpx.Response:
    """Cloudflare Workers AI：JSON + base64 音频（不是 multipart，也不是 chat 姿势）。

    端点形如
    `https://api.cloudflare.com/client/v4/accounts/<account_id>/ai/run/@cf/openai/whisper-large-v3-turbo`
    音频字段 `audio` 为 base64 字符串；响应 `{"result": {"text": ...}, "success": true}`。
    模型名拼在路径里，所以不存在表单 `model` 字段——这也是它必须单独一种姿势的原因。
    """
    endpoint = cfg['endpoint'] or ''
    if '<account_id>' in endpoint:
        # 拼占位符直接发请求只会得到一个莫名奇妙的 URL 错误，这里给可行动的文案
        raise Exception(
            'Cloudflare ASR 端点里的 <account_id> 还没替换成真实账号 ID——'
            '请在「模型管理 → ASR 模型」编辑该 provider，把 accounts/<account_id> 换成 '
            'https://dash.cloudflare.com 里显示的数字账号 ID'
        )
    audio_b64 = base64.b64encode(Path(path).read_bytes()).decode()
    body = {'audio': audio_b64}
    if cfg.get('language'):
        body['language'] = cfg['language']   # 同 multipart：短分片必须锁语种
    with httpx.Client(timeout=timeout) as client:
        return client.post(
            endpoint,
            headers={'Authorization': f"Bearer {cfg['api_key']}"},
            json=body,
        )


def _request_chat(cfg: dict, path: str, timeout: float) -> httpx.Response:
    """MiMo：chat/completions 音频姿势，messages 只放 input_audio（base64 data URI），
    **禁带 text 部分**——mimo 网关对 ASR 请求注入固定提示词，带文本会 400。"""
    audio_b64 = base64.b64encode(Path(path).read_bytes()).decode()
    with httpx.Client(timeout=timeout) as client:
        return client.post(
            cfg['endpoint'],
            headers={'Authorization': f"Bearer {cfg['api_key']}"},
            json={
                'model': cfg['model'],
                'messages': [{'role': 'user', 'content': [
                    {'type': 'input_audio',
                     'input_audio': {'data': f'data:audio/mpeg;base64,{audio_b64}'}}]},
                ],
            },
        )


def _request_multipart(cfg: dict, path: str, timeout: float) -> httpx.Response:
    """XingChen/SiliconFlow：OpenAI multipart /audio/transcriptions 姿势（旧 SenseVoice 同款）。

    `language`（ISO-639-1，如 zh）由调用方经 cfg 副本传入：**云端分片只有 8~30s**，
    不给语言时 Whisper 系会在短片段上误判语种（中文被听成粤语/日语，或繁简混出）；
    Groq 官方文档也明确「提供语言可提升准确率与延迟」。不传 = 自动检测（保持旧行为）。
    """
    data = {'model': cfg['model']}
    data.update(cfg.get('extra_form') or {})       # 逐 provider 额外必填项（如阶跃 response_format）
    if cfg.get('language') and cfg.get('provider') not in _PROVIDER_NO_LANGUAGE:
        data['language'] = cfg['language']
    with open(path, 'rb') as f:
        with httpx.Client(timeout=timeout) as client:
            return client.post(
                cfg['endpoint'],
                headers={'Authorization': f"Bearer {cfg['api_key']}"},
                files={'file': (Path(path).name, f, 'audio/mpeg')},
                data=data,
            )


def _extract_asr_text(api: str, payload: dict) -> str:
    """按**请求姿势**从响应取转写文本（勿改回按 provider 名分支——自定义 provider 会错分支）。

    multipart（OpenAI /audio/transcriptions）→ ``{'text': ...}``；
    cloudflare（Workers AI）→ ``result.text``（外层还有 success/errors，取内层防越界）；
    chat（chat/completions 音频多模态）→ ``choices[0].message.content``
    （choices 可能为空数组/null，取值必须防越界）。
    """
    if api in ('multipart', 'stepfun_sse'):
        # stepfun_sse 的 _StreamResult.json() 也返回 {'text': ...}，与 multipart 同形
        return (payload or {}).get('text', '') or ''
    if api == 'cloudflare':
        result = (payload or {}).get('result')
        if not isinstance(result, dict):
            return ''
        return result.get('text', '') or ''
    if api in ('unisound_async', 'teleai_async'):
        # 异步链路已在 _request_*_async 里合成 {'text': ...}，这里只取值
        return (payload or {}).get('text', '') or ''
    choices = (payload or {}).get('choices') or []
    if not choices:
        return ''
    msg = choices[0].get('message') or {}
    return msg.get('content') or ''


def extract_sample(audio_path: str, max_seconds: float = 90.0) -> str:
    """提取音频开头片段为 16k 单声道 mp3（B站字幕抽查云端转写用）。

    与本地 Whisper 抽查（transcribe_audio_sample）互为备份：云端先试，
    失败回本地。调用方负责删除返回的临时文件。
    """
    src = Path(audio_path)
    out = src.with_name(f'{src.stem}_sample_cloud.mp3')
    cmd = [
        _ffmpeg_bin(), '-y', '-v', 'error',
        '-i', audio_path,
        '-t', str(max_seconds),
        '-ac', '1', '-ar', '16000',
        '-c:a', 'libmp3lame', '-b:a', '48k',
        str(out),
    ]
    result = subprocess.run(cmd, capture_output=True, check=False, timeout=120)
    if not out.exists() or out.stat().st_size <= 0:
        raise CloudASRUnavailableError(
            f'ffmpeg 抽取音频开头片段失败（{src.name}, returncode={result.returncode}）'
        )
    return str(out)


# 400 一般是「单片内容问题」→ 重试（见下方错误分支），但**额度/计费类 400 重试永远不会成功**：
# 2026-11-15 模力方舟真实返回 `{"error":{"code":"400","message":"无可用代金券，请确认…"}}`，
# 每片白跑 2 轮退避 + 补录才降级。命中关键词就当配置错误立即上抛。
_BILLING_400_HINTS = (
    '代金券', '余额', '欠费', '免费额度', 'quota', 'insufficient',
    'no available coupon', 'billing', 'credit',
)


def _looks_like_billing_error(body: str) -> bool:
    low = (body or '').lower()
    return any(hint in low for hint in _BILLING_400_HINTS)


def transcribe_file(path: str, timeout: Optional[float] = None,
                    max_retries: Optional[int] = None,
                    provider: Optional[str] = None,
                    cancel_event: Optional[threading.Event] = None,
                    abort_event: Optional[threading.Event] = None,
                    language: Optional[str] = None) -> str:
    """单文件一次云端转写，返回清洗后的纯文本。

    provider 省略（None）→ 走 `preferred_provider()`（**只挑免费档**）；免费档不可用则抛
    CloudASRConfigError。**绝不默认付费档**——付费档必须由调用方显式传入
    （用户显式选引擎 `cloud` 的路径），避免"漏传参数 = 悄悄烧钱"。
    401/402/403/404 配置与计费类错误立即抛 CloudASRConfigError（重试无意义）；
    400/429/5xx/网络错误指数退避重试，耗尽抛 CloudASRUnavailableError。
    供完整转录与 B站字幕抽查共用。

    **限流（2026-10-21 起）**：每次请求前从该 provider 的共享令牌桶取许可
    （`rate_limit_qps`，未配置则不限速），429 进入 provider 级全局冷却
    （`cooldown_seconds`）。重试同样要取令牌——这是压住同步重试风暴的关键。
    `max_retries` / `timeout` 省略时取 provider 配置（DB 可管理）→ env → 全局默认。

    cancel_event（B3 修复，2026-10-13）：并发分片任务的**协作式取消**闸门。
    用户取消时调用方置位本事件，各分片在「每次重试前 / 退避 sleep 前后」检查并抛
    TranscriptionCancelledError 上抛。不置位的话，最多 8 个已经在跑的
    `transcribe_file`（180s 超时 × 3 次重试 ≈ 9 分钟）在任务已标 cancelled 后
    仍继续烧**付费**额度，且它们的异常无人接收。

    abort_event（2026-11-03）：段级熔断闸门。与 cancel_event 语义不同——它不是用户取消，
    而是本轮已被判定「provider 暂时不可用」，在飞分片在下一个重试边界收手并抛
    `CloudASRUnavailableError(kind='aborted')`，避免整批分片陪着跑满重试。

    language（2026-11-15）：ISO-639-1 语种提示。云端分片只有 8~30s，不带语言时
    Whisper 系（Groq / Gitee / Cloudflare）容易在短片段上误判语种；传了就写进请求体。
    **只对 multipart / cloudflare 姿势有意义**（chat 姿势的 mimo 网关禁带额外字段）。
    """
    if provider is None:
        provider = preferred_provider(language)
    if not provider:
        raise CloudASRConfigError(
            '未指定云端 ASR provider，且免费档不可用（未配置/已停用）——'
            '请在「模型管理 → ASR 模型 → 云端 ASR」启用免费档，或显式传入 provider'
        )
    cfg = _provider_cfg(provider)
    if not (cfg['enabled'] and bool(cfg['endpoint']) and bool(cfg['api_key'])):
        raise CloudASRConfigError(
            f'云端 ASR「{cfg.get("name", provider)}」未配置（endpoint/api_key 缺失或已停用）'
            f'——请在「模型管理 → ASR 模型 → 云端 ASR」中补全'
        )
    # 请求级参数（language）随 cfg 副本下传，不写回 provider 配置：
    # 这样 _do_request(cfg, path, timeout) 的签名保持三参，既有桩/测试零改动。
    if language:
        cfg = {**cfg, 'language': language}
    if max_retries is None:
        max_retries = _provider_max_retries(provider)
    if timeout is None:
        timeout = _call_timeout(provider)

    throttle = _throttle(provider)
    # max_in_flight 让「两个任务各 4 路」叠打时总在飞仍 ≤ 4（跨任务共享闸门）
    throttle.configure(cfg.get('rate_limit_qps'), cfg.get('cooldown_seconds'),
                       _effective_concurrency(provider))

    label = provider_label(provider)
    last_reason = ''
    last_kind = 'unknown'
    for attempt in range(max_retries):
        if cancel_event is not None and cancel_event.is_set():
            # 取消不回退：直接上抛，由调用方按取消语义收尾（不消耗本次额度）
            raise TranscriptionCancelledError('用户取消，转录中止')
        if abort_event is not None and abort_event.is_set():
            # 本轮已被判定 provider 不可用：别再发新请求，把失败类型如实带回去
            raise CloudASRUnavailableError('本轮已中止（判定 provider 暂时不可用）', kind='aborted')
        # 全局冷却 + 令牌桶：所有分片（含重试）都必须先过这道闸
        throttle.acquire(cancel_event)
        resp = None
        try:
            resp = _do_request(cfg, path, timeout)
        except (httpx.TimeoutException, httpx.TransportError) as e:
            last_reason = f'{type(e).__name__}: {e}'
            last_kind = 'network'
            logger.warning(f'云端 ASR 网络错误（第 {attempt + 1}/{max_retries} 次）: {last_reason}')
        finally:
            throttle.note_result(
                resp.status_code if resp is not None else None,
                _retry_after_seconds(resp) if resp is not None else None,
            )

        if resp is not None:
            if resp.status_code == 200:
                try:
                    text = _extract_asr_text(cfg.get('api', 'chat'), resp.json() or {})
                except ValueError:
                    last_reason = f'响应非 JSON: {resp.text[:200]}'
                    last_kind = 'server'
                    logger.warning(f'云端 ASR 响应异常: {last_reason}')
                else:
                    cleaned = strip_rich_tags(text)
                    if not cleaned.strip():
                        # ★ 200 但零文本也是失败（2026-10-06 排查）：静默返回空串会让
                        #   分片循环按成功计数——该段成为无告警空洞且不触发备用引擎补录
                        #   （与"空总结被当成功落库 completed"同类，见 41ea670a）
                        last_reason = 'HTTP 200 但返回空文本'
                        last_kind = 'empty'
                        logger.warning(f'云端 ASR 空响应（第 {attempt + 1}/{max_retries} 次）: {Path(path).name}')
                    else:
                        return cleaned
            elif resp.status_code == 400 and _looks_like_billing_error(resp.text):
                # 额度/计费类 400：与 402 同性质（重试无意义），但厂商用 400 表达
                raise CloudASRConfigError(
                    f'云端 ASR 400（额度/计费类）: {label} 无可用免费额度或账户余额不足——'
                    f'请到该服务商控制台领取/购买额度，或在「模型管理 → ASR 模型」中停用它'
                    f' | 响应: {resp.text[:200]}'
                )
            elif resp.status_code in (401, 402, 403, 404):
                detail = resp.text[:200]
                if resp.status_code == 401:
                    hint = f'ASR 密钥无效，请在「模型管理 → ASR 模型」中检查 {label} 的 API Key'
                elif resp.status_code == 402:
                    # 计费类错误：重试永远不可能成功（当日实测每任务白等 3 次退避 ≈11s）
                    hint = (f'{label} 账户余额不足/欠费（计费类错误，重试无意义）——'
                            f'请为该 provider 充值，或在「模型管理 → ASR 模型」中停用它')
                elif resp.status_code == 403:
                    hint = 'ASR 密钥无权限（可能未开通服务或余额不足）'
                else:
                    hint = f'ASR 模型不存在（model={cfg["model"]}），请检查该 provider 的模型名'
                raise CloudASRConfigError(f'云端 ASR {resp.status_code}: {hint} | 响应: {detail}')
            else:
                last_reason = f'HTTP {resp.status_code}: {resp.text[:200]}'
                if resp.status_code == 429:
                    last_kind = 'rate_limit'
                elif resp.status_code >= 500:
                    last_kind = 'server'
                elif resp.status_code == 400:
                    last_kind = 'bad_audio'
                else:
                    last_kind = 'unknown'
                logger.warning(f'云端 ASR 服务错误（第 {attempt + 1}/{max_retries} 次）: {last_reason}')

        if attempt < max_retries - 1:
            delay = _backoff_delay(
                attempt, _retry_after_seconds(resp) if resp is not None else None)
            logger.info(
                f'云端 ASR 第 {attempt + 1}/{max_retries} 次失败（{label}），'
                f'{delay:.1f}s 后重试: {last_reason[:80]}'
            )
            if cancel_event is not None:
                if cancel_event.wait(delay):
                    raise TranscriptionCancelledError('用户取消，转录中止')
            else:
                time.sleep(delay)
    raise CloudASRUnavailableError(
        f'云端 ASR 重试 {max_retries} 次后仍失败: {last_reason}', kind=last_kind)


def _drain_futures(futures, timeout: float = _INFLIGHT_DRAIN_TIMEOUT) -> int:
    """等待在飞分片线程收尾并**消费掉每个 future 的异常**，返回超时后仍在跑的线程数。

    ★ B3 修复（2026-10-13）。两个后果都要消掉：
    1. 异常无人 `result()` → 回收时线程库打 "Future exception was never retrieved"，
       日志被噪声淹没，真正的失败原因反而看不见；
    2. 不等就删分片 → 仍在读文件的线程在 Windows 上撞删除（OSError 被吞）或读到
       不存在的分片，云端片段白付费。

    等待有上限：一次在飞的 httpx 请求最长 180s，不能为了收尾把取消卡成更长的等待。
    超限只记日志（可见可行动），随后照常删分片——线程是 daemon，池随进程退出。
    """
    end = time.time() + max(timeout, 0.0)
    still_running = 0
    for future in list(futures):
        remaining = max(end - time.time(), 0.0)
        try:
            future.exception(timeout=remaining)  # 只取值不抛出：异常在主循环已处理过
        except _FutTimeoutError:
            future.cancel()  # 仅对未开始的 future 生效；已在跑的置位 cancel_event 收敛
            still_running += 1
        except CancelledError:
            continue
        except Exception as e:  # 理论上不会：exception() 不重抛被存的异常
            logger.warning(f'分片线程收尾时读取异常失败: {type(e).__name__}: {e}')
    return still_running


def _kind_summary(kinds: List[str]) -> str:
    """失败类型聚合文案（日志/进度用）：network×3、server×1。"""
    if not kinds:
        return '无失败'
    counts: dict = {}
    for kind in kinds:
        counts[kind] = counts.get(kind, 0) + 1
    return '、'.join(
        f'{kind}×{n}' for kind, n in sorted(counts.items(), key=lambda kv: -kv[1]))


def _should_retry_round(failed_count: int, total: int, kinds: List[str],
                        round_no: int, max_rounds: int) -> bool:
    """是否值得在同一 provider 上整段再来一轮（纯函数，便于回归）。

    三个条件全满足才重试——重试是为了扛「provider 级瞬时故障」，不是给内容问题续命：
    1. 还有重试额度；
    2. 失败面够大（≥ 总片数 × 阈值）：零星片失败交给补录更快（补录换引擎，成功率更高）；
    3. 失败原因**全部**是 provider 级瞬时故障；只要混进一片 bad_audio/empty，
       说明重跑大概率还是同样结果，不如直接补录。
    """
    if failed_count <= 0 or round_no >= max_rounds:
        return False
    threshold = max(1, math.ceil(total * _ASR_ROUND_MIN_FAIL_RATIO))
    if failed_count < threshold:
        return False
    return all(kind in _ROUND_RETRY_KINDS for kind in kinds)


def _rescue_failed_chunks(
    failed_chunks: List[Tuple[str, float, float]],
    language: Optional[str],
    progress_callback: Optional[Callable] = None,
    cancel_check: Optional[Callable] = None,
    primary_provider: str = 'mimo',
) -> Tuple[str, List[Tuple[float, float, str]]]:
    """递归路由的分片级应用：云端失败的单片当场换备用引擎补录，不留空洞。

    备用链：XingChen（免费云端，换一家避开主 provider 限流；主 provider 就是
    xingchen 时跳过，不拿同一家限流的接口重试）→ firered（模型就绪时，快且准，
    不触发下载）→ Whisper base（固定 CPU，与字幕抽查同路径，中文带简体提示词
    防幻觉英文）。单片补录失败不拖垮整体（该段留空 + 日志可见）。
    返回 (实际用到的引擎标签, [(seg_start, seg_end, text)])。
    """
    from services import local_asr
    from services.transcriber import transcribe_audio_sample

    # 免费档 provider 由 cloud_free 槽位解析（勿硬编码 provider 名）：
    # 与主 provider 同一家时跳过这一级——不拿同一家被限流的接口重试
    free_provider = provider_for_engine('cloud_free')
    free_ok = bool(free_provider) and free_provider != primary_provider \
        and cloud_asr_configured(free_provider)
    free_label = f'免费档({provider_label(free_provider)})' if free_provider else '免费档'
    use_firered = local_asr.firered_model_ready()
    chain_label = '、'.join(label for label, ok in (
        (free_label, free_ok), ('FireRedASR', use_firered), ('Whisper(base)', True)) if ok)
    if progress_callback:
        progress_callback(
            90, f'{len(failed_chunks)} 片云端失败，改用备用引擎（{chain_label}）补录...')

    lang = language or 'zh'
    zh_prompt = _ZH_RESCUE_PROMPT if lang == 'zh' else None

    def _rescue_one(cp: str) -> Tuple[str, str]:
        """单片补录：返回 (文本, 实际引擎标签)；全失败返回 ('', '')。"""
        if cancel_check and cancel_check():
            raise TranscriptionCancelledError('用户取消，转录中止')
        if free_ok:
            try:
                text = transcribe_file(cp, provider=free_provider, language=language)
                if text:
                    return text, free_label
            except TranscriptionCancelledError:
                raise
            except Exception as e:
                logger.warning(
                    f'{free_label}补录失败（{Path(cp).name}: {type(e).__name__}: {e}），改用本地引擎')
        if use_firered:
            try:
                text = local_asr.transcribe_chunk_text(
                    cp, language=lang if lang in ('zh', 'en') else None)
                if text:
                    return text, 'FireRedASR'
            except TranscriptionCancelledError:
                raise
            except Exception as e:
                logger.warning(
                    f'本地 FireRedASR 补录失败（{Path(cp).name}: {type(e).__name__}: {e}），改用 Whisper base')
        try:
            text = transcribe_audio_sample(
                cp, max_seconds=90.0, language=lang, initial_prompt=zh_prompt)
            if text:
                return text, 'Whisper(base)'
        except TranscriptionCancelledError:
            raise
        except Exception as e:
            logger.error(
                f'本地 Whisper 补录失败（{Path(cp).name}: {type(e).__name__}: {e}），该段留空')
        return '', ''

    # ★ 并发补录（2026-10-21）：原来是串行 for 循环——实测 100 片补录要 3~5 分钟，
    #   而免费档本身就是 8 路并发的服务。并发上限 4：XingChen 侧稳定，
    #   FireRed/Whisper 有各自引擎锁/CPU 争用，再多只会互相排队。
    used: List[str] = []
    out_by_idx: dict = {}
    if failed_chunks:
        workers = max(1, min(4, len(failed_chunks)))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix='asr-rescue') as pool:
            future_idx = {pool.submit(_rescue_one, cp): idx
                          for idx, (cp, _s, _e) in enumerate(failed_chunks)}
            for future in as_completed(future_idx):
                idx = future_idx[future]
                try:
                    text, engine = future.result()
                except TranscriptionCancelledError:
                    raise
                except Exception as e:
                    logger.error(
                        f'补录线程异常（{Path(failed_chunks[idx][0]).name}: '
                        f'{type(e).__name__}: {e}），该段留空')
                    continue
                if text:
                    out_by_idx[idx] = text.strip()
                    if engine and engine not in used:
                        used.append(engine)

    # 按原始分片顺序（音频时间序）输出，补录并发完成顺序不影响 SRT 顺序
    out: List[Tuple[float, float, str]] = []
    for idx, (_cp, seg_start, seg_end) in enumerate(failed_chunks):
        text = out_by_idx.get(idx)
        if text:
            out.append((seg_start, seg_end, text))
    return ('、'.join(used) if used else 'Whisper(base)'), out


def transcribe_audio_cloud(
    audio_path: str,
    progress_callback: Optional[Callable] = None,
    cancel_check: Optional[Callable] = None,
    language: Optional[str] = None,
    speaker_diarization: bool = False,
    provider: Optional[str] = None,
) -> Tuple[str, str, int]:
    """云端完整转录：静音切分 → 分片上传（指定 provider）→ 句级时间戳 SRT/TXT。

    与本地 Whisper 引擎同契约，返回 (srt_path, txt_path, seg_count)。
    provider: None → `preferred_provider()`（只挑免费档，不可用则抛 ConfigError）；
    调用方（transcriber 引擎路由）总是显式传槽位 provider——付费档只在用户显式选 `cloud` 时进入。
    两者均按音频内容直接转写（language 参数仅记录）；不支持说话人分离。
    """
    if provider is None:
        provider = preferred_provider(language)
    if not provider:
        raise CloudASRConfigError(
            '未指定云端 ASR provider，且免费档不可用（未配置/已停用）——'
            '请在「模型管理 → ASR 模型 → 云端 ASR」启用免费档，或显式传入 provider'
        )
    if language:
        logger.info(f'云端引擎按音频内容转写（忽略指定语言 {language}）')
    if speaker_diarization:
        logger.warning('云端引擎暂不支持说话人分离，已忽略该选项')

    src = Path(audio_path)
    duration = _get_audio_duration_seconds(audio_path) or 0.0
    if progress_callback:
        progress_callback(2, f'云端转录（{provider_label(provider)}）| 时长 {_format_duration(duration)} | 静音探测中...')

    silences = detect_silences(audio_path, duration)
    midpoints = [(s + e) / 2 for s, e in silences]
    cuts = plan_cuts(duration, midpoints)
    if not cuts:
        raise CloudASRUnavailableError(f'无法确定音频时长（{src.name}），云端转录中止')

    if progress_callback:
        seg_count_est = len(cuts)
        progress_callback(4, f'静音探测完成：{len(silences)} 处静音 → {seg_count_est} 个分片，导出中...')

    chunk_paths, chunk_durations = export_chunks(audio_path, cuts, progress_callback)
    if chunk_durations:
        # 时间轴以 ffmpeg 实测分片时长为准（帧对齐真实时长，分片数==分段数恒成立）
        segments: List[Tuple[float, float]] = []
        acc = 0.0
        for d in chunk_durations:
            segments.append((round(acc, 3), round(acc + d, 3)))
            acc += d
    else:
        # 单片（无内部切点）或列表解析失败：退回计划切点区间
        # 分片区间：[0, c1), [c1, c2), ..., [cN-1, total]（切点数 = 分片数）
        boundaries = [0.0] + cuts
        segments = list(zip(boundaries[:-1], boundaries[1:]))
        if len(chunk_paths) != len(segments):
            planned = len(segments)
            if len(chunk_paths) > planned:
                # 实际分片多于计划（探测时长偏差导致尾部多切）：前段区间保持，
                # 从计划的最后一段起点起全部并入尾段直到总时长
                head = segments[:len(chunk_paths) - 1]
                last_start = head[-1][1] if head else 0.0
                segments = head + [(last_start, duration)]
                logger.warning(f'分片数多于计划（{len(chunk_paths)} vs {planned}），多余分片已并入尾段')
            else:
                # 分片少于计划（探测时长高估，末尾内部切点越过 EOF）：退化为等分
                logger.warning(
                    f'分片数少于计划（{len(chunk_paths)} vs {len(segments)}），按等分时长处理'
                )
                step = duration / len(chunk_paths) if len(chunk_paths) else 0.0
                segments = [(i * step, (i + 1) * step) for i in range(len(chunk_paths))]

    # 并发按 provider 配置取（DB → env → 槽位默认）：付费档与免费档的限流窗口不同，
    # 不能再用一个全局值（2026-10-21 实测：16 路叠打 MiMo 直接 100% 429）。
    concurrency = _effective_concurrency(provider)
    if progress_callback:
        progress_callback(
            8, f'开始云端转录：{len(chunk_paths)} 个分片，{concurrency} 路并发上传识别...')

    results: List[Tuple[float, float, str]] = []
    transcribe_start = time.time()
    total = len(chunk_paths)
    completed = 0            # 当前轮已完成分片数（进度用）
    succeeded = 0            # 成功分片数（跨轮累计，每片最多一次）
    failures = 0             # 当前轮失败分片数
    completed_audio = 0.0    # 当前轮已完成覆盖的音频秒数（进度/速度用）
    chunk_latencies: List[float] = []  # 每片墙钟耗时（含重试），用于延迟画像
    submit_epoch = transcribe_start

    # ★ B3：全部分片共享一个协作式取消闸门。取消/失败时置位，在飞的 transcribe_file
    #   在下一个重试边界退出，不再在任务已结束后继续烧付费额度。
    cancel_event = threading.Event()

    def _report() -> None:
        elapsed = time.time() - transcribe_start
        ratio = (completed_audio / duration) if duration > 0 else completed / max(total, 1)
        # 上限 88：余量留给「整段重试 / 补录」阶段，避免进度条先在 99% 干等
        pct = int(10 + min(ratio, 1.0) * 78)
        speed_x = (completed_audio / elapsed) if elapsed > 0.5 and completed_audio > 0 else 0.0
        msg = f'云端转录 {pct}% | 分片 {completed}/{total} 完成'
        if failures:
            msg += f' | {failures} 片失败'
        msg += f' | 已用 {_format_duration(elapsed)}'
        if speed_x > 0:
            msg += f' | 速度 {speed_x:.1f}x'
        if progress_callback:
            progress_callback(pct, msg)

    def _run_round(items: List[Tuple[int, str, float, float]]):
        """跑一轮并发分片转录。

        返回 (ok, failed, kinds, aborted)：
        - ok：[(seg_start, seg_end, text)] 本轮成功片
        - failed：[(idx, cp, seg_start, seg_end)] 待重试/补录的片
        - kinds：与 failed 一一对应的失败分类
        - aborted：本轮因连续失败熔断（剩余排队片被撤下）
        """
        nonlocal completed, succeeded, failures, completed_audio
        ok: List[Tuple[float, float, str]] = []
        failed: List[Tuple[int, str, float, float]] = []
        kinds: List[str] = []
        aborted = False
        round_success = 0
        streak = 0
        round_executor = ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix='cloud-asr')
        abort_event = threading.Event()
        round_futures: dict = {}
        try:
            round_futures = {
                round_executor.submit(
                    transcribe_file, cp, provider=provider,
                    cancel_event=cancel_event, abort_event=abort_event,
                    language=language,
                ): (idx, cp, seg_start, seg_end)
                for idx, cp, seg_start, seg_end in items
            }
            for future in as_completed(round_futures):
                if cancel_check and cancel_check():
                    raise TranscriptionCancelledError('用户取消，转录中止')
                idx, cp, seg_start, seg_end = round_futures[future]
                chunk_latencies.append(time.time() - submit_epoch)
                try:
                    text = future.result()
                except TranscriptionCancelledError:
                    raise
                except CloudASRConfigError:
                    raise  # 401/402/403/404：配置必错，立即整体回退并展示修复指引
                except CancelledError:
                    # 熔断/取消撤下、从未发出的片：不算失败，留给下一轮或补录
                    failed.append((idx, cp, seg_start, seg_end))
                    kinds.append('aborted')
                    continue
                except Exception as e:
                    # 单片 Unavailable（429/5xx/网络重试耗尽）：记录待重试/补录，其余分片照常
                    # 转录——长视频几百片里单片抖动不应把整条转录拖回本地 Whisper
                    kind = getattr(e, 'kind', 'unknown')
                    failures += 1
                    streak += 1
                    completed += 1
                    completed_audio += seg_end - seg_start
                    failed.append((idx, cp, seg_start, seg_end))
                    kinds.append(kind)
                    logger.error(
                        f'云端分片转录失败已跳过（{Path(cp).name}: {type(e).__name__}: {e}）'
                    )
                    if (not aborted and round_success == 0 and streak >= break_streak
                            and len(round_futures) > len(ok) + len(failed)):
                        # ★ 熔断（2026-11-03）：连续 N 片失败且一片未成功 → provider 级故障。
                        #   继续让剩下的片排队跑满重试只是陪跑（超时场景：185 片 × 3 次 × 180s
                        #   能白等几小时），先把闸门置位——排队片被 worker 取出后会在
                        #   transcribe_file 入口立即以 kind='aborted' 退出，不发任何网络请求。
                        #   ★ 这里**不能**调 executor.shutdown(cancel_futures=True)：在
                        #   as_completed 迭代中取消队列里的 future 会让主线程永远等下去
                        #   （2026-11-03 实测挂死），置位闸门是零等待的等价手段。
                        aborted = True
                        abort_event.set()
                        warn = (f'⚠ 云端连续 {streak} 片失败（{_kind_summary(kinds)}），'
                                f'判定 {provider_label(provider)} 暂时不可用，跳过剩余排队分片')
                        logger.warning(warn)
                        if progress_callback:
                            progress_callback(86, warn)
                    _report()
                    continue
                completed += 1
                completed_audio += seg_end - seg_start
                streak = 0
                if not (text or '').strip():
                    # ★ 双保险（2026-10-06）：transcribe_file 已把空文本按失败抛出，
                    #   这里兜住未来"成功却返回空白"的回归——绝不把空片段当成功计数
                    failures += 1
                    failed.append((idx, cp, seg_start, seg_end))
                    kinds.append('empty')
                    logger.error(f'云端分片返回空文本，按失败待补录（{Path(cp).name}）')
                else:
                    succeeded += 1
                    round_success += 1
                    ok.append((seg_start, seg_end, text))
                _report()
        except BaseException:
            # 取消/配置错误等提前退出：先置位闸门，让在飞分片在重试边界收手，
            # 否则它们各自跑满重试（付费档就是白烧额度）
            cancel_event.set()
            raise
        finally:
            round_executor.shutdown(wait=False, cancel_futures=True)
            still_running = _drain_futures(round_futures) if round_futures else 0
            if still_running:
                logger.warning(
                    f'{still_running} 个云端分片请求在 {_INFLIGHT_DRAIN_TIMEOUT:.0f}s 内仍未结束'
                    f'（单次请求最长 {_call_timeout():.0f}s），继续后续流程'
                )
        return ok, failed, kinds, aborted

    def _sleep_with_cancel(seconds: float) -> None:
        """可被用户取消打断的等待。"""
        end = time.monotonic() + max(0.0, seconds)
        while True:
            if cancel_check and cancel_check():
                raise TranscriptionCancelledError('用户取消，转录中止')
            left = end - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(0.2, left))

    def _probe_one(items: List[Tuple[int, str, float, float]]):
        """整段重试前的探活：用最短的一片试一次（不重试）。

        成功 → 收下这片并从待重试里剔除；失败 → 放弃后续轮次直接交补录。
        目的是 provider 真挂时不要赔上「整轮重跑再全灭」的等待（长音频差几分钟）。
        """
        probe = min(items, key=lambda it: it[3] - it[2])
        idx, cp, seg_start, seg_end = probe
        try:
            text = transcribe_file(cp, provider=provider, max_retries=1,
                                   cancel_event=cancel_event, language=language)
        except TranscriptionCancelledError:
            raise
        except Exception as e:
            logger.warning(
                f'云端整段重试前探活失败（{Path(cp).name}: {type(e).__name__}: {e}），不再重试')
            return None, items
        if not (text or '').strip():
            logger.warning('云端整段重试前探活返回空文本，不再重试')
            return None, items
        return (seg_start, seg_end, text), [it for it in items if it[0] != idx]

    pending: List[Tuple[int, str, float, float]] = [
        (i, cp, seg_start, seg_end)
        for i, (cp, (seg_start, seg_end)) in enumerate(zip(chunk_paths, segments))
    ]
    total_chunks = len(pending)
    max_rounds = 1 + _chunk_retry_rounds()
    round_no = 0
    break_streak = max(_ASR_BREAK_STREAK_MIN, concurrency)
    all_kinds: List[str] = []

    try:
        while pending:
            round_ok, round_failed, round_kinds, _aborted = _run_round(pending)
            results.extend(round_ok)
            all_kinds.extend(round_kinds)
            pending = round_failed
            if not pending:
                break
            round_no += 1
            if not _should_retry_round(len(round_failed), total_chunks, round_kinds,
                                       round_no, max_rounds):
                break
            # 整段重试：先冷却（等瞬时故障窗口过去），再用最短的一片探活，通过才铺开重跑
            cooldown = _chunk_round_cooldown()
            msg = (f'云端 {len(round_failed)}/{total_chunks} 片失败'
                   f'（{_kind_summary(round_kinds)}），{cooldown:.0f}s 后整段重试第 {round_no} 轮')
            logger.warning(msg)
            if progress_callback:
                progress_callback(86, f'⚠ {msg}')
            _sleep_with_cancel(cooldown)
            probe, rest = _probe_one(pending)
            if probe is None:
                logger.warning('云端整段重试未启动：探活未通过，交备用引擎补录')
                break
            results.append(probe)
            pending = rest
            # 失败片要重跑：进度基准回退到「已成功片」量，避免百分比虚高
            completed = succeeded
            completed_audio = sum(e - s for s, e, _t in results)
            if progress_callback:
                progress_callback(87, f'云端整段重试第 {round_no} 轮：{len(pending)} 片')

        # ── 分片级递归补救：云端重试用尽仍失败的片换备用引擎补录（必须发生在
        # finally 清理分片文件之前），失败的片不再是空洞 ──
        failed_chunks: List[Tuple[str, float, float]] = [
            (cp, seg_start, seg_end) for _idx, cp, seg_start, seg_end in pending
        ]
        failed_ranges: List[str] = [
            f'{_format_mmss(seg_start)}-{_format_mmss(seg_end)}'
            for _idx, _cp, seg_start, seg_end in pending
        ]
        rescued = 0
        rescue_engine = ''
        if failed_chunks:
            rescue_engine, rescued_texts = _rescue_failed_chunks(
                failed_chunks, language, progress_callback, cancel_check, primary_provider=provider)
            results.extend(rescued_texts)
            rescued = len(rescued_texts)
    finally:
        # 每轮的 executor 已在 _run_round 内 shutdown + drain（含撤下排队片与在飞片收尾），
        # 这里只做最后一道闸门与分片清理，不留垃圾占下载目录。
        cancel_event.set()
        for cp in chunk_paths:
            try:
                Path(cp).unlink(missing_ok=True)
            except OSError as e:
                # Windows 上仍被在飞线程占用时会撞删除：记日志便于用户手动清理
                logger.warning(f'清理云端分片失败（{Path(cp).name}: {e}），请稍后手动删除')

    # 延迟画像：单片延迟波动大（旧 SenseVoice 实测 6s~300s+，mimo ~1-10s），
    # 中位/p90 直接决定整条转录快慢；日志留档便于诊断"云端突然变慢"
    if chunk_latencies:
        lat_sorted = sorted(chunk_latencies)
        n = len(lat_sorted)
        logger.info(
            f'[{provider_label(provider)}] 云端分片延迟画像: n={n} '
            f'min={lat_sorted[0]:.1f}s 中位={lat_sorted[n // 2]:.1f}s '
            f'p90={lat_sorted[min(int(n * 0.9), n - 1)]:.1f}s max={lat_sorted[-1]:.1f}s '
            f'（并发 {concurrency}，总耗时 {time.time() - transcribe_start:.1f}s）'
        )

    # 全部成功但文本全空（纯音乐/静音）时 seg_count=0 但不算失败；
    # 只有「所有轮次都失败且补录也无收获」才整体回退本地（succeeded 统计成功分片）。
    if succeeded == 0 and rescued == 0:
        raise CloudASRUnavailableError(
            f'云端转录全部分片失败（{_kind_summary(all_kinds)}，'
            f'已做 {round_no + 1} 轮整段尝试），回退本地 Whisper')
    if failed_chunks:
        still_failed = len(failed_chunks) - rescued
        # 只列真正没补回来的段——failed_ranges 是全部失败段（含已补录的），照抄会误导
        rescued_starts = {r[0] for r in rescued_texts}
        still_ranges = [rng for rng, (_cp, s, _e) in zip(failed_ranges, failed_chunks)
                        if s not in rescued_starts]
        if still_failed > 0:
            shown = '、'.join(still_ranges[:10])
            more = f'…共 {len(still_ranges)} 段' if len(still_ranges) > 10 else ''
            logger.error(
                f'云端转录完成但 {still_failed}/{total} 分片失败且补录未恢复（区间: {shown}{more}），'
                f'输出为部分结果'
            )
        else:
            logger.info(
                f'云端 {len(failed_chunks)}/{total} 分片失败，已全部由备用引擎（{rescue_engine}）补录')

    srt_path = str(src.with_suffix('.srt'))
    txt_path = str(src.with_suffix('.txt'))
    # 并发完成顺序不定，写盘前按音频时间重排（SRT 序号/时间轴必须单调）
    results.sort(key=lambda r: r[0])
    # 句级化：把每个分片的整坨文本拆成句，并按字数比例分配该分片时长。
    # 纯本地后处理，不增加 API 调用；无标点文本退化为原「一片一条」。
    segments_out: List[Tuple[float, float, str]] = []
    for seg_start, seg_end, text in results:
        segments_out.extend(distribute_times(seg_start, seg_end, split_sentences(text)))
    with open(srt_path, 'w', encoding='utf-8') as f_srt, \
         open(txt_path, 'w', encoding='utf-8') as f_txt:
        for idx, (seg_start, seg_end, text) in enumerate(segments_out):
            f_srt.write(f"{idx + 1}\n{_format_srt_time(seg_start)} --> {_format_srt_time(seg_end)}\n{text}\n\n")
            f_txt.write(f"[{_format_mmss(seg_start)} - {_format_mmss(seg_end)}] {text}\n")

    elapsed = time.time() - transcribe_start
    speed_x = (duration / elapsed) if elapsed > 0 and duration > 0 else 0.0
    logger.info(f'云端转录完成: {len(segments_out)} 段（{total} 分片，其中 {rescued} 片本地补录）, '
                f'耗时 {_format_duration(elapsed)}')
    if progress_callback:
        done_msg = (
            f'云端转录完成，共 {len(segments_out)} 段 | 音频 {_format_duration(duration)} | '
            f'耗时 {_format_duration(elapsed)}'
        )
        if rescued:
            # 补录引擎可能是免费云端（XingChen）也可能本地，文案不再写死"本地"
            done_msg += f' | {rescued} 片由备用引擎（{rescue_engine}）补录'
        still_failed = len(failed_chunks) - rescued
        if still_failed:
            done_msg += f' | {still_failed} 段失败未恢复'
        if speed_x > 0:
            done_msg += f' | 均速 {speed_x:.1f}x'
        progress_callback(99, done_msg)
        progress_callback(100, '转录完成！')
    return srt_path, txt_path, len(segments_out)
