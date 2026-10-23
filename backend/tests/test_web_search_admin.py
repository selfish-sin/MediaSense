"""联网检索管理端点（routers/web_search_admin.py，2026-10-23）

守的契约：
- Key 明文**绝不出接口**（只回脱敏串 + 来源）；含 `****` 的输入不回写覆盖真 Key
- 校验全部通过才落库（非法超时/预算 → 400 且一个字段都没写）
- 自检端点把后端真实失败原因原样透出（不是一句"测试失败"）
"""
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from db import search_repo
from services import web_search


@pytest.fixture(autouse=True)
def _clean_config(monkeypatch):
    """屏蔽本机 config.py / 环境变量里的真实 Key，保证断言不依赖开发机配置"""
    for name in ("OLLAMA_SEARCH_API_KEY", "TAVILY_API_KEY", "FIRECRAWL_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    for attr in ("OLLAMA_SEARCH_API_KEY", "TAVILY_API_KEY", "FIRECRAWL_API_KEY"):
        monkeypatch.setattr(f"config.{attr}", "", raising=False)
    monkeypatch.setattr(web_search, "ddgs_available", lambda: False)
    # 最近检索是模块级环形缓冲（进程内共享），不清理会让上个用例的记录漏进本用例
    web_search._recent.clear()


@pytest.fixture
def store(monkeypatch):
    """内存版 search_repo：与 session 级临时库隔离，避免用例间互相污染"""
    data = {}
    monkeypatch.setattr(search_repo, "get_all", lambda: dict(data))
    monkeypatch.setattr(search_repo, "get_value", lambda suffix: data.get(suffix, ""))
    monkeypatch.setattr(
        search_repo, "set_value", lambda suffix, value: data.__setitem__(suffix, value) or True)
    monkeypatch.setattr(
        search_repo, "delete_value", lambda suffix: data.pop(suffix, None) is not None or True)
    return data


@pytest.fixture
def client():
    app = FastAPI()
    from routers.web_search_admin import router
    app.include_router(router, prefix="/api/web-search")
    return TestClient(app, client=("127.0.0.1", 50000))


class TestConfigRead:
    def test_key_never_leaks_in_plaintext(self, client, store, monkeypatch):
        monkeypatch.setattr("config.OLLAMA_SEARCH_API_KEY", "ollama-super-secret-key-123456")
        body = client.get("/api/web-search/config").json()
        dumped = json.dumps(body, ensure_ascii=False)

        assert "ollama-super-secret-key-123456" not in dumped
        ollama = next(p for p in body["providers"] if p["key"] == "ollama")
        assert ollama["has_key"] is True
        assert ollama["configured"] is True
        assert ollama["key_source"] == "config"
        assert "****" in ollama["key_masked"]

    def test_reports_chain_and_defaults(self, client, store):
        body = client.get("/api/web-search/config").json()

        assert [p["key"] for p in body["providers"]] == ["ollama", "tavily", "firecrawl"]
        assert body["ddgs"]["available"] is False
        assert body["chain"] == []          # 没有任何 Key/兜底 → 链路为空
        assert body["total_budget"] == web_search.SEARCH_TOTAL_BUDGET
        assert body["default_total_budget"] == web_search.SEARCH_TOTAL_BUDGET
        assert body["recent"] == []
        # 代理状态随配置一起返回（具体值取决于本机环境，只校验形状）
        assert set(body["proxy_status"]) == {"configured", "reachable", "detail"}


class TestConfigWrite:
    def test_save_key_enable_timeout_and_budget(self, client, store):
        resp = client.put("/api/web-search/config", json={
            "providers": {
                "tavily": {"api_key": "tvly-new-key", "enabled": True, "timeout": 8},
            },
            "total_budget": 40,
            "ddgs_enabled": False,
        })
        assert resp.status_code == 200
        body = resp.json()

        assert store["api_key.tavily"] == "tvly-new-key"
        assert store["timeout.tavily"] == "8"
        assert store["enabled.tavily"] == "1"
        assert store["total_budget"] == "40"
        assert store["enabled.ddgs"] == "0"

        tavily = next(p for p in body["providers"] if p["key"] == "tavily")
        assert tavily["has_key"] is True and tavily["key_source"] == "db"
        # 保存后回的是真值（脱敏），不回明文
        assert "tvly-new-key" not in json.dumps(body)
        assert body["chain"] == ["tavily"]
        assert body["ddgs"]["enabled"] is False
        assert body["total_budget"] == 40

    def test_masked_key_is_not_written_back(self, client, store):
        """前端把 `abcd****wxyz` 原样提交时必须视为「不修改」——否则真 Key 被覆盖成脱敏串"""
        store["api_key.tavily"] = "tvly-real-secret"
        resp = client.put("/api/web-search/config", json={
            "providers": {"tavily": {"api_key": "tvly****cret", "timeout": 7}},
        })
        assert resp.status_code == 200
        assert store["api_key.tavily"] == "tvly-real-secret"
        assert store["timeout.tavily"] == "7"      # 同一请求里的其它字段照常生效

    def test_clear_key_falls_back_to_env(self, client, store, monkeypatch):
        store["api_key.ollama"] = "db-key"
        monkeypatch.setenv("OLLAMA_SEARCH_API_KEY", "env-key")
        resp = client.put("/api/web-search/config", json={
            "providers": {"ollama": {"clear_key": True}},
        })
        assert resp.status_code == 200
        assert "api_key.ollama" not in store
        ollama = next(p for p in resp.json()["providers"] if p["key"] == "ollama")
        assert ollama["key_source"] == "env"

    @pytest.mark.parametrize("payload,needle", [
        ({"providers": {"tavily": {"timeout": 0.5}}}, "超时"),
        ({"providers": {"tavily": {"timeout": 999}}}, "超时"),
        ({"total_budget": 1}, "总预算"),
        ({"total_budget": 9999}, "总预算"),
        ({"providers": {"bing": {"enabled": True}}}, "未知搜索后端"),
    ])
    def test_invalid_values_rejected_without_partial_write(self, client, store, payload, needle):
        resp = client.put("/api/web-search/config", json=payload)

        assert resp.status_code == 400
        assert needle in resp.json()["detail"]
        assert store == {}          # 校验失败 → 一个字段都没写（不是"边校验边写入"）

    def test_empty_update_is_rejected(self, client, store):
        resp = client.put("/api/web-search/config", json={})
        assert resp.status_code == 400
        assert "没有需要保存的改动" in resp.json()["detail"]


class TestSelfCheck:
    def test_chain_failure_reason_is_passed_through(self, client, store, monkeypatch):
        async def _fail(query, **kw):
            return web_search.SearchOutcome(error="Ollama 联网搜索失败（超时 6.3s）；Tavily：未尝试")

        monkeypatch.setattr(web_search, "web_search_collect", _fail)
        resp = client.post("/api/web-search/test", json={"query": "黑格尔 艺术哲学"})
        body = resp.json()

        assert body["ok"] is False
        assert body["mode"] == "chain"
        assert "Ollama 联网搜索失败" in body["error"]
        assert "Tavily：未尝试" in body["error"]

    def test_chain_success_returns_sources(self, client, store, monkeypatch):
        async def _ok(query, **kw):
            return web_search.SearchOutcome(
                sources=[{"title": "来源1", "url": "https://a.com", "snippet": "s"}],
                text="[1] 来源1", provider="tavily",
            )

        monkeypatch.setattr(web_search, "web_search_collect", _ok)
        body = client.post("/api/web-search/test", json={"query": "q"}).json()

        assert body["ok"] is True
        assert body["provider"] == "tavily"
        assert body["sources"][0]["title"] == "来源1"

    def test_single_provider_without_key_says_what_to_do(self, client, store):
        body = client.post("/api/web-search/test",
                           json={"query": "q", "provider": "tavily"}).json()
        assert body["ok"] is False
        assert body["mode"] == "single"
        assert "未配置 tavily 的 Key" in body["error"]

    def test_single_provider_disabled_is_explained(self, client, store):
        store["enabled.firecrawl"] = "0"
        store["api_key.firecrawl"] = "fc-x"
        body = client.post("/api/web-search/test",
                           json={"query": "q", "provider": "firecrawl"}).json()
        assert body["ok"] is False
        assert "已在管理页停用" in body["error"]

    def test_empty_query_rejected(self, client, store):
        resp = client.post("/api/web-search/test", json={"query": "   "})
        assert resp.status_code == 400
        assert "不能为空" in resp.json()["detail"]

    def test_unknown_provider_rejected(self, client, store):
        resp = client.post("/api/web-search/test", json={"query": "q", "provider": "bing"})
        assert resp.status_code == 400
        assert "未知搜索后端" in resp.json()["detail"]
