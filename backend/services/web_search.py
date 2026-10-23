"""
YouTube Tool V2 - 网页搜索服务（联网检索的**唯一实现**，追问与深度研究共用）

四条后端（按优先级，前三级配 Key 才参与，未配自动跳过）：
1. Ollama Web Search（免费主路径，需要 API Key）
   POST {base}/api/web_search   headers: Authorization: Bearer <key>
   body: {query, max_results(≤10)}   200 : {results: [{title, url, content}]}
   Key 申请：ollama.com/settings/keys
   2026-10-07 实测：免费可用，代理/直连均通，中文结果正文长（最长 ~3700 字符）。
2. Tavily（配 Key 即启用；免费 1000 credits/月，basic=1 credit/次）
   POST {base}/search   headers: Authorization: Bearer tvly-…
   body: {query, search_depth:"basic", max_results(≤20), include_answer:false, include_usage:true}
   200 : {results: [{title, url, content, score}]}；错误码 432/433=额度、401=Key 无效、429=限流
   Key 申请：app.tavily.com
3. Firecrawl（配 Key 即启用；免费 1000 credits/月，country=CN 中文定向）
   POST {base}/v2/search   body: {query, limit(≤20), country:"CN", sources:[{type:"web"}]}
   200 : {data: {web: [{title, url, description}]}}；402=额度、401=Key 无效
   注意：免 Key 本机实测 403，故必须配 Key 才参与。Key 申请：firecrawl.dev
4. DuckDuckGo（ddgs 包，免 Key 殿后兜底）

Key 解析三级兜底：DB（管理页配置，`app_settings`）→ 环境变量 → config.py。
页面写的配置优先，是为了「改完立刻生效、打包版也能改」（config.py 打包后不可写）。

（智谱 Web Search 已于 2026-10-07 整体移除：账号套餐过期欠费，用户决定弃用。）

设计约定：搜索只负责取回原始链接与摘要，**不调用任何 LLM 做总结**；
总结交给用户自己选的回答模型（提示词里带上编号资料）。
失败不静默：web_search_collect 返回的 SearchOutcome.error 承载可行动原因。
**时间预算**：整条链共享总预算（DB 可配，缺省 SEARCH_TOTAL_BUDGET=25s）。

★ 2026-10-23「公平切片」：每级可用超时 = min(自身默认, 剩余预算 ÷ 剩余级数)。
  修复前的实际故障（日志 2026-10-23 11:41）：Ollama 抖动卡满 20s，把 25s 预算吃掉
  80%，Tavily 只剩 5s 也超时，Firecrawl 与免 Key 的 DDGS **一次都没发出去**就被判
  「未尝试（预算已用尽）」——用户看到"联网失败"，其实整条链只试了一级半。
  改成公平切片后，一级卡住最多吃掉自己那份，后面每级都至少有一次机会。
"""
import asyncio
import importlib.util
import logging
import os
import re
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, NamedTuple, Optional

import httpx

from services.httpx_errors import describe_http_error, describe_http_response

logger = logging.getLogger(__name__)

# 后端 base（可环境变量覆盖）
OLLAMA_SEARCH_BASE = os.getenv("OLLAMA_SEARCH_BASE", "https://ollama.com")
TAVILY_SEARCH_BASE = os.getenv("TAVILY_SEARCH_BASE", "https://api.tavily.com")
FIRECRAWL_SEARCH_BASE = os.getenv("FIRECRAWL_SEARCH_BASE", "https://api.firecrawl.dev")

MAX_RESULTS = 50
DEFAULT_RESULTS = 5
# ollama 单次最多 10 条；tavily/firecrawl 适配层限 20
OLLAMA_MAX_RESULTS = 10
ADAPTER_MAX_RESULTS = 20

# 单次搜索超时（秒）
OLLAMA_TIMEOUT = 20.0
TAVILY_TIMEOUT = 20.0
FIRECRAWL_TIMEOUT = 25.0
# DDGS 实测（2026-09-16）：内部多引擎轮询，单次耗时 2~26s 波动很大，且 duckduckgo 直连
# 经代理会 TLS 握手失败（auto 聚合可用）。故拆成「单请求超时」+「整体预算」两个阈值。
DDGS_REQUEST_TIMEOUT = 10.0
DDGS_TOTAL_TIMEOUT = 25.0

# 兜底预留（秒）。2026-10-23 实测：DDGS 单次 13.68s（内部多引擎轮询，2~26s 波动）。
# 按公平切片它只能分到「总预算 ÷ 4 ≈ 6.25s」——等于「配了免 Key 兜底却永远来不及」。
# 它只在前面三级**全部失败**时才跑，所以允许它突破总预算：最坏总耗时 ≈ 总预算 + 12s，
# 比"快速失败、什么都没拿到"有用。管理页「最坏等待」会如实加上这一段。
DDGS_RESERVE = 12.0

