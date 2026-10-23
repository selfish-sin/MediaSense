"""联网检索的**时间预算**契约（services/web_search.py，2026-10-08 新增）。

背景：四级串行 await（Ollama 20s → Tavily 20s → Firecrawl 25s → DDGS 25s）各自吃满超时时，
用户要在「正在联网检索…」里干等最坏 ~90s。现在整条链共享 SEARCH_TOTAL_BUDGET 秒：
每级只拿「剩余时间」，剩余不足 SEARCH_MIN_SLICE 就不再启动下一级，并如实写进 error。

本文件不触网：所有 provider 用替身，只观察「被传了多长时间」「有没有被跳过」。
"""
import asyncio
import time

import pytest

from services import web_search


def _rows(title="结果"):
    return [{"title": title, "url": "https://x.com", "snippet": "s", "media": "t", "date": ""}]


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    """屏蔽本机真实 Key（config.py 已写入 Tavily/Firecrawl）与 ddgs，避免用例误触网"""
    for name in ("OLLAMA_SEARCH_API_KEY", "TAVILY_API_KEY", "FIRECRAWL_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("config.OLLAMA_SEARCH_API_KEY", "", raising=False)
    monkeypatch.setattr("config.TAVILY_API_KEY", "", raising=False)
    monkeypatch.setattr("config.FIRECRAWL_API_KEY", "", raising=False)
    monkeypatch.setattr(web_search, "ddgs_available", lambda: False)


@pytest.fixture
def tiny_slice(monkeypatch):
    """把「最小可用切片」压小：这样预算用例不用真等 3s 就能走到跳过分支"""
    monkeypatch.setattr(web_search, "SEARCH_MIN_SLICE", 0.02)


class TestSearchTotalBudget:
    @pytest.mark.asyncio
    async def test_remaining_budget_caps_provider_timeout(self, monkeypatch, tiny_slice):
        """★ 核心：给某一级的超时必须是「剩余预算」而不是它自己的默认超时"""
        monkeypatch.setattr(web_search, "ollama_configured", lambda: True)
        seen = {}

        async def _ok(query, **kw):
            seen["timeout"] = kw.get("timeout")
            return _rows()

        monkeypatch.setattr(web_search, "ollama_search", _ok)

        outcome = await web_search.web_search_collect("q", total_budget=1.0)

        assert outcome.ok is True and outcome.provider == "ollama"
        assert outcome.error == ""
        assert seen["timeout"] is not None
        assert seen["timeout"] < web_search.OLLAMA_TIMEOUT     # 被预算压过
        assert seen["timeout"] <= 1.0

    @pytest.mark.asyncio
    async def test_budget_disabled_keeps_provider_default(self, monkeypatch):
        """total_budget<=0 = 关闭预算：逐级回到各自的默认超时（旧行为，可回退）"""
        monkeypatch.setattr(web_search, "ollama_configured", lambda: True)
        seen = {}

        async def _ok(query, **kw):
            seen["timeout"] = kw.get("timeout")
            return _rows()

        monkeypatch.setattr(web_search, "ollama_search", _ok)

        await web_search.web_search_collect("q", total_budget=0)

        assert seen["timeout"] == web_search.OLLAMA_TIMEOUT

    @pytest.mark.asyncio
    async def test_sliced_failure_says_budget_limited_it(self, monkeypatch, tiny_slice):
        """被预算压过超时的失败，要能看出「是预算掐的」而不是后端本身就慢"""
        monkeypatch.setattr(web_search, "ollama_configured", lambda: True)
        monkeypatch.setattr(web_search, "tavily_configured", lambda: True)
        calls = []

        async def _timeout_like_real(query, **kw):
            await asyncio.sleep(kw.get("timeout", 0))    # 真实后端会在自己的超时上断掉
            raise web_search.SearchError("请求超时（模拟）")

        async def _tavily_fails(query, **kw):
            calls.append(kw.get("timeout"))
            raise web_search.SearchError("Tavily 也超时（模拟）")

        monkeypatch.setattr(web_search, "ollama_search", _timeout_like_real)
        monkeypatch.setattr(web_search, "tavily_search", _tavily_fails)

        outcome = await web_search.web_search_collect("q", total_budget=0.15)

        assert outcome.ok is False
        assert "Ollama 联网搜索失败" in outcome.error
        assert "受联网检索总预算限制" in outcome.error
        # ★ 公平切片后 Tavily 仍会被真实尝试（修复前它会被判「预算已吃满」而跳过）
        assert calls, "Tavily 必须被尝试：一级失败不代表整条链没时间了"

    @pytest.mark.asyncio
    async def test_slow_first_level_does_not_starve_later_levels(self, monkeypatch, tiny_slice):
        """★ 2026-10-23 回归锚点（真实故障复现）：Ollama 卡满自己的切片后，
        Tavily 仍必须被真正调用并成功。

        修复前实测（日志 2026-10-23 11:41）：Ollama 吃满 20s / 25s 预算，Tavily 只剩
        5s 也超时，Firecrawl 与 DDGS 直接「未尝试」——用户看到"联网失败"，其实整条链
        只试了一级半，配了 Key 的两个后端一次都没发出去。
        """
        monkeypatch.setattr(web_search, "ollama_configured", lambda: True)
        monkeypatch.setattr(web_search, "tavily_configured", lambda: True)
        monkeypatch.setattr(web_search, "ddgs_available", lambda: False)
        seen = {}

        async def _hang(query, **kw):
            await asyncio.sleep(kw.get("timeout", 0) + 1)   # 第一级卡死（超出自己的切片）
            raise web_search.SearchError("不该走到这里")

        async def _tavily_ok(query, **kw):
            seen["timeout"] = kw.get("timeout")
            return _rows("Tavily 结果")

        monkeypatch.setattr(web_search, "ollama_search", _hang)
        monkeypatch.setattr(web_search, "tavily_search", _tavily_ok)

        started = time.monotonic()
        outcome = await web_search.web_search_collect("q", total_budget=1.0)
        elapsed = time.monotonic() - started

        assert outcome.ok is True and outcome.provider == "tavily"
        assert outcome.sources[0]["title"] == "Tavily 结果"
        # 两级均分 1s：第一级最多吃 0.5s，第二级还有约 0.5s 可跑
        assert seen["timeout"] >= 0.4
        assert elapsed < 1.2, f"整链超出总预算：{elapsed:.2f}s"

    @pytest.mark.asyncio
    async def test_every_level_gets_tried_when_budget_is_tight(self, monkeypatch, tiny_slice):
        """★ 反防：预算很紧时也不该「一级失败即全链放弃」——
        三级都失败时，error 要同时出现三级的失败原因（而不是「未尝试」）。"""
        monkeypatch.setattr(web_search, "ollama_configured", lambda: True)
        monkeypatch.setattr(web_search, "tavily_configured", lambda: True)
        monkeypatch.setattr(web_search, "ddgs_available", lambda: True)

        async def _timeout_like_real(query, **kw):
            await asyncio.sleep(kw.get("timeout", 0))
            raise web_search.SearchError("请求超时（模拟）")

        monkeypatch.setattr(web_search, "ollama_search", _timeout_like_real)
        monkeypatch.setattr(web_search, "tavily_search", _timeout_like_real)
        monkeypatch.setattr(web_search, "ddgs_search", _timeout_like_real)

        started = time.monotonic()
        outcome = await web_search.web_search_collect("q", total_budget=0.3)
        elapsed = time.monotonic() - started

        assert outcome.ok is False
        assert elapsed < web_search.OLLAMA_TIMEOUT        # 不等于第一级的默认 20s
        assert "Ollama 联网搜索失败" in outcome.error
        assert "Tavily 搜索失败" in outcome.error
        assert "DuckDuckGo 兜底" in outcome.error

    @pytest.mark.asyncio
    async def test_budget_too_small_skips_remaining_levels(self, monkeypatch, tiny_slice):
        """预算真的不够时仍然要停：剩余 < 最小切片 → 记「哪级没试、为什么」

        ★ 2026-10-23 起兜底不再受这条约束（DDGS_RESERVE）：它只在前面全失败时才跑，
        掐掉它等于「配了兜底却永远用不上」，所以断言里它仍然会被尝试。
        """
        monkeypatch.setattr(web_search, "ollama_configured", lambda: True)
        monkeypatch.setattr(web_search, "tavily_configured", lambda: True)
        monkeypatch.setattr(web_search, "ddgs_available", lambda: True)

        async def _timeout_like_real(query, **kw):
            await asyncio.sleep(kw.get("timeout", 0))
            raise web_search.SearchError("请求超时（模拟）")

        monkeypatch.setattr(web_search, "ollama_search", _timeout_like_real)
        monkeypatch.setattr(web_search, "tavily_search", _timeout_like_real)
        monkeypatch.setattr(web_search, "ddgs_search", _timeout_like_real)

        outcome = await web_search.web_search_collect("q", total_budget=0.01)

        assert outcome.ok is False
        assert "Ollama：未尝试（联网检索总预算" in outcome.error
        assert "Tavily：未尝试（联网检索总预算" in outcome.error
        # 兜底例外：不受总预算掐断
        assert "DuckDuckGo 兜底" in outcome.error
        assert "未尝试" not in outcome.error.split("DuckDuckGo 兜底")[1]

    @pytest.mark.asyncio
    async def test_ddgs_fallback_runs_under_budget(self, monkeypatch, tiny_slice):
        """DDGS 兜底在预算内正常接棒（不被预算误杀）"""
        monkeypatch.setattr(web_search, "ddgs_available", lambda: True)

        async def _ok_ddgs(query, max_results=5):
            return _rows("DDG 结果")

        monkeypatch.setattr(web_search, "ddgs_search", _ok_ddgs)

        outcome = await web_search.web_search_collect("q", total_budget=2.0)

        assert outcome.ok is True and outcome.provider == "ddgs"
        assert outcome.sources[0]["title"] == "DDG 结果"

    @pytest.mark.asyncio
    async def test_ddgs_reserve_keeps_fallback_alive(self, monkeypatch, tiny_slice):
        """★ 2026-10-23：兜底不再被总预算掐断（DDGS_RESERVE）。

        实测依据：DDGS 单次 13.68s（内部多引擎轮询，2~26s 波动），按公平切片只能分到
        「25s ÷ 4 ≈ 6.25s」——「配了免 Key 兜底却永远来不及」。它只在前面三级**全部失败**
        时才跑，所以给一段独立预留，最坏总耗时 ≈ 总预算 + DDGS_RESERVE。
        """
        monkeypatch.setattr(web_search, "ddgs_available", lambda: True)

        async def _slow_ddgs(query, max_results=5):
            await asyncio.sleep(0.3)
            return _rows("兜底结果")

        monkeypatch.setattr(web_search, "ddgs_search", _slow_ddgs)

        started = time.monotonic()
        outcome = await web_search.web_search_collect("q", total_budget=0.2)
        elapsed = time.monotonic() - started

        assert outcome.ok is True and outcome.provider == "ddgs"
        assert outcome.sources[0]["title"] == "兜底结果"
        assert elapsed < 1.0          # 0.3s 的兜底没被 0.2s 的预算掐死
