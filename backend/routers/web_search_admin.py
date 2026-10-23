"""联网检索配置与自检（2026-10-23）

为什么有这一层：2026-10-23 11:41 的「联网失败」实际是**链编排**问题——Ollama 抖动
卡满 20s，吃掉 25s 总预算的 80%，Tavily 只剩 5s 也超时，Firecrawl 与免 Key 的 DDGS
**一次都没发出去**就被判「未尝试（预算已用尽）」。用户在页面上只看到一句失败文案，
既看不到是哪一级失败、也改不了超时/预算。

本模块把整条链变成可见、可配、可自测：
- GET  /api/web-search/config  当前链路、Key 来源（脱敏）、超时、预算、最近 20 次检索
- PUT  /api/web-search/config  保存 Key / 启用 / 超时 / 总预算（空 Key 与含 **** = 不修改）
- POST /api/web-search/test    真实检索一次（可指定单个后端），失败原因原样透出

约定（与 ASR/模型管理一致，勿破坏）：
- Key 落 `app_settings`（`db/search_repo`），运行时经 `services/web_search` 读取 → 改完即生效
- **Key 明文绝不出接口**（只回脱敏串 + 来源），否则管理页会把整个 Key 打到浏览器控制台
- 先集中校验全部字段、全通过才写入（避免「报错但前几个字段已落库」）
"""
import asyncio
import logging
import socket
import time
from typing import Any, Dict, List
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException

from db import search_repo
from models.schemas import WebSearchConfigUpdate, WebSearchTestRequest
from services import web_search

logger = logging.getLogger(__name__)
router = APIRouter()

MASK_MARK = "****"

# 纯展示元信息（链路角色 / 申请入口）。超时默认值仍以 services/web_search 为准。
PROVIDER_META: Dict[str, Dict[str, str]] = {
    "ollama": {
        "role": "免费主路径",
        "apply_url": "https://ollama.com/settings/keys",
        "note": "Ollama Web Search，免费额度；中文正文较长。",
    },
    "tavily": {
        "role": "配 Key 启用",
        "apply_url": "https://app.tavily.com",
        "note": "免费 1000 credits/月，basic 档 1 credit/次。",
    },
    "firecrawl": {
        "role": "配 Key 启用",
        "apply_url": "https://firecrawl.dev",
        "note": "免费 1000 credits/月，country=CN 中文定向。",
    },
}

# 超时范围与 services/web_search 共用一份：那边是运行时降级的唯一判据，
# 两处各写一套会出现「页面存得进、运行时却回落到默认」的隐形不一致。
_TIMEOUT_MIN = web_search.TIMEOUT_MIN
_TIMEOUT_MAX = web_search.TIMEOUT_MAX
_BUDGET_MIN = 5.0
_BUDGET_MAX = 300.0
_KEY_MAX_LEN = 200
# 代理探测的 TCP 超时：够本机/局域网代理应答，又不至于拖慢页面打开
_PROXY_PROBE_TIMEOUT = 0.4


def _mask(raw: str) -> str:
    """与 ASR 的 mask_provider 同口径：前 4 + **** + 后 4；过短全遮蔽。"""
    if not raw:
        return ""
    return raw[:4] + MASK_MARK + raw[-4:] if len(raw) > 8 else MASK_MARK


def _proxy_status(proxy: str) -> Dict[str, Any]:
    """代理可达性（TCP 连通即算可达）。

    为什么放进配置接口：本机代理没启动时，三个 HTTP 后端会**同时**报
    「All connection attempts failed」，用户只看到"联网失败"却不知道先去开代理。
    """
    if not proxy:
        return {"configured": False, "reachable": None, "detail": "未配置代理（直连）"}
    parsed = urlparse(proxy if "://" in proxy else f"http://{proxy}")
    host = parsed.hostname
    if not host:
        return {"configured": True, "reachable": False, "detail": f"代理地址无法解析：{proxy}"}
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        with socket.create_connection((host, port), timeout=_PROXY_PROBE_TIMEOUT):
            pass
        return {"configured": True, "reachable": True, "detail": f"{host}:{port} 可连接"}
    except OSError as exc:
        return {
            "configured": True, "reachable": False,
            "detail": (f"{host}:{port} 连不上（{exc.__class__.__name__}）"
                       f"——代理没启动时所有搜索后端都会失败"),
        }