# 整条链的**总预算**（秒）：四级串行 await，若每级都吃满自己的超时，最坏要 ~90s 用户干等。
# 现在四级共享这一个预算——每级只拿到「剩余时间」，剩余不足 SEARCH_MIN_SLICE 就不再启动下一级，
# 被跳过的级会写进 error（哪级没试、为什么），不静默。设 <=0 关闭预算（退回各级独立超时）。
SEARCH_TOTAL_BUDGET = float(os.getenv("SEARCH_TOTAL_BUDGET_SECONDS", "25"))
SEARCH_MIN_SLICE = float(os.getenv("SEARCH_MIN_SLICE_SECONDS", "3"))

# 管理页可配的超时范围（路由校验与服务层降级共用同一份）。
# ★ 2026-10-23 自检发现：两处曾各写一套（服务层 1~120、路由 3~120），
#   DB 里若有 1.5 这种值，运行时会用 1.5s（必然全失败）而页面保存时又报错——口径必须唯一。
TIMEOUT_MIN = 3.0
TIMEOUT_MAX = 120.0

# 检索关键词上限：用户误把整篇文章粘进追问时，超长 query 会被后端 400 甚至限流，
# 截断比整条链失败好（前 500 字足够表达检索意图）。
MAX_QUERY_CHARS = 500


def _fmt_sec(seconds: float) -> str:
    """秒数文案：整数不拖小数尾巴，非整数保留一位（0.5 → "0.5"，25.0 → "25"）"""
    return f"{seconds:.1f}".rstrip("0").rstrip(".")


class SearchUnavailable(Exception):
    """搜索后端不可用（未配置 Key 等），文案面向用户可行动。"""


class SearchError(Exception):
    """搜索调用失败（HTTP 非 200 / 响应无法解析），消息含服务端真实原因。"""


@dataclass
class SearchOutcome:
    """一次联网检索的结果与诊断信息（失败可见化的载体）。"""

    sources: List[Dict[str, str]] = field(default_factory=list)
    text: str = ""
    provider: str = ""      # "ollama" | "tavily" | "firecrawl" | "ddgs" | ""（均未成功）
    error: str = ""         # 人类可读原因；"" 表示无错误

    @property
    def ok(self) -> bool:
        return bool(self.sources)


# ============ 配置解析（DB → env → config.py，单点） ============

def _db_settings() -> Dict[str, str]:
    """读取管理页写入的配置（`app_settings` 的 `web_search.*`）。

    独立成函数是为了「唯一读取点」：读取失败只告警并降级为空（后续层照常兜底），
    但绝不静默——否则页面配了 Key 却不生效时无从排查。
    """
    try:
        from db import search_repo
        return search_repo.get_all()
    except Exception as exc:
        logger.warning(f"读取联网检索配置失败（按未配置降级）: {type(exc).__name__}: {exc}")
        return {}


def _setting(suffix: str) -> str:
    return (_db_settings().get(suffix) or "").strip()


def _clean_key(raw: str) -> str:
    """Key 清洗：去首尾空白与包裹引号。

    ★ 2026-10-23 自检：从 config.py / 环境变量复制来的 Key 常带尾随空格或整段引号
    （`.env` 写成 `TAVILY_API_KEY="tvly-…"` 时尤其常见）。这类 Key 塞进
    `Authorization` 头会让 httpx 抛 `Illegal header value`，用户只看到"联网失败"，
    完全猜不到根因是一个空格——统一在这里洗掉，三处来源同一口径。
    """
    if not raw:
        return ""
    return raw.strip().strip('"').strip("'").strip()


def _resolve_key(env_name: str, config_attr: str, provider: str) -> str:
    """Key 三级兜底：DB（管理页）→ 环境变量 → config.py（三处走同一套清洗）"""
    db_key = _clean_key(_setting(f"api_key.{provider}"))
    if db_key:
        return db_key
    api_key = _clean_key(os.getenv(env_name, ""))
    if api_key:
        return api_key
    try:
        import config as cfg
    except Exception as exc:  # config.py 缺失时不该让搜索整体崩掉
        logger.debug(f"导入 config 失败: {exc}")
        return ""
    return _clean_key(getattr(cfg, config_attr, "") or "")


def key_source(provider: str) -> str:
    """Key 的实际来源：db / env / config / ""（未配置）。管理页据此说明"改哪里生效"。

    判空与 `_resolve_key` 用同一套清洗：否则环境变量是几个空格时
    「来源=env」而实际发出去的请求用的是空 Key，两边对不上。
    """
    if _clean_key(_setting(f"api_key.{provider}")):
        return "db"
    if _clean_key(os.getenv(_ENV_KEYS[provider], "")):
        return "env"
    try:
        import config as cfg
    except Exception:
        return ""
    return "config" if _clean_key(getattr(cfg, _CONFIG_ATTRS[provider], "")) else ""


