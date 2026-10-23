"""联网检索主动自检测试（2026-10-23）

守的是「不等遇到才发现」的那几类坑——每一条都是真实会发生、且现象与根因脱节的：

1. **Key 带空白/引号**：从 .env 或 config.py 复制来的 Key 常带尾随空格或整段引号，
   塞进 `Authorization` 头会让 httpx 抛 `Illegal header value`；用户只看到"联网失败"，
   完全想不到是一个空格。
2. **超时上下限两处各写一套**：服务层曾允许 1~120，路由只允许 3~120。DB 里若有 1.5，
   运行时会真用 1.5s（每级必失败），页面却保存不进去——口径必须唯一。
3. **连接失败文案不动脑**：代理没启动时三个后端同时报 `All connection attempts failed`，
   文案里没有一个「代理」字样，用户会误判成 Key 失效。
4. **超长 query**：误把整篇文章粘进追问，后端 400 甚至限流。
5. **代理可达性**：进页面就该看到，而不是点完自检才拼出结论。
"""
import socket

import httpx
import pytest

from db import search_repo
from routers import web_search_admin
from services import web_search


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    """屏蔽本机真实 Key / 代理，保证每个用例的第三层兜底是空的"""
    for name in ("OLLAMA_SEARCH_API_KEY", "TAVILY_API_KEY", "FIRECRAWL_API_KEY",
                 "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        monkeypatch.delenv(name, raising=False)
    for attr in ("OLLAMA_SEARCH_API_KEY", "TAVILY_API_KEY", "FIRECRAWL_API_KEY", "PROXY"):
        monkeypatch.setattr(f"config.{attr}", "", raising=False)


@pytest.fixture
def store(monkeypatch):
    """内存版 search_repo（只读足够：本文件的用例不改配置，只验证解析行为）"""
    data = {}
    monkeypatch.setattr(search_repo, "get_all", lambda: dict(data))
    monkeypatch.setattr(search_repo, "get_value", lambda suffix: data.get(suffix, ""))
    return data


class TestKeyCleaning:
    """Key 清洗：三处来源（DB/env/config）必须同一口径"""

    def test_env_key_with_trailing_space_is_cleaned(self, monkeypatch, store):
        monkeypatch.setenv("TAVILY_API_KEY", "  tvly-abc123\n")
        assert web_search.resolve_key("tavily") == "tvly-abc123"

    def test_quoted_key_in_config_is_unwrapped(self, monkeypatch, store):
        """`.env` 写成 TAVILY_API_KEY="tvly-…" 时，引号会被带进值里"""
        monkeypatch.setattr("config.OLLAMA_SEARCH_API_KEY", '"327f-abc"', raising=False)
        assert web_search.resolve_key("ollama") == "327f-abc"

    def test_whitespace_only_env_is_not_a_key(self, monkeypatch, store):
        """★ 不能出现「来源显示 env、实际发出去的是空 Key」"""
        monkeypatch.setenv("TAVILY_API_KEY", "   ")
        assert web_search.resolve_key("tavily") == ""
        assert web_search.key_source("tavily") == ""

    def test_db_key_also_cleaned(self, store):
        store["api_key.firecrawl"] = "  fc-xyz  "
        assert web_search.resolve_key("firecrawl") == "fc-xyz"

    def test_db_key_wins_over_env(self, store, monkeypatch):
        store["api_key.tavily"] = "tvly-db"
        monkeypatch.setenv("TAVILY_API_KEY", "tvly-env")
        assert web_search.resolve_key("tavily") == "tvly-db"
        assert web_search.key_source("tavily") == "db"


class TestTimeoutBounds:
    """运行时降级与页面校验必须同一套上下限"""

    def test_runtime_rejects_below_page_minimum(self, store):
        """DB 里有 1.5s（页面存不进去）时，运行时应回落默认，而不是真用 1.5s 必失败"""
        store["timeout.tavily"] = "1.5"
        assert web_search.provider_timeout("tavily", 20.0) == 20.0

    def test_accepts_lower_bound(self, store):
        store["timeout.tavily"] = "3"
        assert web_search.provider_timeout("tavily", 20.0) == 3.0

    def test_router_limits_are_shared_with_service(self):
        assert web_search_admin._TIMEOUT_MIN == web_search.TIMEOUT_MIN
        assert web_search_admin._TIMEOUT_MAX == web_search.TIMEOUT_MAX

    def test_garbage_falls_back(self, store):
        store["timeout.ollama"] = "abc"
        assert web_search.provider_timeout("ollama", 20.0) == 20.0


class TestConnectionHint:
    """连接类失败必须点名代理，否则会被读成 Key 失效"""

    def test_proxy_configured_points_at_address(self, monkeypatch, store):
        monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:7897")
        msg = web_search._short_error(httpx.ConnectError("All connection attempts failed"))
        assert "7897" in msg
        assert "代理" in msg

    def test_no_proxy_suggests_setting_one(self, store):
        msg = web_search._short_error(httpx.ConnectError("boom"))
        assert "代理" in msg

    def test_timeout_also_hinted(self, store):
        """httpx 的 ReadTimeout 属于 TimeoutException，代理卡住时常表现成它"""
        msg = web_search._short_error(httpx.ReadTimeout("timed out"))
        assert "代理" in msg

    def test_non_connection_error_has_no_proxy_noise(self, store):
        msg = web_search._short_error(ValueError("bad json"))
        assert "代理" not in msg


class TestQueryLength:
    """超长 query 在后端会 400/限流，截断在本地比整条链失败好"""

    @pytest.mark.asyncio
    async def test_overlong_query_truncated_before_backend(self, monkeypatch, store):
        seen = {}

        async def _fake(query, **kw):
            seen["query"] = query
            return [{"title": "t", "url": "u", "snippet": "s", "media": "", "date": ""}]

        monkeypatch.setattr(web_search, "ollama_search", _fake)
        monkeypatch.setattr(web_search, "ollama_configured", lambda: True)
        monkeypatch.setattr(web_search, "ddgs_available", lambda: False)

        outcome = await web_search.web_search_collect("字" * 5000, total_budget=5)

        assert outcome.ok is True
        assert len(seen["query"]) == web_search.MAX_QUERY_CHARS

    @pytest.mark.asyncio
    async def test_short_query_untouched(self, monkeypatch, store):
        seen = {}

        async def _fake(query, **kw):
            seen["query"] = query
            return [{"title": "t", "url": "u", "snippet": "s", "media": "", "date": ""}]

        monkeypatch.setattr(web_search, "ollama_search", _fake)
        monkeypatch.setattr(web_search, "ollama_configured", lambda: True)
        monkeypatch.setattr(web_search, "ddgs_available", lambda: False)

        await web_search.web_search_collect("黑格尔 艺术哲学", total_budget=5)
        assert seen["query"] == "黑格尔 艺术哲学"


class TestProxyStatus:
    """页面第一屏的代理状态：配置了却没起来，必须一眼可见"""

    def test_unconfigured_means_direct(self):
        status = web_search_admin._proxy_status("")
        assert status == {"configured": False, "reachable": None, "detail": "未配置代理（直连）"}

    def test_unreachable_explains_consequence(self):
        status = web_search_admin._proxy_status("http://127.0.0.1:1")   # 1 号端口必然拒绝
        assert status["configured"] is True
        assert status["reachable"] is False
        assert "所有搜索后端都会失败" in status["detail"]

    def test_reachable_when_port_listening(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        try:
            status = web_search_admin._proxy_status(f"http://127.0.0.1:{port}")
            assert status["reachable"] is True
            assert str(port) in status["detail"]
        finally:
            srv.close()

    def test_unparseable_address_is_reported(self):
        status = web_search_admin._proxy_status("http://")
        assert status["reachable"] is False
        assert "无法解析" in status["detail"] or "连不上" in status["detail"]
