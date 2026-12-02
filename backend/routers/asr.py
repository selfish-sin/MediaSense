"""
YouTube Tool V2 - ASR（转录）状态路由（只读）

只读端点：工作台据此决定引擎可用性与默认值；「模型管理 → ASR 模型」页据此渲染总览。
写操作在 `routers/asr_admin.py`（同挂 /api/asr 前缀），两文件共享本模块的
`mask_provider` / `recommended_engine` / `_settings`（单一事实源，勿各写一份）。

不回原始密钥（只回脱敏串与"是否已配置"）。
"""
import asyncio
import logging
from urllib.parse import urlparse

from fastapi import APIRouter

from db import asr_repo
from services.cloud_asr import (
    _asr_cfg, _provider_cfg, cloud_asr_configured, provider_for_engine,
    resolve_provider_override,
)

logger = logging.getLogger(__name__)
router = APIRouter()


def mask_provider(row: dict) -> dict:
    """provider 脱敏 + 派生状态（前端只消费这些字段，不再自行判断可用性）。

    - api_key：前 4 + **** + 后 4（长度 ≤8 全遮蔽）
    - key_broken：库里存的就是脱敏串（历史污染，需重新粘贴真密钥）
    - configured：启用 + 端点 + 密钥齐全（即能否真正发起调用）
    - runtime：该 provider 是否为所在槽位当前实际使用者
      （槽位内 enabled 且 sort_order 最小者，见 asr_repo.get_provider_for_engine）
    """
    out = dict(row)
    raw = out.get('api_key') or ''
    out['has_key'] = bool(raw)
    out['key_broken'] = '****' in raw
    if len(raw) > 8:
        out['api_key'] = raw[:4] + '****' + raw[-4:]
    elif raw:
        out['api_key'] = '****'
    out['enabled'] = bool(out.get('enabled'))
    out['is_builtin'] = bool(out.get('is_builtin'))
    out['configured'] = out['enabled'] and bool(out.get('endpoint')) and bool(raw)
    out['runtime'] = provider_for_engine(out.get('engine', '')) == out.get('key')
    # 收费标识单点在这里给出（前端只显示不推断）：cloud=收费 / cloud_free=免费
    out['fee'] = '免费' if out.get('engine') == 'cloud_free' else '收费'

    # ★ 限流/重试的**实际生效值**（NULL 时回落到槽位/全局默认）+ 运行时画像
    #   （2026-10-21）：管理页据此显示"实际并发 4 / 冷却中 8s"，不再让用户猜
    #   DB 里的 NULL 到底代表什么。运行画像来自 provider 级共享限流器。
    key = out.get('key') or ''
    try:
        from services.cloud_asr import _call_timeout, _effective_concurrency, \
            _provider_max_retries, throttle_snapshot
        out['effective'] = {
            'concurrency': _effective_concurrency(key),
            'timeout': int(_call_timeout(key)),
            'max_retries': _provider_max_retries(key),
            'rate_limit_qps': float(out.get('rate_limit_qps') or 0),
            'cooldown_seconds': float(
                out.get('cooldown_seconds')
                if out.get('cooldown_seconds') is not None else 20),
        }
        out['throttle'] = throttle_snapshot(key)
    except Exception as e:  # 画像失败不能拖垮管理页
        logger.warning(f'读取 provider 限流画像失败（{key}）: {type(e).__name__}: {e}')
        out['effective'] = {}
        out['throttle'] = {}
    return out