def resolve_ollama_key() -> str:
    return _resolve_key("OLLAMA_SEARCH_API_KEY", "OLLAMA_SEARCH_API_KEY", "ollama")


def resolve_tavily_key() -> str:
    return _resolve_key("TAVILY_API_KEY", "TAVILY_API_KEY", "tavily")


def resolve_firecrawl_key() -> str:
    return _resolve_key("FIRECRAWL_API_KEY", "FIRECRAWL_API_KEY", "firecrawl")


_ENV_KEYS = {
    "ollama": "OLLAMA_SEARCH_API_KEY",
    "tavily": "TAVILY_API_KEY",
    "firecrawl": "FIRECRAWL_API_KEY",
}
_CONFIG_ATTRS = {
    "ollama": "OLLAMA_SEARCH_API_KEY",
    "tavily": "TAVILY_API_KEY",
    "firecrawl": "FIRECRAWL_API_KEY",
}

# 可配 Key 的后端（管理页与路由校验共用这一份，勿各写一份）
ALL_PROVIDERS = tuple(_ENV_KEYS)


def resolve_key(provider: str) -> str:
    """统一取 Key 的入口（管理页脱敏展示、自检端点判「是否配置」都走它）"""
    if provider not in _ENV_KEYS:
        return ""
    return _resolve_key(_ENV_KEYS[provider], _CONFIG_ATTRS[provider], provider)


def provider_enabled(provider: str) -> bool:
    """该后端是否启用（缺省启用：与改造前"配了 Key 就参与"一致）"""
    value = _setting(f"enabled.{provider}")
    if not value:
        return True
    return value not in ("0", "false", "False", "off")


def provider_timeout(provider: str, default: float) -> float:
    """该后端的实际超时（管理页可配，非法/越界值回落默认，不让坏配置把搜索打死）"""
    raw = _setting(f"timeout.{provider}")
    if not raw:
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        logger.warning(f"联网检索配置 timeout.{provider}={raw!r} 不是数字，回落默认 {default}s")
        return default
    if not TIMEOUT_MIN <= value <= TIMEOUT_MAX:
        logger.warning(
            f"联网检索配置 timeout.{provider}={value}s 超出 {TIMEOUT_MIN:g}~{TIMEOUT_MAX:g}，"
            f"回落默认 {default}s")
        return default
    return value


def effective_budget() -> float:
    """整条链总预算（管理页可配）。

    未配置 → SEARCH_TOTAL_BUDGET；**恰好 0** → 关闭预算（各级回自身默认超时）；
    其它越界值（含负数）→ 告警并回落默认。负数不当"关闭"是刻意的：
    脏配置（如 -1）不该悄悄把预算关掉，否则最坏等待时间成谜。
    """
    raw = _setting("total_budget")
    if not raw:
        return SEARCH_TOTAL_BUDGET
    try:
        value = float(raw)
    except (TypeError, ValueError):
        logger.warning(f"联网检索配置 total_budget={raw!r} 不是数字，回落 {SEARCH_TOTAL_BUDGET}s")
        return SEARCH_TOTAL_BUDGET
    if value != 0 and not 5.0 <= value <= 300.0:
        logger.warning(f"联网检索配置 total_budget={value}s 超出 5~300，回落 {SEARCH_TOTAL_BUDGET}s")
        return SEARCH_TOTAL_BUDGET
    return value


def ollama_configured() -> bool:
    return bool(resolve_ollama_key())


def tavily_configured() -> bool:
    return bool(resolve_tavily_key())


def firecrawl_configured() -> bool:
    return bool(resolve_firecrawl_key())


def ddgs_available() -> bool:
    """ddgs 包是否可用（免 Key 兜底后端）"""
    return importlib.util.find_spec("ddgs") is not None


# ============ 统一结构与错误处理 ============

# 连接类异常：文案必须指到网络/代理。否则 httpx 的「All connection attempts failed」
# 会被误读成「Key 失效」——2026-10-23 自检时本机代理 7897 未启动就是这样，
# 三个后端全挂而报错里一个「代理」字样都没有。
_CONNECTION_ERRORS = (
    httpx.ConnectError, httpx.ProxyError, httpx.TimeoutException,
    ConnectionError, TimeoutError,
)


def _connection_hint(exc: Exception) -> str:
    """连接失败时补一句「往哪看」：当前代理地址 / 通常需要代理"""
    if not isinstance(exc, _CONNECTION_ERRORS):
        return ""
    proxy = resolve_search_proxy()
    if proxy:
        return f"当前走代理 {proxy}，代理未启动或端口不对时会这样"
    return "国内网络通常需要代理：设 HTTPS_PROXY 或 config.py 的 PROXY"