async def _config_payload() -> Dict[str, Any]:
    """GET / PUT 共用的响应体（PUT 返回保存后的真值，前端据此回填，避免假成功）。"""
    snap = web_search.runtime_snapshot()
    providers: List[Dict[str, Any]] = []
    for item in snap["providers"]:
        key = item["key"]
        raw = web_search.resolve_key(key)
        item = dict(item)
        item.update(PROVIDER_META.get(key, {}))
        item["has_key"] = bool(raw)
        item["key_masked"] = _mask(raw)
        # 「已配置」= 有 Key（不看 enabled）：停用是独立开关，前端要能分别显示
        item["configured"] = bool(raw)
        providers.append(item)
    # 代理探测放到线程里：socket 是同步的，直接在这里调会卡住事件循环
    proxy_status = await asyncio.to_thread(_proxy_status, snap["proxy"])
    return {
        "providers": providers,
        "ddgs": snap["ddgs"],
        "total_budget": snap["total_budget"],
        "default_total_budget": snap["default_total_budget"],
        "min_slice": snap["min_slice"],
        "ddgs_reserve": snap["ddgs_reserve"],
        "proxy": snap["proxy"],
        "proxy_status": proxy_status,
        "recent": snap["recent"],
        "chain": [p["key"] for p in providers if p["enabled"] and p["has_key"]]
                 + (["ddgs"] if snap["ddgs"]["enabled"] and snap["ddgs"]["available"] else []),
    }


@router.get("/config")
async def get_config():
    """当前联网检索链路与配置（Key 只出脱敏串）"""
    return await _config_payload()


@router.put("/config")
async def update_config(body: WebSearchConfigUpdate):
    """保存配置。校验全部通过才落库；返回保存后的真值。"""
    updates: Dict[str, str] = {}
    deletes: List[str] = []

    for name, patch in (body.providers or {}).items():
        key = (name or "").strip().lower()
        if key not in web_search.ALL_PROVIDERS:
            raise HTTPException(
                status_code=400,
                detail=f"未知搜索后端：{name}（可选 {' / '.join(web_search.ALL_PROVIDERS)}）",
            )
        if patch.timeout is not None:
            if not _TIMEOUT_MIN <= patch.timeout <= _TIMEOUT_MAX:
                raise HTTPException(
                    status_code=400,
                    detail=(f"{key} 超时必须在 {_TIMEOUT_MIN:g}~{_TIMEOUT_MAX:g} 秒之间"
                            f"（收到 {patch.timeout:g}）"),
                )
            updates[f"timeout.{key}"] = f"{patch.timeout:g}"
        if patch.enabled is not None:
            updates[f"enabled.{key}"] = "1" if patch.enabled else "0"
        if patch.clear_key:
            deletes.append(f"api_key.{key}")
        elif patch.api_key is not None:
            value = patch.api_key.strip()
            # 留空或含脱敏串 = 不修改：防止把 `abcd****wxyz` 回写覆盖真 Key
            if value and MASK_MARK not in value:
                if len(value) > _KEY_MAX_LEN:
                    raise HTTPException(
                        status_code=400,
                        detail=f"{key} 的 Key 过长（{len(value)} 字符，上限 {_KEY_MAX_LEN}）",
                    )
                updates[f"api_key.{key}"] = value

    if body.total_budget is not None:
        if body.total_budget != 0 and not _BUDGET_MIN <= body.total_budget <= _BUDGET_MAX:
            raise HTTPException(
                status_code=400,
                detail=(f"总预算必须是 0（关闭）或 {_BUDGET_MIN:g}~{_BUDGET_MAX:g} 秒"
                        f"（收到 {body.total_budget:g}）"),
            )
        updates["total_budget"] = f"{body.total_budget:g}"

    if body.ddgs_enabled is not None:
        # 与其它后端同构：统一写 `enabled.ddgs`（provider_enabled("ddgs") 读的就是它，
        # 另起一个 ddgs_enabled 键会让「页面上关了、运行时还开着」）
        updates["enabled.ddgs"] = "1" if body.ddgs_enabled else "0"

    if not updates and not deletes:
        raise HTTPException(status_code=400, detail="没有需要保存的改动")

    # 集中校验已全部通过，这里才开始写
    failed = [suffix for suffix, value in updates.items()
              if not search_repo.set_value(suffix, value)]
    failed += [suffix for suffix in deletes if not search_repo.delete_value(suffix)]
    if failed:
        logger.error(f"联网检索配置写入失败: {failed}")
        raise HTTPException(
            status_code=500,
            detail=f"保存失败：{'、'.join(failed)}（请检查数据库可写后重试）",
        )

    logger.info(f"联网检索配置已更新: {sorted(list(updates) + [d + '(delete)' for d in deletes])}")
    return await _config_payload()