def recommended_engine() -> str:
    """默认转录引擎推荐（前端默认值单点；**不改变**运行时回退链 _FALLBACK_CHAINS）。

    优先级：
    ① 用户在管理页显式设置的 `asr_default_engine`——可为 `engine::provider`（指定某家服务商），
       但可用性约束下**只降不升**（指定服务商失效/设了付费档而不可用 → 免费档 → local；
       设了免费档而不可用 → local，绝不自动转付费或换成同槽位另一家）
    ② 未设置 → 免费档已配置走 `cloud_free`（"免费使用"是默认路径）
    ③ 否则走 `local`（Whisper 保底；`firered` 不参与**自动**推荐，避免默认触发 1.1GB 下载）

    ★ 不变量：付费档只能由用户**显式设为默认**（`asr_default_engine == 'cloud'`）。
      未设置偏好时即使付费档已配置也不推荐它——否则免费 Key 一失效就静默扣费
      （2026-09-15 付费污染事故的整改口径，见 docs/context-changelog.md）。
    """
    cloud_key = provider_for_engine('cloud')
    free_key = provider_for_engine('cloud_free')
    cloud_ok = bool(cloud_key) and cloud_asr_configured(cloud_key)
    free_ok = bool(free_key) and cloud_asr_configured(free_key)

    user_default = asr_repo.get_default_engine()
    engine, provider = asr_repo.split_default_engine(user_default)
    if provider:
        # 具体服务商设为默认：仍可用就用复合值；失效则只往便宜方向降级，
        # 绝不静默换成同槽位的另一家（用户选的是那一家，不是那个价位）
        if resolve_provider_override(engine, provider):
            return f'{engine}{asr_repo.DEFAULT_ENGINE_SEP}{provider}'
        if engine == 'cloud':
            return 'cloud_free' if free_ok else 'local'
        return 'local'
    if user_default in ('firered', 'local'):
        return user_default
    if user_default == 'cloud_free':
        return 'cloud_free' if free_ok else 'local'
    if user_default == 'cloud':
        if cloud_ok:
            return 'cloud'
        return 'cloud_free' if free_ok else 'local'
    # 未设置偏好：只推免费档。付费档必须由用户显式设为默认（见上方不变量）
    return 'cloud_free' if free_ok else 'local'


def _settings() -> dict:
    """转录默认设置（app_settings 三项）"""
    return {
        'default_engine': asr_repo.get_default_engine(),
        'whisper_model': asr_repo.get_whisper_model(),
        'whisper_device': asr_repo.get_whisper_device(),
    }


def _local_engines_brief() -> list:
    """工作台引擎下拉用：本地引擎的 值 / 显示名 / 是否就绪（**不遍历磁盘大小**）。"""
    from services import local_asr
    from services.transcriber import any_whisper_ready

    out = [{'key': 'local', 'name': '本地 Whisper', 'ready': any_whisper_ready()}]
    for key, spec in local_asr.LOCAL_ENGINES.items():
        out.append({'key': key, 'name': spec.name, 'ready': local_asr.engine_ready(key)})
    return out


def _cloud_providers_brief() -> list:
    """工作台引擎下拉用：云端 provider 精简列表（**脱敏，不含 api_key**）。

    槽位语义：同一 engine 内 `enabled` 且 `sort_order` 最小者生效，其余只是备选
    （`asr_repo.get_provider_for_engine` 的 LIMIT 1）。前端据此把"备选"显式列出来，
    否则用户加了 provider 却在下拉里看不到，会误以为没生效。
    """
    out = []
    for p in asr_repo.list_providers():
        out.append({
            'key': p.get('key') or '',
            'name': p.get('name') or p.get('key') or '',
            'engine': p.get('engine') or 'cloud',
            'enabled': bool(p.get('enabled')),
            'configured': bool(p.get('enabled') and p.get('endpoint') and p.get('api_key')),
            'sort_order': int(p.get('sort_order') or 0),
        })
    return out