def _short_error(exc: Exception) -> str:
    """单行短错误：httpx 的 HTTPStatusError 透出服务端真实原因"""
    if isinstance(exc, httpx.HTTPStatusError):
        return describe_http_error(exc)
    msg = re.sub(r"\s+", " ", str(exc) or exc.__class__.__name__).strip()
    hint = _connection_hint(exc)
    if hint:
        msg = f"{msg}；{hint}" if msg else hint
    return msg[:300] or exc.__class__.__name__


def _to_source(raw: Dict, snippet_limit: int = 500, media: str = "") -> Dict[str, str]:
    """各后端结果条目 → 统一 result 结构"""
    snippet = raw.get("content") or raw.get("snippet") or raw.get("description") or ""
    return {
        "title": (raw.get("title") or media or "来源").strip(),
        "url": raw.get("link") or raw.get("url") or raw.get("href") or "",
        "snippet": re.sub(r"\s+", " ", snippet).strip()[:snippet_limit],
        "media": raw.get("media", "") or media,
        "date": raw.get("publish_date") or raw.get("date") or "",
    }


# HTTP 状态 → 可行动提示（错误码语义来自 ting-ear 适配器实测，2026-10）
_STATUS_HINTS = {
    "ollama": {
        401: "Ollama API Key 无效，请到 ollama.com/settings/keys 重新复制",
        403: "Ollama 拒绝访问，请检查 Key 是否有效（ollama.com/settings/keys）",
        402: "Ollama 账户额度不足，请到 ollama.com 检查订阅",
        429: "Ollama 限流，请稍后重试",
    },
    "tavily": {
        401: "Tavily API Key 无效，请到 app.tavily.com 重新复制",
        403: "Tavily API Key 无效，请到 app.tavily.com 重新复制",
        432: "Tavily 免费额度已用完（每月 1 日重置），可到 app.tavily.com 升级",
        433: "Tavily 按量付费上限已用完，请检查控制台账单设置",
        429: "Tavily 限流，请稍后重试",
    },
    "firecrawl": {
        401: "Firecrawl API Key 无效，请到 firecrawl.dev 检查",
        403: "Firecrawl 拒绝访问，请检查 Key 是否有效（firecrawl.dev）",
        402: "Firecrawl 额度已用完（免费档 1000 credits/月），请到 firecrawl.dev 查看",
        429: "Firecrawl 限流（免费档 10 次/分），请稍后重试",
    },
}


def _raise_provider_error(provider: str, resp: httpx.Response) -> None:
    """非 200 统一抛 SearchError：服务端真实原因 + 可行动提示。"""
    reason = describe_http_response(resp)
    hint = _STATUS_HINTS.get(provider, {}).get(resp.status_code, "")
    raise SearchError(f"{reason}；{hint}" if hint else reason)


# ============ Ollama Web Search（免费主路径） ============

async def ollama_search(
    query: str,
    max_results: int = DEFAULT_RESULTS,
    snippet_limit: int = 500,
    timeout: float = OLLAMA_TIMEOUT,
) -> List[Dict[str, str]]:
    """Ollama Web Search API。

    Raises:
        SearchUnavailable: 未配置 Key
        SearchError: 调用或解析失败（由调用方决定是否降级）
    """
    api_key = resolve_ollama_key()
    if not api_key:
        raise SearchUnavailable(
            "未配置 Ollama 搜索 Key（可设环境变量 OLLAMA_SEARCH_API_KEY 或写入 config.py，"
            "申请入口：ollama.com/settings/keys）"
        )

    count = max(1, min(int(max_results), OLLAMA_MAX_RESULTS))
    base = OLLAMA_SEARCH_BASE.rstrip("/")
    async with httpx.AsyncClient(timeout=timeout, proxy=resolve_search_proxy() or None) as client:
        resp = await client.post(
            f"{base}/api/web_search",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={"query": (query or "").strip(), "max_results": count},
        )
        if resp.status_code != 200:
            _raise_provider_error("ollama", resp)
        data = resp.json()

    raw = data.get("results") or []
    results = []
    for r in raw:
        if isinstance(r, dict):
            item = _to_source(r, snippet_limit=snippet_limit, media="Ollama")
            if item["url"] or item["title"]:
                results.append(item)
    logger.info(
        f"Ollama 搜索完成: query={(query or '')[:40]!r}, results={len(results)}"
    )
    return results


# ============ Tavily（配 Key 即启用） ============