@router.post("/test")
async def test_search(body: WebSearchTestRequest):
    """真实检索一次（会消耗额度）。provider 为空 = 跑完整链路，可看到每一级的失败原因。"""
    query = (body.query or "").strip()
    if not query:
        raise HTTPException(status_code=400, detail="测试关键词不能为空")
    if len(query) > web_search.MAX_QUERY_CHARS:
        query = query[:web_search.MAX_QUERY_CHARS]   # 与真实链路同一截断口径

    started = time.monotonic()
    provider = (body.provider or "").strip().lower()

    if not provider:
        outcome = await web_search.web_search_collect(query, max_results=5)
        return {
            "ok": outcome.ok,
            "provider": outcome.provider,
            "elapsed": round(time.monotonic() - started, 2),
            "sources": outcome.sources,
            "error": outcome.error,
            "mode": "chain",
        }

    if provider not in web_search.ALL_PROVIDERS + ("ddgs",):
        raise HTTPException(
            status_code=400,
            detail=(f"未知搜索后端：{body.provider}"
                    f"（可选 {' / '.join(web_search.ALL_PROVIDERS + ('ddgs',))}）"),
        )

    if provider == "ddgs":
        if not web_search.provider_enabled("ddgs"):
            return _fail(provider, started, "DuckDuckGo 兜底已在管理页停用")
        if not web_search.ddgs_available():
            return _fail(provider, started, "ddgs 包未安装（pip install ddgs）")
        coro = web_search.ddgs_search(query, max_results=5)
    else:
        if not web_search.provider_enabled(provider):
            return _fail(provider, started, f"{provider} 已在管理页停用")
        if not web_search.resolve_key(provider):
            return _fail(
                provider, started,
                f"未配置 {provider} 的 Key（本页填入，或设环境变量 / config.py）",
            )
        fn = getattr(web_search, f"{provider}_search")
        timeout = web_search.provider_timeout(
            provider, web_search.DEFAULT_TIMEOUTS.get(provider, web_search.OLLAMA_TIMEOUT))
        coro = fn(query, max_results=5, timeout=timeout)

    try:
        results = await coro
    except Exception as exc:  # 失败原因原样透出（后端真实报错比"测试失败"有用）
        logger.warning(f"[web_search/test] {provider} 自检失败: {type(exc).__name__}: {exc}")
        return _fail(provider, started, web_search._short_error(exc))
    return {
        "ok": bool(results),
        "provider": provider,
        "elapsed": round(time.monotonic() - started, 2),
        "sources": results or [],
        "error": "" if results else f"{provider} 返回 0 条结果",
        "mode": "single",
    }


def _fail(provider: str, started: float, error: str) -> Dict[str, Any]:
    return {
        "ok": False,
        "provider": provider,
        "elapsed": round(time.monotonic() - started, 2),
        "sources": [],
        "error": error,
        "mode": "single",
    }
