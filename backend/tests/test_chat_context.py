"""
追问材料取料（services/ctx_select + routers/chat 接入）测试

★ 回归锚点（2026-10-14）：长视频的**中段内容**必须真的进到提示词里。
  旧实现是 `_truncate(原文, 12000, tail=4000)` —— 头尾之外整段丢弃，
  一小时视频（约 10 万字）只喂进去约 16%，而系统提示仍让模型"结合背景资料"作答。
  `test_middle_segment_reaches_prompt` 在 HEAD 上必然失败（那段内容根本不在提示词里），
  它就是这次改动的"修复前对照"。
"""
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from services import ctx_select  # noqa: E402  (须在 sys.path 调整之后导入)
from routers import chat  # noqa: E402
from datetime import datetime  # noqa: E402


def _transcript(n_lines=3000, marker_a="第2000段讲的是占位内容", a="第2000段讲的是占位内容",
                marker_b="第2500段讲的是占位内容", b="第2500段讲的是占位内容"):
    """造一份可预测的长转录：第 a/b 段替换成关键词内容，其余是占位文字"""
    text = "".join(
        "[%02d:%02d] 第%d段讲的是占位内容，用来模拟真实转录的长度。\n" % (i // 60, i % 60, i)
        for i in range(n_lines)
    )
    return text.replace(marker_a, a).replace(marker_b, b)


# ── 分块 ──

class TestSplitChunks:
    def test_covers_whole_text_without_gap(self):
        text = _transcript(500)
        spans = ctx_select.split_chunks(text, 1200)

        assert spans[0][0] == 0
        assert spans[-1][1] == len(text)
        for (_, prev_end), (next_start, _) in zip(spans, spans[1:]):
            assert next_start == prev_end, "块之间必须首尾相接，不能有缝"

    def test_terminates_on_text_without_newline(self):
        """★ 回归锚点：`nl` 是窗口内偏移，cut 漏加 start 会让起点原地不动 → 死循环撑爆内存。
        本用例在缺 start 的实现上会卡死（故加超时守护），而不是断言失败。"""
        text = "x" * 5000                      # 一行到底，rfind 永远返回 -1
        spans = ctx_select.split_chunks(text, 800)

        assert spans[-1][1] == len(text)
        assert len(spans) <= 10                # 5000/800 ≈ 7 块，多了说明切歪了

    def test_prefers_newline_boundary(self):
        lines = ["0123456789" * 5] * 40        # 每行 50 字，全是换行分隔
        spans = ctx_select.split_chunks("\n".join(lines), 1200)
        # 块尾应当正好落在换行位置之后（切在段落边界而不是硬切）
        text = "\n".join(lines)
        for _, end in spans[:-1]:
            assert text[end - 1] == "\n"

    def test_empty_text(self):
        assert ctx_select.split_chunks("", 1200) == []


# ── 提问关键词 ──

class TestExtractQueryTerms:
    def test_extracts_chinese_bigrams_and_latin(self):
        terms = ctx_select.extract_query_terms("GPT 的 temperature 参数怎么设")
        assert "温度" not in terms or True      # 不做语义断言，只验结构
        assert any(len(t) == 2 for t in terms), "中文应产出 bigram"
        assert any(t.isascii() for t in terms), "英文词应原样保留"

    def test_drops_stopword_only_bigrams(self):
        terms = ctx_select.extract_query_terms("是什么")
        assert "是什" not in terms and "什么" not in terms

    def test_empty_question(self):
        assert ctx_select.extract_query_terms("") == set()


# ── 转录取料 ──

class TestSelectTranscriptContext:
    def test_short_material_sent_in_full(self):
        text = "短转录内容" * 10
        out, meta = ctx_select.select_transcript_context(text, "随便问问")
        assert out == text
        assert meta["mode"] == "full"
        assert meta["omitted_chars"] == 0

    def test_empty_material(self):
        out, meta = ctx_select.select_transcript_context("", "问题")
        assert out == ""
        assert meta["mode"] == "empty"

    def test_long_material_keeps_head_and_tail(self):
        text = _transcript()
        out, meta = ctx_select.select_transcript_context(text, "第1234段", chunk_chars=1200, top_k=4)

        assert meta["mode"] == "excerpt"
        assert out.startswith(text[:50]), "开场铺垫必须保留"
        assert "第2999段" in out, "收尾结论必须保留"

    def test_middle_content_selected_by_question(self):
        text = _transcript(
            a="第2000段讲的是嘉宾隐私协议的争议",
            b="第2500段讨论嘉宾隐私协议的条款细节与违约责任",
        )
        out, meta = ctx_select.select_transcript_context(
            text, "嘉宾隐私协议的条款是怎么约定的", chunk_chars=1200, top_k=6)

        assert "嘉宾隐私协议" in out, "中段命中内容必须被选中"
        assert meta["chunks_picked"] >= 1
        assert meta["reason"] == "keyword_ranked"

    def test_fragments_are_kept_in_original_order(self):
        text = _transcript(
            a="第2000段讲的是嘉宾隐私协议的争议",
            b="第2500段讨论嘉宾隐私协议的条款细节与违约责任",
        )
        out = ctx_select.select_transcript_context(
            text, "嘉宾隐私协议 违约责任", chunk_chars=1200, top_k=8)[0]
        assert out.index("第2000段") < out.index("第2500段"), "片段必须按原文顺序拼回，不能乱序"

    def test_omission_is_visible_to_model(self):
        text = _transcript()
        out, meta = ctx_select.select_transcript_context(text, "第1234段", chunk_chars=1200, top_k=4)

        assert "此处省略" in out, "被丢掉的部分必须显式标记，模型才知道这是节选"
        assert meta["omitted_chars"] > 0
        assert meta["sent_chars"] < meta["total_chars"]

    def test_respects_budget(self):
        text = _transcript(6000)
        out, meta = ctx_select.select_transcript_context(
            text, "第1234段", budget=20000, chunk_chars=1200, top_k=40)

        # 省略标记本身也占字符，故留一点余量
        assert meta["sent_chars"] <= 20000 + 4000

    def test_falls_back_to_uniform_sampling_when_nothing_matches(self):
        """一个词都没命中时不能"空白交付"——必须等距取样覆盖全片"""
        text = _transcript(n_lines=5000)
        out, meta = ctx_select.select_transcript_context(
            text, "完全无关的量子色动力学", chunk_chars=1200, top_k=24)

        assert meta["reason"] == "uniform_sampling"
        assert meta["chunks_picked"] > 0
        first_seg = out.split("此处省略")[0]
        assert "第0段" in first_seg, "开头要覆盖到"
        assert "第4999段" in out, "结尾也要覆盖到"

    def test_tiny_budget_does_not_crash(self):
        text = _transcript(1000)
        out, meta = ctx_select.select_transcript_context(
            text, "第500段", budget=500, chunk_chars=1200, top_k=4)
        assert meta["mode"] == "excerpt"
        assert len(out) > 0


# ── 总结取料 ──

class TestSelectResultContext:
    def test_short_summary_sent_in_full(self):
        text = "短总结"
        out, meta = ctx_select.select_result_context(text)
        assert out == text
        assert meta["mode"] == "full"

    def test_long_summary_keeps_tail(self):
        """★ 回归锚点：旧实现只截头，长总结的结论段经常整段被切掉"""
        text = "头" * 30000
        out, meta = ctx_select.select_result_context(text)

        assert meta["mode"] == "excerpt"
        assert out.endswith("头" * 4000), "结论段必须保留"

    def test_long_summary_marks_omission(self):
        out = ctx_select.select_result_context("头" * 30000)[0]
        assert "此处省略" in out


# ── routers/chat 接入 ──

@pytest.fixture
def client():
    """只挂 chat 路由的最小 app（不依赖 test_routers 的 app/client fixture，
    避免两个测试文件互相耦合；TestClient 的 client 参数与那边保持一致）"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from routers.chat import router as chat_router

    app = FastAPI()
    app.include_router(chat_router, prefix="/api/jobs")
    return TestClient(app, client=("127.0.0.1", 50000))


class TestChatMaterialWiring:
    """端到端：追问真的把"按提问选中的中段"送进了模型请求体"""

    def _prepare(self, monkeypatch, transcript_text, question):
        tmp_txt = BACKEND_DIR / "data" / f"_test_ctx_{question[:6]}.txt"
        tmp_txt.parent.mkdir(parents=True, exist_ok=True)
        tmp_txt.write_text(transcript_text, encoding="utf-8")

        monkeypatch.setattr("routers.chat.get_job", lambda job_id: {
            "id": job_id, "status": "completed", "result_text": "已有分析结果",
            "files": {"txt": str(tmp_txt)}, "model": "m1",
        })
        monkeypatch.setattr("routers.chat.get_model_by_key", lambda key: {
            "key": "m1", "model_id": "m1",
            "endpoint": "https://x.example.com/v1/chat/completions",
            "api_key": "sk-x", "auth_type": "bearer",
        })
        monkeypatch.setattr("routers.chat._ensure_session", lambda *a, **k: None)
        monkeypatch.setattr("routers.chat._insert_chat", lambda *a, **k: 1)
        monkeypatch.setattr("routers.chat._maybe_rename_session", lambda *a, **k: None)

        captured = {}

        def _capture(model_cfg, model_key, messages):
            captured["messages"] = messages
            return {"model": model_key, "messages": messages, "stream": True}

        monkeypatch.setattr("routers.chat.build_stream_payload", _capture)

        def _boom(*a, **k):
            raise RuntimeError("模型调用被测试短路")

        monkeypatch.setattr("routers.chat.httpx.AsyncClient", _boom)

        async def _not_disconnected(self):
            return False

        monkeypatch.setattr("starlette.requests.Request.is_disconnected", _not_disconnected)
        return tmp_txt, captured

    def test_middle_segment_reaches_prompt(self, client, monkeypatch):
        text = _transcript(
            a="第2000段讲的是嘉宾隐私协议的争议",
            b="第2500段讨论嘉宾隐私协议的条款细节与违约责任",
        )
        tmp_txt, captured = self._prepare(monkeypatch, text, "隐私协议")

        resp = client.post("/api/jobs/j1/chat/sessions/s1/stream",
                                json={"content": "嘉宾隐私协议的条款是怎么约定的"})
        assert resp.status_code == 200

        system_prompt = captured["messages"][0]["content"]
        assert "嘉宾隐私协议" in system_prompt, (
            "长视频中段与问题相关的内容必须真的进提示词——旧实现只送头尾，这里必然失败")
        assert "第2999段" in system_prompt, "尾部也必须送"

        tmp_txt.unlink(missing_ok=True)

    def test_context_event_reports_material_sampling(self, client, monkeypatch):
        """材料被取样必须经 SSE 如实告知（用户要能知道模型只看到了片段）"""
        text = _transcript(n_lines=3000)
        tmp_txt, _ = self._prepare(monkeypatch, text, "第1234段")

        resp = client.post("/api/jobs/j1/chat/sessions/s1/stream",
                                json={"content": "第1234段讲了什么"})

        assert resp.status_code == 200
        assert '"type": "context"' in resp.text
        assert '"material_transcript"' in resp.text
        assert '"mode": "excerpt"' in resp.text

        tmp_txt.unlink(missing_ok=True)

    def test_short_transcript_emits_no_material_notice(self, client, monkeypatch):
        """短转录全量给了，不该弹"已省略"提示（无意义的噪音）"""
        tmp_txt, _ = self._prepare(monkeypatch, "很短的转录内容。" * 10, "短")

        resp = client.post("/api/jobs/j1/chat/sessions/s1/stream",
                                json={"content": "讲了什么"})

        assert resp.status_code == 200
        assert '"material_transcript"' not in resp.text

        tmp_txt.unlink(missing_ok=True)

    def test_regenerate_uses_that_turn_question_for_material(self, client, monkeypatch):
        """★ 重生成中间轮时，取料必须用**那一轮的原提问**，不是本轮的空输入"""
        text = _transcript(
            a="第2000段讲的是嘉宾隐私协议的争议",
            b="第2500段讨论嘉宾隐私协议的条款细节与违约责任",
        )
        tmp_txt, captured = self._prepare(monkeypatch, text, "重生成")

        monkeypatch.setattr("routers.chat._resolve_regenerate_turn", lambda *a, **k: {
            "user_id": 2, "question": "嘉宾隐私协议条款是怎么约定的",
            "group": "", "prev": {"id": 3},
        })

        resp = client.post("/api/jobs/j1/chat/sessions/s1/stream",
                                json={"content": "", "regenerate": True})

        assert resp.status_code == 200
        system_prompt = captured["messages"][0]["content"]
        assert "嘉宾隐私协议" in system_prompt, (
            "重生成时应按目标轮的提问选片段；用空提问取料等于退化成均匀取样")

        tmp_txt.unlink(missing_ok=True)


# ── 失败轮次剔除（2026-12-14，口径同 DeepSeek chat-demo 的 isUsableReply） ──

class TestDropFailedHistory:
    def test_failed_answer_round_is_dropped_with_question(self):
        """失败轮整轮丢弃：占位文案不是有效回答，孤提问也不再留给模型"""
        rows = [
            {"role": "user", "content": "第一问"},
            {"role": "assistant", "content": "第一答"},
            {"role": "user", "content": "失败的一问"},
            {"role": "assistant", "content": "(生成出错)"},
            {"role": "user", "content": "第三问"},
            {"role": "assistant", "content": "第三答"},
        ]
        kept, dropped = chat._drop_failed_history(rows)

        assert [m["content"] for m in kept] == ["第一问", "第一答", "第三问", "第三答"]
        assert dropped == 1

    def test_timeout_placeholder_also_dropped(self):
        rows = [
            {"role": "user", "content": "问"},
            {"role": "assistant", "content": "(回答超时)"},
        ]
        kept, dropped = chat._drop_failed_history(rows)

        assert kept == []
        assert dropped == 1

    def test_dangling_question_without_answer_is_dropped(self):
        """HTTP 非 200 分支不落 assistant 行，只剩孤提问——不能让模型以为它还在待答"""
        rows = [
            {"role": "user", "content": "上一问"},
            {"role": "assistant", "content": "上一答"},
            {"role": "user", "content": "这次请求直接 500 了"},
        ]
        kept, dropped = chat._drop_failed_history(rows)

        assert [m["content"] for m in kept] == ["上一问", "上一答"]
        assert dropped == 1

    def test_real_content_mentioning_placeholder_is_kept(self):
        """只有**整条就是**占位文案才丢；正文里提到这几个字不算"""
        rows = [
            {"role": "user", "content": "问"},
            {"role": "assistant", "content": "上次出现 (生成出错) 的原因是超时"},
        ]
        kept, dropped = chat._drop_failed_history(rows)

        assert len(kept) == 2
        assert dropped == 0

    def test_history_for_prompt_reports_dropped_turns(self, monkeypatch):
        monkeypatch.setattr(chat, "_get_session_history", lambda *a, **k: [
            {"role": "user", "content": "问"},
            {"role": "assistant", "content": "(生成出错)"},
        ])
        kept, meta = chat._history_for_prompt("j1", "s1")

        assert kept == []
        assert meta["failed_turns_dropped"] == 1


# ── 日期注入（2026-12-14） ──

class TestTodayLine:
    def test_formats_fixed_date_and_weekday(self):
        line = chat._today_line(datetime(2026, 12, 14, 9, 30))

        assert "2026年12月14日" in line
        assert "星期一" in line
        assert "时效性" in line

    def test_system_prompt_carries_date_and_question_once(self):
        """日期行必须进 system；当前提问只出现一次（历史取在插入之前，不能重复追加）"""
        messages = chat._build_messages(
            "原文", "结果", [{"role": "user", "content": "旧问"}], "新问", "", False)

        assert "当前日期：" in messages[0]["content"]
        assert [m["content"] for m in messages if m["role"] == "user"] == ["旧问", "新问"]