async def tavily_search(
    query: str,
    max_results: int = DEFAULT_RESULTS,
    snippet_limit: int = 500,
    timeout: float = TAVILY_TIMEOUT,
) -> List[Dict[str, str]]:
    """Tavily Search API（固定 basic 档：1 credit/次，质量提升有限的高级档不开放）。

    Raises:
        SearchUnavailable: 未配置 Key
        SearchError: 调用或解析失败
    """
    api_key = resolve_tavily_key()
    if not api_key:
        raise SearchUnavailable(
            "未配置 Tavily Key（可设环境变量 TAVILY_API_KEY 或写入 config.py，"
            "申请入口：app.tavily.com）"
        )

    count = max(1, min(int(max_results), ADAPTER_MAX_RESULTS))
    base = TAVILY_SEARCH_BASE.rstrip("/")
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(
            f"{base}/search",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "query": (query or "").strip(),
                # 固定 basic：1 credit。advanced（2 credits）质量提升有限，不开放
                "search_depth": "basic",
                "max_results": count,
                # 只要结构化结果，不要 LLM 总结（综合交给用户自选的回答模型）
                "include_answer": False,
                "include_usage": True,
            },
        )
        if resp.status_code != 200:
            _raise_provider_error("tavily", resp)
        data = resp.json()

    raw = data.get("results") or []
    results = []
    for r in raw:
        if isinstance(r, dict):
            item = _to_source(r, snippet_limit=snippet_limit, media="Tavily")
            if item["url"] or item["title"]:
                results.append(item)
    logger.info(f"Tavily 搜索完成: query={(query or '')[:40]!r}, results={len(results)}")
    return results


# ============ Firecrawl（配 Key 即启用，中文定向） ============

async def firecrawl_search(
    query: str,
    max_results: int = DEFAULT_RESULTS,
    snippet_limit: int = 500,
    timeout: float = FIRECRAWL_TIMEOUT,
) -> List[Dict[str, str]]:
    """Firecrawl Search API（country=CN 地区定向，中文命中更好）。

    Raises:
        SearchUnavailable: 未配置 Key
        SearchError: 调用或解析失败
    """
    api_key = resolve_firecrawl_key()
    if not api_key:
        raise SearchUnavailable(
            "未配置 Firecrawl Key（可设环境变量 FIRECRAWL_API_KEY 或写入 config.py，"
            "申请入口：firecrawl.dev）"
        )

    count = max(1, min(int(max_results), ADAPTER_MAX_RESULTS))
    base = FIRECRAWL_SEARCH_BASE.rstrip("/")
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(
            f"{base}/v2/search",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "query": (query or "").strip(),
                "limit": count,
                "country": "CN",
                "sources": [{"type": "web"}],
            },
        )
        if resp.status_code != 200:
            _raise_provider_error("firecrawl", resp)
        data = resp.json()

    raw = (data.get("data") or {}).get("web") or []
    results = []
    for r in raw:
        if isinstance(r, dict):
            item = _to_source(r, snippet_limit=snippet_limit, media="Firecrawl")
            if item["url"] or item["title"]:
                results.append(item)
    logger.info(f"Firecrawl 搜索完成: query={(query or '')[:40]!r}, results={len(results)}")
    return results


# ============ DuckDuckGo 兜底（ddgs，免 Key） ============

def resolve_search_proxy() -> str:
    """DDGS 走的代理。

    坑点（2026-09-16 实测）：`ddgs`/`primp` **不会**自动读取 HTTP_PROXY/HTTPS_PROXY
    环境变量，不显式传 `proxy=` 时在国内网络直接超时（表现为「联网开关没用」）。
    优先级：config.PROXY（项目显式配置）→ HTTPS_PROXY/HTTP_PROXY（系统级代理）。
    ollama 走 httpx 原生客户端（会读环境变量），但显式传入同一来源也无害。
    """
    try:
        from config import PROXY
        if PROXY:
            return PROXY
    except Exception as exc:
        logger.debug(f"读取 config.PROXY 失败: {exc}")
    for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        value = os.getenv(name)
        if value:
            return value
    return ""


def _ddgs_search_sync(query: str, max_results: int, proxy: str = "") -> List[Dict[str, str]]:
    from ddgs import DDGS

    results: List[Dict[str, str]] = []
    with DDGS(timeout=DDGS_REQUEST_TIMEOUT, proxy=proxy or None) as ddgs:
        for r in ddgs.text(query, max_results=max_results):
            results.append({
                "title": (r.get("title") or "来源").strip(),
                "url": r.get("href", ""),
                "snippet": re.sub(r"\s+", " ", r.get("body") or "").strip()[:500],
                "media": "DuckDuckGo",
                "date": "",
            })
    return results