def _whisper_entry() -> dict:
    """Whisper 引擎条目（4 档不属引擎注册表：它是独立模型族，档位明细在 whisper 段单列）"""
    from config import LOCAL_MODEL_DIRS
    from services.transcriber import list_local_models

    models = list_local_models()
    base_dir = LOCAL_MODEL_DIRS.get('base') or next(iter(LOCAL_MODEL_DIRS.values()))
    return {
        'key': 'local',
        'name': '本地 Whisper',
        'fee': '免费',
        'languages': '多语种（99 种）',
        'note': '末位兜底引擎：任何引擎失败都可回退到它；档位与设备在下方单独设置',
        'size_hint': '按档位（base ≈ 150MB / medium ≈ 1.5GB）',
        'ready': any(m['ready'] for m in models),
        'busy': False,                     # Whisper 不串行化，无引擎级锁
        'bytes': sum(m['bytes'] for m in models),
        'dir': str(base_dir.parent),
        'parts': [],                       # 档位明细见 whisper 段
        'manual_hint': '手动放置：models/whisper_<档位>/（需 model.bin + tokenizer.json）',
        'download': {'status': 'idle', 'percent': 0, 'message': '', 'error': ''},
    }


def _local_status() -> dict:
    """本地 ASR 状态：引擎列表（含免费标识/就绪/占用/文件明细/下载态）+ Whisper 档位明细。

    含磁盘遍历，调用方必须放进线程池。
    """
    from services import local_asr
    from services.transcriber import list_local_models

    return {
        'engines': [_whisper_entry()] + local_asr.list_engines_status(),
        'sherpa_available': local_asr.sherpa_available(),
        'whisper': {
            'models': list_local_models(),
            'default_model': asr_repo.get_whisper_model(),
            'device': asr_repo.get_whisper_device(),
        },
    }


@router.get("/status")
async def asr_status():
    """转录引擎配置状态（不含密钥）——工作台可用性与默认值的单点来源。

    - cloud_configured / provider_name / model / provider_host：付费档（cloud 槽位）运行时 provider
    - free_configured / free_provider_name / free_model：免费档（cloud_free 槽位）运行时 provider
    - firered_ready：本地 FireRedASR 模型是否就位（前端提示是否需下载）
    - recommended_engine：默认引擎推荐（用户设置优先，其次免费优先；前端只消费，不自行降级）
    - default_engine：用户显式设置的默认引擎（空串 = 未设置）
    """
    from services import local_asr

    cloud_key = provider_for_engine('cloud')
    free_key = provider_for_engine('cloud_free')
    cfg = _asr_cfg() if cloud_key else _provider_cfg('mimo')
    free_cfg = _provider_cfg(free_key) if free_key else {'model': '', 'name': ''}
    try:
        host = urlparse(cfg.get('endpoint') or '').hostname or ''
    except ValueError:
        host = ''
    return {
        "cloud_configured": bool(cloud_key) and cloud_asr_configured(cloud_key),
        "provider_name": cfg.get('name', ''),
        "model": cfg.get('model', ''),
        "provider_host": host,
        "free_configured": bool(free_key) and cloud_asr_configured(free_key),
        "free_provider_name": free_cfg.get('name', ''),
        "free_model": free_cfg.get('model', ''),
        "firered_ready": local_asr.engine_ready('firered'),
        "recommended_engine": recommended_engine(),
        "default_engine": asr_repo.get_default_engine(),
        # 本地下拉按就绪态展示（工作台引擎下拉用；只做文件存在性检查，不遍历磁盘大小）
        "local_engines": _local_engines_brief(),
        # 云端下拉用：槽位内**实际生效**的 provider key + 全部云端 provider（脱敏）
        # —— 下拉标签按生效 provider 名渲染，备选在提示里列出（见 _cloud_providers_brief）
        "cloud_provider_key": cloud_key or '',
        "free_provider_key": free_key or '',
        "providers": _cloud_providers_brief(),
    }


@router.get("/overview")
async def asr_overview():
    """ASR 模型域总览：云端 provider 列表 + 本地模型状态 + 设置 + 推荐引擎。

    一次喂满管理页（避免前端多次请求）；磁盘遍历在线程池执行，不阻塞事件循环。
    """
    local = await asyncio.to_thread(_local_status)
    return {
        'providers': [mask_provider(p) for p in asr_repo.list_providers()],
        'local': local,
        'settings': _settings(),
        'recommended_engine': recommended_engine(),
    }