async def ddgs_search(query: str, max_results: int = DEFAULT_RESULTS) -> List[Dict[str, str]]:
    """DuckDuckGo 搜索（在线程中执行并加总超时，DDGS 内部各引擎默认超时过长）"""
    proxy = resolve_search_proxy()
    return await asyncio.wait_for(
        asyncio.to_thread(_ddgs_search_sync, query, max_results, proxy),
        timeout=DDGS_TOTAL_TIMEOUT,
    )


# ============ 统一入口 ============

def fmt_sources(sources: List[Dict[str, str]]) -> str:
    """把 sources 渲染成编号文本，便于注入回答模型上下文"""
    lines = []
    for i, s in enumerate(sources, 1):
        line = f"[{i}] {s.get('title', '来源')}"
        if s.get("snippet"):
            line += f"\n    {s['snippet']}"
        if s.get("url"):
            line += f"\n    链接: {s['url']}"
        if s.get("date"):
            line += f"\n    时间: {s['date']}"
        lines.append(line)
    return "\n\n".join(lines)


class _HttpProvider(NamedTuple):
    """HTTP 型搜索后端声明（加一级 = 在这张表里加一行）。

    函数以**模块内名字**声明、调用时再解析：导入时捕获函数对象会让测试打桩
    （monkeypatch.setattr(web_search, "tavily_search", fake)）与运行时替换失效。
    """

    name: str          # 展示名；SearchOutcome.provider 取其小写
    configured_name: str
    search_name: str
    timeout: float
    fail_label: str    # 失败文案前缀，如 "Ollama 联网搜索失败"
    zero_label: str    # 0 条结果文案
    missing_note: str = ""  # 未配置 Key 时的可行动提示（空串 = 跳过且不写 error，避免噪音）


_HTTP_PROVIDERS = (
    _HttpProvider(
        "Ollama", "ollama_configured", "ollama_search", OLLAMA_TIMEOUT,
        "Ollama 联网搜索失败", "Ollama 联网搜索返回 0 条结果",
        "未配置 Ollama 搜索 Key（可设环境变量 OLLAMA_SEARCH_API_KEY 或写入 config.py，"
        "申请入口：ollama.com/settings/keys）",
    ),
    _HttpProvider(
        "Tavily", "tavily_configured", "tavily_search", TAVILY_TIMEOUT,
        "Tavily 搜索失败", "Tavily 返回 0 条结果",
    ),
    _HttpProvider(
        "Firecrawl", "firecrawl_configured", "firecrawl_search", FIRECRAWL_TIMEOUT,
        "Firecrawl 搜索失败", "Firecrawl 返回 0 条结果",
    ),
)


# ============ 最近检索记录（管理页回看「上次为什么失败」） ============

_RECENT_LIMIT = 20
_recent: "deque[Dict[str, Any]]" = deque(maxlen=_RECENT_LIMIT)


def recent_searches() -> List[Dict[str, Any]]:
    """最近若干次检索（新的在前）。

    进程内环形缓冲、不落库：排查「刚才为什么没联上」是即时需求，重启即清空；
    真正的长期审计在 backend/data/logs。
    """
    return list(reversed(_recent))


def _record_recent(
    query: str, outcome: SearchOutcome, elapsed: float,
) -> None:
    _recent.append({
        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "query": (query or "")[:120],
        "ok": outcome.ok,
        "provider": outcome.provider,
        "count": len(outcome.sources),
        "elapsed": round(elapsed, 2),
        "error": (outcome.error or "")[:500],
    })


# 各后端默认超时（管理页/自检取默认值时用，勿在别处再抄一份数字）
DEFAULT_TIMEOUTS = {
    "ollama": OLLAMA_TIMEOUT,
    "tavily": TAVILY_TIMEOUT,
    "firecrawl": FIRECRAWL_TIMEOUT,
}


async def web_search_collect(
    query: str,
    max_results: int = DEFAULT_RESULTS,
    snippet_limit: int = 500,
    total_budget: Optional[float] = None,
) -> SearchOutcome:
    """联网检索（追问 / 深度研究共用）：Ollama → Tavily → Firecrawl → DDGS。

    前三级未配 Key / 被管理页停用则跳过（原因记入 error 汇总）；任何一级成功即返回。
    **整条链共享 `total_budget` 秒**（None = 取管理页配置，<=0 关闭）。

    ★ 公平切片（2026-10-23）：每级可用超时 = min(自身默认, 剩余预算 ÷ 剩余级数)。
      修复前的实测故障：Ollama 卡满 20s 吃掉 25s 预算的 80%，Tavily 只剩 5s 也超时，
      Firecrawl 与 DDGS 一次都没发出去就被判「未尝试（预算已用尽）」——用户看到
      "联网失败"，实际整条链只试了一级半。切分后一级卡住不影响后面各级的机会。
    每个 HTTP 后端额外用 `asyncio.wait_for` 把**整段墙钟**也卡在切片上（httpx 标量
    timeout 是各阶段各自的上限，只传 timeout= 拦不住），与 DDGS 那条同一姿势。
    无论成功失败都返回 SearchOutcome；失败原因写在 `error`（绝不静默返回空）。
    """
    query = (query or "").strip()
    if not query:
        return SearchOutcome(error="搜索关键词为空")
    if len(query) > MAX_QUERY_CHARS:
        logger.warning(
            f"[web_search] 检索词过长（{len(query)} 字），截断到 {MAX_QUERY_CHARS} 字"
            f"——超长 query 会被后端拒绝或触发限流")
        query = query[:MAX_QUERY_CHARS]

    started = time.monotonic()
    budget = effective_budget() if total_budget is None else float(total_budget)
    deadline = started + budget if budget and budget > 0 else None
    errors: List[str] = []

    # ---- 参与本轮的后端（启用 + 已配置）——公平切片的分母 ----
    active: List[_HttpProvider] = []
    for provider in _HTTP_PROVIDERS:
        key = provider.name.lower()
        if not provider_enabled(key):
            errors.append(f"{provider.name}：已停用（联网检索管理页）")
            continue
        configured = globals()[provider.configured_name]
        if not configured():
            if provider.missing_note:
                errors.append(provider.missing_note)
            continue
        active.append(provider)

    ddgs_on = provider_enabled("ddgs")
    ddgs_ok = ddgs_on and ddgs_available()
    # 公平切片的分母只算 HTTP 三级：DDGS 走独立的兜底预留（DDGS_RESERVE）。
    # 把它算进分母会让前三级各少拿 1/4，而它自己那份（6.25s）又远不够 13s+。
    levels_total = len(active)

    def _budget_block(name: str) -> bool:
        """剩余预算不足以再启动一级 → 记原因并返回 True（调用方跳过该级）"""
        if deadline is None:
            return False
        remaining = deadline - time.monotonic()
        if remaining >= SEARCH_MIN_SLICE:
            return False
        errors.append(
            f"{name}：未尝试（联网检索总预算 {_fmt_sec(budget)}s 已用尽，"
            f"剩余 {max(remaining, 0):.1f}s）"
        )
        return True

    def _budget_slice(default_timeout: float, remaining_levels: int) -> "tuple[float, bool]":
        """本级可用超时 = min(自身默认, 剩余预算 ÷ 剩余级数, 剩余预算)。

        第二个返回值表示是否被预算压过（用于失败文案「受联网检索总预算限制」）。
        除数保证公平：一级吃不满全部剩余时间，后面各级都留着一份机会。
        """
        if deadline is None:
            return default_timeout, False
        remaining = max(deadline - time.monotonic(), 0.0)
        fair = remaining / max(remaining_levels, 1)
        cap = min(default_timeout, max(fair, SEARCH_MIN_SLICE), remaining)
        return cap, cap < default_timeout - 1e-9

    # ---- 1~3) Ollama → Tavily → Firecrawl ----
    for index, provider in enumerate(active):
        key = provider.name.lower()
        default_timeout = provider_timeout(key, provider.timeout)
        if _budget_block(provider.name):
            continue
        timeout, sliced = _budget_slice(default_timeout, levels_total - index)
        search = globals()[provider.search_name]
        try:
            # ★ 外层再套一层 asyncio.wait_for（2026-10-13）：httpx 的标量 timeout 是
            #   connect/read/write/pool **各自**的上限，一级实际能跑到 ~2× 切片，
            #   于是"共享总预算"名存实亡（最坏又回到 ~90s），超支后
            #   remaining < SEARCH_MIN_SLICE 还会把**免 Key 的 DDGS 兜底**判成"未尝试"
            #   白白丢掉。wait_for 卡的是整段墙钟，与下面 DDGS 那条同一姿势。
            #   ★ search 仍按模块内名字运行时解析（globals()），保住 monkeypatch 打桩。
            results = await asyncio.wait_for(
                search(
                    query, max_results=max_results, snippet_limit=snippet_limit, timeout=timeout,
                ),
                timeout=timeout,
            )
        except asyncio.TimeoutError:
            # 文案沿用 fail_label 前缀 + 预算说明，保持与"后端自己报错"同一形态可读
            msg = (f"{provider.fail_label}（超时 {_fmt_sec(timeout)}s"
                   + ("，受联网检索总预算限制" if sliced else "") + "）")
            errors.append(msg)
            logger.warning(f"[web_search] {msg}")
        except SearchUnavailable as exc:
            errors.append(str(exc))
        except Exception as exc:
            msg = _short_error(exc)
            errors.append(f"{provider.fail_label}（{msg}）" + ("；受联网检索总预算限制" if sliced else ""))
            logger.warning(f"[web_search] {provider.name} 失败: {msg}")
        else:
            if results:
                logger.info(f"[web_search] {provider.name} 返回 {len(results)} 条来源")
                outcome = SearchOutcome(
                    sources=results, text=fmt_sources(results), provider=key,
                )
                _record_recent(query, outcome, time.monotonic() - started)
                return outcome
            errors.append(provider.zero_label)

    # ---- 4) DDGS 兜底（不参与公平切片，见 DDGS_RESERVE） ----
    if ddgs_ok:
        remaining = max(deadline - time.monotonic(), 0.0) if deadline else DDGS_TOTAL_TIMEOUT
        timeout = min(DDGS_TOTAL_TIMEOUT, max(remaining, DDGS_RESERVE))
        sliced = deadline is not None and remaining < DDGS_RESERVE
        try:
            # ddgs_search 内部自带 DDGS_TOTAL_TIMEOUT；这里再套一层是为了让**总预算 + 预留**说了算
            results = await asyncio.wait_for(
                ddgs_search(query, max_results=max_results), timeout=timeout,
            )
        except asyncio.TimeoutError:
            errors.append(
                f"DuckDuckGo 兜底超时（{_fmt_sec(timeout)}s"
                + ("，已用掉兜底预留" if sliced else "")
                + "）；若本机需代理，请在 config.py 设 PROXY 或设置 HTTPS_PROXY 环境变量"
            )
        except Exception as exc:
            msg = _short_error(exc)
            errors.append(f"DuckDuckGo 兜底失败（{msg}）")
            logger.warning(f"[web_search] DDGS 兜底失败: {msg}")
        else:
            if results:
                logger.info(f"[web_search] DDGS 兜底返回 {len(results)} 条来源")
                outcome = SearchOutcome(
                    sources=results, text=fmt_sources(results), provider="ddgs",
                )
                _record_recent(query, outcome, time.monotonic() - started)
                return outcome
            errors.append("DuckDuckGo 返回 0 条结果")
    elif not ddgs_on:
        errors.append("DuckDuckGo 兜底：已停用（联网检索管理页）")
    else:
        errors.append("DuckDuckGo 兜底不可用（未安装 ddgs 包）")

    error = "；".join(errors)
    logger.warning(f"[web_search] 联网检索失败: query={query!r}, 原因={error}")
    outcome = SearchOutcome(error=error)
    _record_recent(query, outcome, time.monotonic() - started)
    return outcome


# ★ 2026-10-08 删除 search_web() 与 format_search_context()：
#   唯一调用者是已删除的 routers/search.py（/api/search，前端零调用的死端点），
#   且 search_web() 失败静默返回空列表——正是上一轮点名的「死按钮风险面」。
#   现存调用方（追问 / 深度研究）一律直接用 web_search_collect()，失败原因可行动。


def describe_search_backends() -> Dict[str, Optional[str]]:
    """当前可用的搜索后端（供健康检查/排障读取；按链路优先级排列）。

    「可用」= 管理页已启用 + 配了 Key（ddgs 为已启用 + 包已安装）。
    """
    return {
        "ollama": "configured" if provider_enabled("ollama") and ollama_configured() else None,
        "tavily": "configured" if provider_enabled("tavily") and tavily_configured() else None,
        "firecrawl": "configured" if provider_enabled("firecrawl") and firecrawl_configured() else None,
        "ddgs": "available" if provider_enabled("ddgs") and ddgs_available() else None,
        "proxy": resolve_search_proxy() or None,
    }


def runtime_snapshot() -> Dict[str, Any]:
    """管理页配置快照（GET /api/web-search/config 的唯一数据源）。

    只出脱敏信息：**Key 明文绝不出这个函数**，`key_masked` 由路由层拼。
    """
    providers = []
    for provider in _HTTP_PROVIDERS:
        key = provider.name.lower()
        providers.append({
            "key": key,
            "name": provider.name,
            "enabled": provider_enabled(key),
            "configured": bool(globals()[provider.configured_name]()),
            "key_source": key_source(key),
            "timeout": provider_timeout(key, provider.timeout),
            "default_timeout": provider.timeout,
        })
    return {
        "providers": providers,
        "ddgs": {
            "enabled": provider_enabled("ddgs"),
            "available": ddgs_available(),
        },
        "total_budget": effective_budget(),
        "default_total_budget": SEARCH_TOTAL_BUDGET,
        "min_slice": SEARCH_MIN_SLICE,
        # 兜底预留：只在 HTTP 三级全失败时才用，管理页「最坏等待」要如实加上它
        "ddgs_reserve": DDGS_RESERVE,
        "ddgs_total_timeout": DDGS_TOTAL_TIMEOUT,
        "proxy": resolve_search_proxy() or "",
        "recent": recent_searches(),
    }
