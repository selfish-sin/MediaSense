"""
downloader 下载服务纯逻辑函数测试
"""
import asyncio
import io
import subprocess
import sys
import threading
import time
import pytest
from types import SimpleNamespace

from services import downloader
from services.downloader import (
    detect_platform,
    _format_srt_time,
    _format_mmss,
    _srt_to_txt,
    _write_subtitle_files,
    extract_youtube_subtitles,
    handle_subtitle_file,
    _extract_bilibili_subtitles_ytdlp,
    _fetch_subtitles_via_player_v2,
    _subtitle_head_text,
    _text_similarity,
    verify_subtitle_against_audio,
    _pick_zh_subtitle,
    _bili_headers,
    _ensure_buvid,
    _acquire_bilibili_subtitle,
    _dedupe_urls,
    _fetch_video_info_http,
    _is_subtitle_body_incomplete,
    _is_subtitle_ready,
    _min_expected_coverage,
    _normalize_subtitle_url,
    _parse_srt_time,
    _rank_subtitle_file,
    _refresh_subtitle_urls,
    _resolve_video_target,
    _srt_to_entries,
    _subtitle_body_stats,
    _subtitle_file_lan,
    _urls_for_lan,
    _validate_subtitle_body,
    extract_bilibili_subtitles,
    PLATFORM_CONFIG,
    reset_bili_risk_state,
    _subtitle_retry_delay,
    _BILI_SUBTITLE_RETRY_MAX,
    _BILI_RISK_STREAK_THRESHOLD,
    note_bili_risk_control,
    note_bili_api_success,
    bili_risk_snapshot,
    _wait_bili_risk_cooldown,
)


@pytest.fixture(autouse=True)
def _isolate_bili_risk_state():
    """风控冷却是进程级共享状态：每个用例前后复位，避免跨用例串味。"""
    reset_bili_risk_state()
    yield
    reset_bili_risk_state()


class TestDetectPlatform:
    def test_youtube_com(self):
        name, need_proxy = detect_platform("https://www.youtube.com/watch?v=abc")
        assert name == "YouTube"
        assert need_proxy is True

    def test_youtu_be(self):
        name, _ = detect_platform("https://youtu.be/abc123")
        assert name == "YouTube"

    def test_bilibili(self):
        name, need_proxy = detect_platform("https://www.bilibili.com/video/BVxxx")
        assert name == "哔哩哔哩"
        assert need_proxy is False

    def test_b23_tv(self):
        name, _ = detect_platform("https://b23.tv/abc")
        assert name == "哔哩哔哩"

    def test_twitter(self):
        name, _ = detect_platform("https://twitter.com/user/status/123")
        assert name == "Twitter/X"

    def test_x_com(self):
        name, _ = detect_platform("https://x.com/user/status/123")
        assert name == "Twitter/X"

    def test_unknown(self):
        name, need_proxy = detect_platform("https://example.com/video")
        assert name == "未知平台"
        assert need_proxy is True

    def test_invalid_url(self):
        name, _ = detect_platform("not a url")
        assert name == "未知平台"

    def test_subdomain(self):
        name, _ = detect_platform("https://sub.youtube.com/watch")
        assert name == "YouTube"

    def test_platform_config_coverage(self):
        for domain, cfg in PLATFORM_CONFIG.items():
            assert "name" in cfg
            assert "need_proxy" in cfg


class TestFormatSrtTime:
    def test_zero(self):
        assert _format_srt_time(0) == "00:00:00,000"

    def test_one_hour(self):
        assert _format_srt_time(3661.5) == "01:01:01,500"

    def test_milliseconds(self):
        result = _format_srt_time(1.234)
        assert result.startswith("00:00:01,")
        assert "234" in result

    def test_large_time(self):
        result = _format_srt_time(7321.999)
        assert result.startswith("02:")


class TestFormatMmss:
    def test_zero(self):
        assert _format_mmss(0) == "00:00"

    def test_one_minute(self):
        assert _format_mmss(60) == "01:00"

    def test_rounding(self):
        assert _format_mmss(59.4) == "00:59"
        assert _format_mmss(59.6) == "01:00"


class TestSrtToTxt:
    def test_converts_basic(self, tmp_path):
        srt_path = tmp_path / "test.srt"
        txt_path = tmp_path / "test.txt"
        srt_path.write_text("""1
00:01:00,000 --> 00:01:05,000
Hello world

2
00:01:06,000 --> 00:01:10,000
Second line
""", encoding="utf-8")
        _srt_to_txt(srt_path, txt_path)
        content = txt_path.read_text("utf-8")
        assert "[00:01:00]" in content
        assert "Hello world" in content
        assert "[00:01:06]" in content
        assert "Second line" in content

    def test_skips_short_blocks(self, tmp_path):
        srt_path = tmp_path / "test.srt"
        txt_path = tmp_path / "test.txt"
        srt_path.write_text("""1
00:01:00,000
""", encoding="utf-8")
        _srt_to_txt(srt_path, txt_path)
        content = txt_path.read_text("utf-8")
        assert content == "" or content == "\n"


class TestWriteSubtitleFiles:
    def test_writes_srt_and_txt(self, tmp_path):
        srt_path = tmp_path / "test.srt"
        txt_path = tmp_path / "test.txt"
        sub_json = {
            "body": [
                {"from": 0, "to": 5, "content": "hello"},
                {"from": 5, "to": 10, "content": "world"},
            ]
        }
        _write_subtitle_files(sub_json, srt_path, txt_path)
        assert srt_path.exists()
        assert txt_path.exists()
        srt_content = srt_path.read_text("utf-8")
        assert "1" in srt_content
        assert "hello" in srt_content
        assert "world" in srt_content


class TestUploadedSubtitleFiles:
    @pytest.mark.asyncio
    async def test_utf16_srt_preserves_timestamps(self, tmp_path):
        source = tmp_path / "字幕.srt"
        source.write_text(
            "1\n00:01:02,000 --> 00:01:05,000\n第一句\n\n",
            encoding="utf-16",
        )

        txt_path, srt_path = await handle_subtitle_file(str(source), tmp_path / "job")

        assert srt_path.read_text("utf-8").startswith("1\n00:01:02,000")
        assert "[00:01:02]" in txt_path.read_text("utf-8")
        assert "第一句" in txt_path.read_text("utf-8")

    @pytest.mark.asyncio
    async def test_invalid_subtitle_is_rejected(self, tmp_path):
        source = tmp_path / "bad.srt"
        source.write_text("这不是字幕", encoding="utf-8")

        with pytest.raises(Exception, match="时间轴"):
            await handle_subtitle_file(str(source), tmp_path / "job")


class TestExtractYoutubeSubtitles:
    @pytest.mark.asyncio
    async def test_accepts_valid_srt_when_ytdlp_returns_nonzero(self, tmp_path, monkeypatch):
        def fake_run(cmd, capture_output, timeout):
            (tmp_path / "video.en.srt").write_text(
                "1\n00:00:00,000 --> 00:00:02,000\nHello from YouTube subtitles\n",
                encoding="utf-8",
            )
            return SimpleNamespace(returncode=1, stderr=b"partial subtitle download failure")

        monkeypatch.setattr("services.downloader.subprocess.run", fake_run)

        result = await extract_youtube_subtitles(
            "https://www.youtube.com/watch?v=abcdefghijk", tmp_path, target_lang="en"
        )

        assert result["success"] is True
        assert result["srt_path"].name == "video.en.srt"
        assert result["txt_path"].exists()

    @pytest.mark.asyncio
    async def test_returns_failure_when_no_valid_srt_is_created(self, tmp_path, monkeypatch):
        calls = []

        def fake_run(cmd, capture_output, timeout):
            calls.append(cmd)
            return SimpleNamespace(returncode=1, stderr=b"no subtitles")

        monkeypatch.setattr("services.downloader.subprocess.run", fake_run)

        result = await extract_youtube_subtitles(
            "https://www.youtube.com/watch?v=abcdefghijk", tmp_path, target_lang="zh"
        )

        assert result["success"] is False
        assert len(calls) == 2
        assert all("--ignore-errors" in cmd for cmd in calls)

    @pytest.mark.asyncio
    async def test_prefers_requested_language_over_newest_file(self, tmp_path, monkeypatch):
        def fake_run(cmd, capture_output, timeout):
            (tmp_path / "video.zh-Hans.srt").write_text(
                "1\n00:00:00,000 --> 00:00:02,000\n中文字幕内容足够长\n",
                encoding="utf-8",
            )
            (tmp_path / "video.en.srt").write_text(
                "1\n00:00:00,000 --> 00:00:02,000\nEnglish subtitles are also available\n",
                encoding="utf-8",
            )
            return SimpleNamespace(returncode=0, stderr=b"")

        monkeypatch.setattr("services.downloader.subprocess.run", fake_run)

        result = await extract_youtube_subtitles(
            "https://www.youtube.com/watch?v=abcdefghijk", tmp_path, target_lang="zh"
        )

        assert result["success"] is True
        assert result["srt_path"].name == "video.zh-Hans.srt"


class TestExtractBilibiliSubtitlesYtdlp:
    def test_player_api_prefers_legacy_v2_then_wbi(self, monkeypatch):
        calls = []

        class FakeResponse:
            status_code = 200

            def json(self):
                return {"code": 0, "data": {"subtitle": {"subtitles": [{"lan": "zh-CN"}]}}}

        monkeypatch.setattr("services.downloader.load_cookies", lambda: {})
        monkeypatch.setattr("services.downloader._throttle_bili_api", lambda: None)

        def fake_get(url, headers, timeout):
            calls.append(url)
            return FakeResponse()

        monkeypatch.setattr("services.downloader.httpx.get", fake_get)

        result = _fetch_subtitles_via_player_v2(1, 2, "BV1abc123456")

        assert result[0]["subtitles"][0]["lan"] == "zh-CN"
        assert result[2] is True
        # 接口顺序反转：实测更稳的旧版 player/v2 优先，wbi/v2 只作备用
        assert calls[0].startswith("https://api.bilibili.com/x/player/v2")
        assert "wbi" not in calls[0]

    def test_player_api_confirms_no_subtitle_when_code_ok(self, monkeypatch):
        class FakeResponse:
            status_code = 200

            def json(self):
                return {"code": 0, "data": {"subtitle": {"subtitles": []}}}

        monkeypatch.setattr("services.downloader.load_cookies", lambda: {})
        monkeypatch.setattr("services.downloader._throttle_bili_api", lambda: None)
        monkeypatch.setattr(
            "services.downloader.httpx.get",
            lambda url, headers, timeout: FakeResponse(),
        )

        subtitle, tl, api_ok = _fetch_subtitles_via_player_v2(1, 2, "BV1abc123456")

        assert subtitle == {}
        assert api_ok is True  # B站正常响应但无字幕：跳过 yt-dlp 兜底，直接转 Whisper

    def test_player_api_marks_banned_on_412(self, monkeypatch):
        class FakeResponse:
            status_code = 200

            def json(self):
                return {"code": -412, "message": "request was banned"}

        monkeypatch.setattr("services.downloader.load_cookies", lambda: {})
        monkeypatch.setattr("services.downloader._throttle_bili_api", lambda: None)
        monkeypatch.setattr(
            "services.downloader.httpx.get",
            lambda url, headers, timeout: FakeResponse(),
        )

        subtitle, tl, api_ok = _fetch_subtitles_via_player_v2(1, 2, "BV1abc123456")

        assert subtitle == {}
        assert api_ok is False  # 接口全部被风控：状态未知，必须走 yt-dlp/Whisper 兜底


class TestPickZhSubtitle:
    """B站字幕选择：CC（创作者上传）优先于 AI 字幕"""

    def test_cc_before_ai(self):
        subs = [
            {"lan": "ai-zh", "lan_doc": "AI字幕"},
            {"lan": "zh-CN", "lan_doc": "CC字幕"},
        ]
        picked = _pick_zh_subtitle(subs)
        assert picked[0]["lan"] == "zh-CN"  # CC 永远排 AI 前面

    def test_keeps_ai_when_no_cc(self):
        subs = [{"lan": "ai-zh"}, {"lan": "ai-zh-Hans"}]
        picked = _pick_zh_subtitle(subs)
        assert [s["lan"] for s in picked] == ["ai-zh", "ai-zh-Hans"]

    def test_never_picks_foreign_ai_as_zh(self):
        subs = [
            {"lan": "ai-en"},
            {"lan": "ai-jp"},
            {"lan": "zh-Hans"},
        ]
        picked = _pick_zh_subtitle(subs)
        assert picked[0]["lan"] == "zh-Hans"
        assert "ai-en" not in [s["lan"] for s in picked]

    def test_fallback_to_any_ai_for_foreign_video(self):
        subs = [{"lan": "ai-en"}, {"lan": "ai-jp"}]
        picked = _pick_zh_subtitle(subs)
        assert picked == subs  # 无中文字幕时，外文视频兜底任意 AI 字幕

    def test_empty_input_returns_empty(self):
        assert _pick_zh_subtitle([]) == []

    def test_simplified_preferred_over_traditional(self):
        """同类内简体优先：默认输出语言是简体中文，别优先拿繁体字幕"""
        subs = [
            {"lan": "ai-zh"},
            {"lan": "zh-TW"},
            {"lan": "ai-zh-Hans"},
            {"lan": "zh-CN"},
        ]
        picked = _pick_zh_subtitle(subs)
        assert [s["lan"] for s in picked] == ["zh-CN", "zh-TW", "ai-zh", "ai-zh-Hans"]

    def test_drops_ai_subtitle_still_generating(self):
        """AI 字幕生成中（ai_status!=2）时 body 为空/半成品，必须剔除"""
        subs = [
            {"lan": "ai-zh", "ai_status": 1},
            {"lan": "zh-CN"},
        ]
        assert [s["lan"] for s in _pick_zh_subtitle(subs)] == ["zh-CN"]

    def test_drops_generating_ai_when_it_is_the_only_track(self):
        assert _pick_zh_subtitle([{"lan": "ai-zh", "ai_status": 0}]) == []

    def test_keeps_ready_ai_and_cc_without_ai_status(self):
        subs = [{"lan": "ai-zh", "ai_status": 2}, {"lan": "zh-Hans"}]
        assert [s["lan"] for s in _pick_zh_subtitle(subs)] == ["zh-Hans", "ai-zh"]



class TestBiliFingerprint:
    """浏览器指纹（完整 UA + buvid）与 B站 API 限流纯逻辑测试"""

    def test_headers_include_full_ua_buvid_and_referer(self, monkeypatch):
        monkeypatch.setattr(
            "services.downloader.load_cookies", lambda: {"SESSDATA": "test-sessdata"}
        )
        headers = _bili_headers("BV1abc123456")
        assert "Chrome/126" in headers["User-Agent"]
        assert headers["Referer"] == "https://www.bilibili.com/video/BV1abc123456"
        assert "buvid3=" in headers["Cookie"] and "buvid4=" in headers["Cookie"]
        assert "SESSDATA=test-sessdata" in headers["Cookie"]

    def test_buvid_stable_per_process(self):
        first = _ensure_buvid()
        second = _ensure_buvid()
        assert first is second  # 进程级缓存，会话内保持一致
        assert first["buvid3"].endswith("infoc")
        assert first["buvid4"].endswith("infoc")

    def test_refresh_token_never_sent_as_cookie(self, monkeypatch):
        """★ 2026-11-01：`refresh_token` 是登录态续期凭证，绝不当 Cookie 发出去。

        旧实现把 cookie dict 原样拼进 Cookie 头（含刷新令牌），等于每个 B站请求
        都泄露一次长期凭证；非标准 cookie 本身也是异常指纹特征。
        """
        monkeypatch.setattr(
            "services.downloader.load_cookies",
            lambda: {"SESSDATA": "s", "bili_jct": "j", "refresh_token": "secret"},
        )
        cookie = _bili_headers("BV1abc123456")["Cookie"]
        assert "refresh_token" not in cookie
        assert "SESSDATA=s" in cookie and "bili_jct=j" in cookie

    def test_empty_cookie_values_skipped(self, monkeypatch):
        monkeypatch.setattr(
            "services.downloader.load_cookies",
            lambda: {"SESSDATA": "", "DedeUserID": "1"},
        )
        cookie = _bili_headers("BV1abc123456")["Cookie"]
        assert "SESSDATA=" not in cookie  # 空值发出去等于污染指纹
        assert "DedeUserID=1" in cookie

    @pytest.mark.asyncio
    async def test_accepts_valid_srt_when_ytdlp_returns_nonzero(self, tmp_path, monkeypatch):
        def fake_run(cmd, capture_output, timeout):
            (tmp_path / "video.zh-CN.srt").write_text(
                "1\n00:00:00,000 --> 00:00:02,000\nB站字幕内容足够长\n",
                encoding="utf-8",
            )
            return SimpleNamespace(returncode=1, stderr=b"partial subtitle download failure")

        monkeypatch.setattr("services.downloader.subprocess.run", fake_run)

        result = await _extract_bilibili_subtitles_ytdlp(
            "https://www.bilibili.com/video/BV1abc123456", tmp_path
        )

        assert result["success"] is True
        assert result["srt_path"].name == "video.zh-CN.srt"
        assert result["txt_path"].exists()


class TestSubtitleContentCheck:
    """B站字幕内容抽查（防旧/错误字幕）纯逻辑测试"""

    def test_head_text_respects_max_seconds(self, tmp_path):
        txt = tmp_path / "bilibili_subtitle.txt"
        txt.write_text(
            "[00:00 - 00:03] 第一句开场白\n"
            "[00:03 - 00:10] 第二句引入主题\n"
            "[01:40 - 01:45] 超过90秒不应被取到\n",
            encoding="utf-8",
        )
        head = _subtitle_head_text(txt, max_seconds=90)
        assert "第一句开场白" in head
        assert "第二句引入主题" in head
        assert "超过90秒" not in head

    def test_head_text_falls_back_for_plain_lines(self, tmp_path):
        txt = tmp_path / "plain.txt"
        txt.write_text("没有时间戳的文本行一\n没有时间戳的文本行二\n", encoding="utf-8")
        head = _subtitle_head_text(txt, max_seconds=90)
        assert "文本行一" in head and "文本行二" in head

    def test_text_similarity_same_content_high(self):
        assert _text_similarity("今天我们讲芯片产业的历史发展脉络", "今天我们讲芯片产业的历史发展脉络") > 0.9

    def test_text_similarity_diff_content_low(self):
        assert _text_similarity("芯片产业为何走向失败的历史分析", "今天天气很好我们出去散步吧") < 0.2

    @pytest.mark.asyncio
    async def test_verify_keeps_subtitle_when_similar(self, tmp_path, monkeypatch):
        txt = tmp_path / "sub.txt"
        txt.write_text(
            "[00:00 - 00:05] 芯片简史第一集，我们开讲\n"
            "[00:05 - 00:10] 今天要聊晶体管的发明与故事\n",
            encoding="utf-8",
        )
        # 模拟本地 Whisper 转写开头，内容与字幕开头一致（个别词/语气稍有出入）
        async def fake_to_thread(fn, *args):
            return "芯片简史第一集我们开讲，今天要聊晶体管的发明还有故事"
        monkeypatch.setattr("services.downloader.asyncio.to_thread", fake_to_thread)

        ok, detail = await verify_subtitle_against_audio(txt, "audio.m4a")
        assert ok is True
        assert "相似度" in detail

    @pytest.mark.asyncio
    async def test_verify_rejects_subtitle_when_content_differs(self, tmp_path, monkeypatch):
        txt = tmp_path / "sub.txt"
        txt.write_text(
            "[00:00 - 00:05] 苏联芯片产业为何走向失败\n[00:05 - 00:10] 巨人之殇的历史回顾\n",
            encoding="utf-8",
        )
        # 模拟本地 Whisper 转写开头是另一段内容（换源后的新音频）
        async def fake_to_thread(fn, *args):
            return "今天天气很好，我们出去散步，顺便买点菜回家做饭"
        monkeypatch.setattr("services.downloader.asyncio.to_thread", fake_to_thread)

        ok, _detail = await verify_subtitle_against_audio(txt, "audio.m4a")
        assert ok is False

    @pytest.mark.asyncio
    async def test_verify_keeps_subtitle_when_sampler_broken(self, tmp_path, monkeypatch):
        """Whisper 抽查不可用时保留原字幕，不让校验本身拖垮任务"""
        txt = tmp_path / "sub.txt"
        txt.write_text("[00:00 - 00:05] 内容\n", encoding="utf-8")

        def boom(path, max_seconds, language):
            raise RuntimeError("model missing")

        monkeypatch.setattr(
            "services.downloader.asyncio.to_thread", lambda fn, *a: boom(*a)
        )

        ok, detail = await verify_subtitle_against_audio(txt, "audio.m4a")
        assert ok is True
        assert "抽查不可用" in detail

    @pytest.mark.asyncio
    async def test_verify_cloud_first_skips_local(self, tmp_path, monkeypatch):
        """云端可用且成功 → 直接用云端结果，本地 Whisper 不参与"""
        txt = tmp_path / "sub.txt"
        txt.write_text("[00:00 - 00:05] 芯片简史第一集，我们开讲\n", encoding="utf-8")
        sample = tmp_path / "s.mp3"
        sample.write_bytes(b"x")
        used = []
        monkeypatch.setattr("services.cloud_asr.preferred_provider",
                            lambda language=None: "xingchen")
        monkeypatch.setattr("services.cloud_asr.extract_sample",
                            lambda p, m: str(sample))
        monkeypatch.setattr(
            "services.cloud_asr.transcribe_file",
            lambda p, **kw: (used.append(kw.get("provider")), "芯片简史第一集，我们开讲")[1])
        local_calls = []

        def fake_local(path, max_seconds, language, prompt):
            local_calls.append(1)
            return "本地不应被调用"

        monkeypatch.setattr("services.transcriber.transcribe_audio_sample", fake_local)

        ok, detail = await verify_subtitle_against_audio(txt, "audio.m4a")
        assert ok is True
        assert "云端" in detail
        assert local_calls == []
        assert used == ["xingchen"]  # 抽查用槽位选择单点给的 provider（免费档优先）
        assert not sample.exists()  # 云端抽查临时片段已清理

    @pytest.mark.asyncio
    async def test_verify_cloud_failure_falls_back_local(self, tmp_path, monkeypatch):
        """云端抽查失败 → 回退本地 Whisper base"""
        txt = tmp_path / "sub.txt"
        txt.write_text("[00:00 - 00:05] 芯片简史第一集，我们开讲\n", encoding="utf-8")
        monkeypatch.setattr("services.cloud_asr.preferred_provider",
                            lambda language=None: "xingchen")
        monkeypatch.setattr(
            "services.cloud_asr.extract_sample",
            lambda p, m: (_ for _ in ()).throw(RuntimeError("ffmpeg gone")))
        monkeypatch.setattr(
            "services.transcriber.transcribe_audio_sample",
            lambda path, max_seconds, language, prompt: "芯片简史第一集，我们开讲")

        ok, detail = await verify_subtitle_against_audio(txt, "audio.m4a")
        assert ok is True
        assert "本地" in detail

    @pytest.mark.asyncio
    async def test_verify_cloud_not_configured_goes_local(self, tmp_path, monkeypatch):
        """云端无可用 provider → 本地抽查，日志说明走本地"""
        txt = tmp_path / "sub.txt"
        txt.write_text("[00:00 - 00:05] 芯片简史第一集，我们开讲\n", encoding="utf-8")
        monkeypatch.setattr("services.cloud_asr.preferred_provider", lambda language=None: None)
        monkeypatch.setattr(
            "services.transcriber.transcribe_audio_sample",
            lambda path, max_seconds, language, prompt: "芯片简史第一集，我们开讲")

        ok, detail = await verify_subtitle_against_audio(txt, "audio.m4a")
        assert ok is True
        assert "本地" in detail

    @pytest.mark.asyncio
    async def test_verify_cloud_failure_reason_visible_to_user(self, tmp_path, monkeypatch):
        """抽查失败必须把失败原因推给前端（此前只给异常类名，402 余额不足用户看不到）"""
        from services.cloud_asr import CloudASRConfigError

        txt = tmp_path / "sub.txt"
        txt.write_text("[00:00 - 00:05] 芯片简史第一集，我们开讲\n", encoding="utf-8")
        logs = []

        async def fake_emit_log(_sio, _job_id, message):
            logs.append(message)

        monkeypatch.setattr("services.cloud_asr.preferred_provider", lambda language=None: "mimo")
        monkeypatch.setattr(
            "services.cloud_asr.extract_sample",
            lambda p, m: (_ for _ in ()).throw(
                CloudASRConfigError("云端 ASR 402: MiMo-ASR 账户余额不足/欠费（计费类错误，重试无意义）")))
        monkeypatch.setattr("socket_handlers.emit_log", fake_emit_log)
        monkeypatch.setattr(
            "services.transcriber.transcribe_audio_sample",
            lambda path, max_seconds, language, prompt: "芯片简史第一集，我们开讲")

        ok, _detail = await verify_subtitle_against_audio(
            txt, "audio.m4a", sio=object(), job_id="j1")

        assert ok is True                      # 抽查本身失败不拖垮任务（保留字幕）
        failure_log = next(m for m in logs if "云端抽查失败" in m)
        assert "CloudASRConfigError" in failure_log and "余额不足" in failure_log


class TestDownloadVideoSections:
    """download_video(max_seconds)：只取开头片段（--download-sections）+ 失败回退完整下载。"""

    @staticmethod
    def _fake_run(download_rcs, out_dir, calls):
        rc_iter = iter(download_rcs)

        def fake_run(cmd, capture_output, timeout):
            args = [str(c) for c in cmd]
            if '--dump-json' in args:            # 视频信息步骤：失败走默认 title
                return SimpleNamespace(returncode=1, stdout=b'', stderr=b'')
            calls.append(args)
            rc = next(rc_iter)
            if rc == 0:
                (out_dir / 'video.m4a').write_bytes(b'x' * 4096)
            return SimpleNamespace(returncode=rc, stdout=b'', stderr=b'boom')

        return fake_run

    async def test_max_seconds_adds_download_sections(self, tmp_path, monkeypatch):
        from services.downloader import download_video

        calls = []
        monkeypatch.setattr('services.downloader.subprocess.run',
                            self._fake_run([0], tmp_path, calls))
        result = await download_video(
            'https://www.bilibili.com/video/BVxxx', tmp_path,
            only_audio=True, max_seconds=90)

        assert result[0].endswith('video.m4a')
        assert len(calls) == 1
        assert '--download-sections' in calls[0]
        assert '*0-90' in calls[0]

    async def test_sections_failure_falls_back_to_full_download(self, tmp_path, monkeypatch):
        from services.downloader import download_video

        calls = []
        monkeypatch.setattr('services.downloader.subprocess.run',
                            self._fake_run([1, 0], tmp_path, calls))
        result = await download_video(
            'https://www.bilibili.com/video/BVxxx', tmp_path,
            only_audio=True, max_seconds=90)

        assert result[0].endswith('video.m4a')
        assert len(calls) == 2
        assert '--download-sections' in calls[0]
        assert '--download-sections' not in calls[1]   # 回退完整下载

    async def test_no_max_seconds_keeps_full_download_args(self, tmp_path, monkeypatch):
        from services.downloader import download_video

        calls = []
        monkeypatch.setattr('services.downloader.subprocess.run',
                            self._fake_run([0], tmp_path, calls))
        await download_video('https://www.bilibili.com/video/BVxxx', tmp_path, only_audio=True)

        assert len(calls) == 1
        assert '--download-sections' not in calls[0]


class TestFetchVideoInfoHttp:
    """视频信息改由自研 httpx 获取（不再依赖 bilibili-api-python）"""

    @staticmethod
    def _patch(monkeypatch, responses):
        calls = []
        monkeypatch.setattr('services.downloader._throttle_bili_api', lambda: None)
        monkeypatch.setattr('services.downloader.load_cookies', lambda: {})
        monkeypatch.setattr('services.downloader._get_wbi_keys', lambda: (None, None))

        class FakeResponse:
            status_code = 200

            def __init__(self, payload):
                self._payload = payload

            def json(self):
                return self._payload

        def fake_get(url, headers, timeout):
            calls.append(url)
            return FakeResponse(responses[min(len(calls) - 1, len(responses) - 1)])

        monkeypatch.setattr('services.downloader.httpx.get', fake_get)
        return calls

    def test_prefers_wbi_then_falls_back_to_unsigned(self, monkeypatch):
        calls = self._patch(monkeypatch, [
            {'code': -412, 'message': 'request was banned'},
            {'code': 0, 'data': {'aid': 1, 'cid': 2, 'duration': 100}},
        ])
        info = _fetch_video_info_http('BV1abc123456')
        assert info['aid'] == 1 and info['cid'] == 2
        assert '/x/web-interface/wbi/view' in calls[0]
        assert len(calls) == 2

    def test_returns_empty_when_all_sources_fail(self, monkeypatch):
        self._patch(monkeypatch, [{'code': -412, 'message': 'banned'}])
        assert _fetch_video_info_http('BV1abc123456') == {}

    def test_rejects_response_without_aid_cid(self, monkeypatch):
        """code=0 但没有 aid/cid（如被替换成别的响应体）不算有效信息"""
        self._patch(monkeypatch, [{'code': 0, 'data': {'title': 'x'}}])
        assert _fetch_video_info_http('BV1abc123456') == {}


class TestResolveVideoTarget:
    """多P 时长陷阱：view.duration 是各分P之和，cid 只对应第 1P，必须按 ?p=N 取分P数据"""

    def test_single_page_uses_view_duration(self):
        info = {'aid': 1, 'cid': 2, 'title': 'T', 'duration': 600,
                'pages': [{'cid': 2, 'page': 1, 'duration': 600, 'part': 'P1'}]}
        assert _resolve_video_target(info, 1, 'BV1') == (1, 2, 'T', 600.0)

    def test_multi_page_first_page_uses_page_duration_not_sum(self):
        """P1：用 view.duration(=137+9550) 会把正常的 P1 字幕误判成覆盖不足"""
        info = {'aid': 1, 'cid': 11, 'title': 'T', 'duration': 9687,
                'pages': [{'cid': 11, 'page': 1, 'duration': 137, 'part': 'P1'},
                          {'cid': 12, 'page': 2, 'duration': 9550, 'part': 'P2'}]}
        assert _resolve_video_target(info, 1, 'BV1') == (1, 11, 'T', 137.0)

    def test_multi_page_nth_page_switches_cid_and_title(self):
        info = {'aid': 1, 'cid': 11, 'title': 'T', 'duration': 9687,
                'pages': [{'cid': 11, 'duration': 137, 'part': 'P1'},
                          {'cid': 12, 'duration': 9550, 'part': '第二讲'}]}
        assert _resolve_video_target(info, 2, 'BV1') == (1, 12, 'T - P2 第二讲', 9550.0)

    def test_page_out_of_range_falls_back_to_first(self):
        info = {'aid': 1, 'cid': 11, 'title': 'T', 'duration': 100,
                'pages': [{'cid': 11, 'duration': 100, 'part': 'P1'}]}
        assert _resolve_video_target(info, 9, 'BV1')[1] == 11

    def test_missing_pages_keeps_view_values(self):
        assert _resolve_video_target({'aid': 1, 'cid': 2, 'duration': '600'}, 1, 'BV1') == \
            (1, 2, 'BV1', 600.0)

    def test_bad_duration_is_zero(self):
        assert _resolve_video_target({'aid': 1, 'cid': 2, 'duration': 'x'}, 1, 'BV1')[3] == 0.0


class TestSubtitleUrlAndReadiness:
    """字幕下载地址补全 + 字幕轨"已生成"判定"""

    def test_normalize_subtitle_url(self):
        assert _normalize_subtitle_url('//aisubtitle.hdslb.com/x.json') == \
            'https://aisubtitle.hdslb.com/x.json'
        assert _normalize_subtitle_url('/x/player/sub') == 'https://api.bilibili.com/x/player/sub'
        assert _normalize_subtitle_url('aisubtitle.hdslb.com/x') == 'https://aisubtitle.hdslb.com/x'
        assert _normalize_subtitle_url('https://a.com/x') == 'https://a.com/x'
        assert _normalize_subtitle_url('') == ''

    def test_ready_flag_follows_ai_status(self):
        assert _is_subtitle_ready({'lan': 'zh-CN'}) is True            # CC 无 ai_status
        assert _is_subtitle_ready({'lan': 'ai-zh', 'ai_status': 2}) is True
        assert _is_subtitle_ready({'lan': 'ai-zh', 'ai_status': 1}) is False   # 生成中
        assert _is_subtitle_ready({'lan': 'ai-en', 'ai_status': '0'}) is False
        assert _is_subtitle_ready({'lan': 'ai-zh'}) is True            # 老接口无该字段按可用

    def test_anonymous_retry_after_login_banned(self, monkeypatch):
        """登录态被 412 时匿名兜底重试（真实踩坑：带 SESSDATA 反而更严）"""
        seen = []

        class FakeResponse:
            status_code = 200

            def __init__(self, payload):
                self._payload = payload

            def json(self):
                return self._payload

        banned = {'code': -412, 'message': 'request was banned'}
        hit = {'code': 0, 'data': {'subtitle': {'subtitles': [{'lan': 'zh-CN'}]}}}

        monkeypatch.setattr('services.downloader.load_cookies', lambda: {'SESSDATA': 's'})
        monkeypatch.setattr('services.downloader._throttle_bili_api', lambda: None)

        def fake_get(url, headers, timeout):
            logged_in = 'SESSDATA=s' in (headers.get('Cookie') or '')
            seen.append(logged_in)
            return FakeResponse(banned if logged_in else hit)

        monkeypatch.setattr('services.downloader.httpx.get', fake_get)

        subtitle, _tl, api_ok = _fetch_subtitles_via_player_v2(1, 2, 'BV1abc123456')

        assert subtitle['subtitles'][0]['lan'] == 'zh-CN'
        assert api_ok is True
        assert seen[-1] is False    # 最后一次是匿名请求

    def test_no_anonymous_retry_when_interface_healthy(self, monkeypatch):
        """接口正常响应（code=0 空列表）时不额外发匿名请求"""
        seen = []

        class FakeResponse:
            status_code = 200

            def json(self):
                return {'code': 0, 'data': {'subtitle': {'subtitles': []}}}

        monkeypatch.setattr('services.downloader.load_cookies', lambda: {'SESSDATA': 's'})
        monkeypatch.setattr('services.downloader._throttle_bili_api', lambda: None)

        def fake_get(url, headers, timeout):
            seen.append('SESSDATA=s' in (headers.get('Cookie') or ''))
            return FakeResponse()

        monkeypatch.setattr('services.downloader.httpx.get', fake_get)

        subtitle, _tl, api_ok = _fetch_subtitles_via_player_v2(1, 2, 'BV1abc123456')

        assert subtitle == {} and api_ok is True
        assert seen and all(seen)   # 全部带登录态，没有匿名请求


class TestSubtitleBodyValidation:
    """字幕 body 统计 / 硬校验 / "假残缺"判定（纯逻辑）"""

    @staticmethod
    def _body(count, step=5):
        return [
            {'from': i * step, 'to': i * step + step, 'content': f'第{i}句'}
            for i in range(count)
        ]

    def test_stats_counts_and_coverage(self):
        count, coverage = _subtitle_body_stats(self._body(4))
        assert count == 4 and coverage == 20.0
        assert _subtitle_body_stats(['bad', None]) == (0, 0.0)

    def test_validate_rejects_empty_and_short_coverage(self):
        assert _validate_subtitle_body([], 600)[0] is False
        ok, reason = _validate_subtitle_body(self._body(5), 600)     # 仅覆盖 25s
        assert ok is False and '疑似旧' in reason

    def test_validate_accepts_covering_body(self):
        assert _validate_subtitle_body(self._body(600, step=1), 600)[0] is True

    def test_validate_rejects_overrun_body(self):
        ok, reason = _validate_subtitle_body([{'from': 0, 'to': 900, 'content': 'x'}], 600)
        assert ok is False and '超出' in reason

    def test_incomplete_detects_truncated_coverage(self):
        incomplete, why = _is_subtitle_body_incomplete(self._body(20), 600, is_ai=True)
        assert incomplete is True and '短于' in why

    def test_incomplete_density_only_applies_to_ai(self):
        """覆盖整段但只有 5 条：AI 判残缺，CC 不判（CC 本来就可以很稀疏）"""
        sparse = [{'from': i * 100, 'to': i * 100 + 10, 'content': 'x'} for i in range(5)]
        assert _is_subtitle_body_incomplete(sparse, 500, is_ai=True)[0] is True
        assert _is_subtitle_body_incomplete(sparse, 500, is_ai=False)[0] is False

    def test_complete_body_is_not_flagged(self):
        assert _is_subtitle_body_incomplete(self._body(120), 600, is_ai=True)[0] is False

    def test_ai_coverage_bar_is_stricter_than_cc(self):
        """同一份覆盖 60% 时长的字幕：CC 可用，AI 判旧/错（AI 字幕几乎覆盖全部语音）"""
        body = [{'from': i * 5, 'to': i * 5 + 5, 'content': 'x'} for i in range(72)]  # 覆盖 360s
        assert _validate_subtitle_body(body, 600, is_ai=False)[0] is True
        ok, reason = _validate_subtitle_body(body, 600, is_ai=True)
        assert ok is False and '期望下限' in reason
        assert _min_expected_coverage(600, True) == 420.0
        assert _min_expected_coverage(600, False) == 270.0


class TestAcquireBilibiliSubtitle:
    """候选字幕轨「下载 → 校验 → 重试」行为"""

    @staticmethod
    def _full_body(duration=600, step=5):
        return [
            {'from': i * step, 'to': i * step + step, 'content': f'句{i}'}
            for i in range(int(duration // step))
        ]

    @pytest.mark.asyncio
    async def test_retries_when_track_has_no_url(self, tmp_path, monkeypatch):
        """★ 2026-11-01：轨存在但 subtitle_url 为空时不再一次就放弃。

        真网实测（BV1z7aBzTEpi）：任务当时拿到轨但无下载地址 → 旧实现直接放弃该轨
        → 白跑一次 60 分钟全量转录；而紧接着重取轨列表就拿到了合法 url。
        这里钉死「重取 → 拿到地址 → 正常下载」这条路径。
        """
        calls = {'refresh': 0}
        full = self._full_body()

        async def fake_fetch(url, bvid=''):
            return full

        async def fake_wait(_seconds):
            return None

        def fake_refresh(aid, cid, bvid, lan):
            calls['refresh'] += 1
            return ['https://cdn/fresh.json'] if calls['refresh'] >= 2 else []

        monkeypatch.setattr('services.downloader._fetch_subtitle_body', fake_fetch)
        monkeypatch.setattr('services.downloader._subtitle_retry_wait', fake_wait)
        monkeypatch.setattr('services.downloader._refresh_subtitle_urls', fake_refresh)
        monkeypatch.setattr('services.downloader._BILI_SUBTITLE_URL_RETRY', 3)

        result = await _acquire_bilibili_subtitle(
            [{'lan': 'ai-zh', 'subtitle_url': ''}],
            1, 2, 'BV1abc123456', 600.0, tmp_path)

        assert result['success'] is True
        assert result['body_count'] == len(full)
        assert calls['refresh'] == 2  # 第 1 次空 → 第 2 次拿到地址

    @pytest.mark.asyncio
    async def test_gives_up_after_url_retry_budget(self, tmp_path, monkeypatch):
        """重取次数耗尽仍无地址 → 如实失败（不静默转成"无字幕"）。"""
        calls = {'refresh': 0}

        def fake_refresh(aid, cid, bvid, lan):
            calls['refresh'] += 1
            return []

        monkeypatch.setattr('services.downloader._subtitle_retry_wait',
                            lambda _s: asyncio.sleep(0))
        monkeypatch.setattr('services.downloader._refresh_subtitle_urls', fake_refresh)
        monkeypatch.setattr('services.downloader._BILI_SUBTITLE_URL_RETRY', 2)

        result = await _acquire_bilibili_subtitle(
            [{'lan': 'ai-zh', 'subtitle_url': ''}],
            1, 2, 'BV1abc123456', 600.0, tmp_path)

        assert result['success'] is False
        assert result['reason'] == 'subtitle_incomplete'
        assert calls['refresh'] == 2

    @pytest.mark.asyncio
    async def test_retries_degraded_body_after_refreshing_url(self, tmp_path, monkeypatch):
        """首次只回零星几条（风控降级形态）→ 换新 auth_key 链接重试 → 拿到完整内容"""
        calls = {'fetch': 0, 'refresh': 0}
        degraded = [{'from': i * 5, 'to': i * 5 + 5, 'content': 'x'} for i in range(3)]
        full = self._full_body()

        async def fake_fetch(url, bvid=''):
            calls['fetch'] += 1
            return degraded if calls['fetch'] == 1 else full

        async def fake_wait(_seconds):
            return None

        def fake_refresh(aid, cid, bvid, lan):
            calls['refresh'] += 1
            return ['https://cdn/new.json']

        monkeypatch.setattr('services.downloader._fetch_subtitle_body', fake_fetch)
        monkeypatch.setattr('services.downloader._subtitle_retry_wait', fake_wait)
        monkeypatch.setattr('services.downloader._refresh_subtitle_urls', fake_refresh)

        result = await _acquire_bilibili_subtitle(
            [{'lan': 'ai-zh', 'subtitle_url': 'https://cdn/old.json'}],
            1, 2, 'BV1abc123456', 600.0, tmp_path)

        assert result['success'] is True
        assert result['body_count'] == len(full)
        assert calls == {'fetch': 2, 'refresh': 1}
        assert (tmp_path / 'bilibili_subtitle.srt').exists()

    @pytest.mark.asyncio
    async def test_gives_up_after_consecutive_degraded_bodies(self, tmp_path, monkeypatch):
        """连续 3 次"仅 1 条"= 降级形态稳定 → 不再跑满 9 次（真机日志 5min40s 的教训）"""
        monkeypatch.setattr('services.downloader._BILI_SUBTITLE_MAX_ATTEMPTS', 9)
        monkeypatch.setattr('services.downloader._SUBTITLE_DEGRADED_MAX_STREAK', 3)
        monkeypatch.setattr('services.downloader._BILI_SUBTITLE_RETRY_BUDGET', 3600.0)
        calls = {'fetch': 0, 'refresh': 0}
        degraded = [{'from': 0, 'to': 5, 'content': 'x'}]

        async def fake_fetch(url, bvid=''):
            calls['fetch'] += 1
            return degraded

        def fake_refresh(aid, cid, bvid, lan):
            calls['refresh'] += 1
            return ['https://cdn/new.json']

        monkeypatch.setattr('services.downloader._fetch_subtitle_body', fake_fetch)
        monkeypatch.setattr('services.downloader._subtitle_retry_wait',
                            lambda _s: asyncio.sleep(0))
        monkeypatch.setattr('services.downloader._refresh_subtitle_urls', fake_refresh)

        result = await _acquire_bilibili_subtitle(
            [{'lan': 'ai-zh', 'subtitle_url': 'https://cdn/old.json'}],
            1, 2, 'BV1abc123456', 600.0, tmp_path)

        assert result['success'] is False
        assert result['reason'] == 'subtitle_incomplete'
        assert calls == {'fetch': 3, 'refresh': 2}  # 第 3 次后放弃，不是 9 次

    @pytest.mark.asyncio
    async def test_retry_budget_stops_attempts(self, tmp_path, monkeypatch):
        """单轨累计耗时达预算即放弃——次数上限管不住 412 冷却带来的分钟级等待"""
        monkeypatch.setattr('services.downloader._BILI_SUBTITLE_MAX_ATTEMPTS', 9)
        monkeypatch.setattr('services.downloader._SUBTITLE_DEGRADED_MAX_STREAK', 99)
        monkeypatch.setattr('services.downloader._BILI_SUBTITLE_RETRY_BUDGET', 0.0)
        calls = {'fetch': 0, 'refresh': 0}

        async def fake_fetch(url, bvid=''):
            calls['fetch'] += 1
            return [{'from': 0, 'to': 5, 'content': 'x'}]

        def fake_refresh(aid, cid, bvid, lan):
            calls['refresh'] += 1
            return ['https://cdn/new.json']

        monkeypatch.setattr('services.downloader._fetch_subtitle_body', fake_fetch)
        monkeypatch.setattr('services.downloader._subtitle_retry_wait',
                            lambda _s: asyncio.sleep(0))
        monkeypatch.setattr('services.downloader._refresh_subtitle_urls', fake_refresh)

        result = await _acquire_bilibili_subtitle(
            [{'lan': 'ai-zh', 'subtitle_url': 'https://cdn/old.json'}],
            1, 2, 'BV1abc123456', 600.0, tmp_path)

        assert result['success'] is False
        assert result['reason'] == 'subtitle_incomplete'
        assert calls == {'fetch': 1, 'refresh': 0}  # 第 2 轮开始前就超预算

    @pytest.mark.asyncio
    async def test_incomplete_source_body_is_not_retried(self, tmp_path, monkeypatch):
        """条目不少但覆盖不足 = B站该视频字幕本身生成不全 → **一次都不重试**。

        实战教训（2026-09-21）：BV17V4y1S7i1 的 ai-zh 只有 477s/3101s，
        旧逻辑换链接重试 7 次、耗时数分钟，拿到的仍是同一份残缺内容。
        """
        calls = {'fetch': 0, 'refresh': 0}
        partial = [{'from': i * 5, 'to': i * 5 + 5, 'content': 'x'} for i in range(95)]  # 覆盖 475s

        async def fake_fetch(url, bvid=''):
            calls['fetch'] += 1
            return partial

        def fake_refresh(aid, cid, bvid, lan):
            calls['refresh'] += 1
            return ['https://cdn/new.json']

        monkeypatch.setattr('services.downloader._fetch_subtitle_body', fake_fetch)
        monkeypatch.setattr('services.downloader._subtitle_retry_wait',
                            lambda _s: asyncio.sleep(0))
        monkeypatch.setattr('services.downloader._refresh_subtitle_urls', fake_refresh)

        result = await _acquire_bilibili_subtitle(
            [{'lan': 'ai-zh', 'subtitle_url': 'https://cdn/a.json'}],
            1, 2, 'BV1abc123456', 3101.0, tmp_path)

        assert result['success'] is False
        assert result['reason'] == 'subtitle_incomplete'
        assert calls == {'fetch': 1, 'refresh': 0}  # 不再无谓重试

    @pytest.mark.asyncio
    async def test_falls_through_to_next_candidate_track(self, tmp_path, monkeypatch):
        """首选轨一直拿不到有效内容 → 自动换下一条候选轨"""
        monkeypatch.setattr('services.downloader._BILI_SUBTITLE_MAX_ATTEMPTS', 2)
        monkeypatch.setattr('services.downloader._refresh_subtitle_urls', lambda *a: [])
        monkeypatch.setattr('services.downloader._subtitle_retry_wait',
                            lambda _s: asyncio.sleep(0))
        full = self._full_body()

        async def fake_fetch(url, bvid=''):
            return [] if 'broken' in url else full

        monkeypatch.setattr('services.downloader._fetch_subtitle_body', fake_fetch)

        result = await _acquire_bilibili_subtitle(
            [{'lan': 'zh-CN', 'subtitle_url': 'https://cdn/broken.json'},
             {'lan': 'ai-zh', 'subtitle_url': 'https://cdn/good.json'}],
            1, 2, 'BV1abc123456', 600.0, tmp_path)

        assert result['success'] is True
        assert result['body_count'] == len(full)

    @pytest.mark.asyncio
    async def test_failure_when_all_candidates_unusable(self, tmp_path, monkeypatch):
        """全部候选轨都拿不到完整内容 → 失败（调用方转转录，宁缺勿错）"""
        monkeypatch.setattr('services.downloader._BILI_SUBTITLE_MAX_ATTEMPTS', 2)
        monkeypatch.setattr('services.downloader._refresh_subtitle_urls', lambda *a: [])
        monkeypatch.setattr('services.downloader._subtitle_retry_wait',
                            lambda _s: asyncio.sleep(0))

        async def fake_fetch(url, bvid=''):
            return []

        monkeypatch.setattr('services.downloader._fetch_subtitle_body', fake_fetch)

        result = await _acquire_bilibili_subtitle(
            [{'lan': 'ai-zh', 'subtitle_url': 'https://cdn/a.json'}],
            1, 2, 'BV1abc123456', 600.0, tmp_path)

        assert result['success'] is False
        assert result['reason'] == 'subtitle_incomplete'

    @pytest.mark.asyncio
    async def test_uses_best_effort_body_after_retries(self, tmp_path, monkeypatch):
        """硬校验通过但持续偏稀疏 → 重试耗尽后用覆盖最全的一份，而非直接放弃"""
        monkeypatch.setattr('services.downloader._BILI_SUBTITLE_MAX_ATTEMPTS', 2)
        monkeypatch.setattr('services.downloader._refresh_subtitle_urls', lambda *a: [])
        monkeypatch.setattr('services.downloader._subtitle_retry_wait',
                            lambda _s: asyncio.sleep(0))
        sparse = [{'from': i * 100, 'to': i * 100 + 10, 'content': 'x'} for i in range(5)]

        async def fake_fetch(url, bvid=''):
            return sparse

        monkeypatch.setattr('services.downloader._fetch_subtitle_body', fake_fetch)

        result = await _acquire_bilibili_subtitle(
            [{'lan': 'ai-zh', 'subtitle_url': 'https://cdn/a.json'}],
            1, 2, 'BV1abc123456', 500.0, tmp_path)

        assert result['success'] is True
        assert result['body_count'] == 5

    @pytest.mark.asyncio
    async def test_download_exception_is_retried(self, tmp_path, monkeypatch):
        """下载异常（链接 403/网络）也要重试，不能一次失败就放弃"""
        calls = {'n': 0}
        full = self._full_body()

        async def fake_fetch(url, bvid=''):
            calls['n'] += 1
            if calls['n'] == 1:
                raise RuntimeError('HTTP 403')
            return full

        monkeypatch.setattr('services.downloader._subtitle_retry_wait',
                            lambda _s: asyncio.sleep(0))
        monkeypatch.setattr('services.downloader._refresh_subtitle_urls', lambda *a: [])
        monkeypatch.setattr('services.downloader._fetch_subtitle_body', fake_fetch)

        result = await _acquire_bilibili_subtitle(
            [{'lan': 'ai-zh', 'subtitle_url': 'https://cdn/a.json'}],
            1, 2, 'BV1abc123456', 600.0, tmp_path)

        assert result['success'] is True
        assert calls['n'] == 2


class TestSubtitleUrlRefresh:
    """重试取链：换新 auth_key + 同 lan 多条链接（B站字幕只有 player/v2 一条真源）"""

    def test_urls_for_lan_filters_and_normalizes(self):
        tracks = [
            {'lan': 'zh-CN', 'subtitle_url': '//cdn/a.json'},
            {'lan': 'ai-zh', 'subtitle_url': 'https://cdn/b.json'},
            {'lan': 'zh-CN', 'subtitle_url': 'https://cdn/c.json'},
        ]
        assert _urls_for_lan(tracks, 'ZH-cn') == ['https://cdn/a.json', 'https://cdn/c.json']
        assert _urls_for_lan(tracks, 'ai-zh') == ['https://cdn/b.json']
        assert _urls_for_lan(None, 'zh-CN') == []
        assert _dedupe_urls(['a', '', 'a', 'b']) == ['a', 'b']

    def test_refresh_returns_fresh_urls_for_lan(self, monkeypatch):
        """刷新只取同 lan 的链接并去重（其它 lan 不带回）"""
        monkeypatch.setattr(
            'services.downloader._fetch_subtitles_via_player_v2',
            lambda aid, cid, bvid: ({'subtitles': [
                {'lan': 'ai-zh', 'subtitle_url': '//cdn/player.json'},
                {'lan': 'zh-CN', 'subtitle_url': 'https://cdn/cc.json'},
                {'lan': 'ai-zh', 'subtitle_url': 'https://cdn/player.json'},
            ]}, 0, True))

        assert _refresh_subtitle_urls(1, 2, 'BV1abc123456', 'ai-zh') == \
            ['https://cdn/player.json']

    def test_refresh_returns_empty_when_source_fails(self, monkeypatch):
        monkeypatch.setattr('services.downloader._fetch_subtitles_via_player_v2',
                            lambda aid, cid, bvid: ({}, 0, False))
        assert _refresh_subtitle_urls(1, 2, 'BV1abc123456', 'ai-zh') == []

    @pytest.mark.asyncio
    async def test_retry_with_fresh_url_gets_correct_body(self, tmp_path, monkeypatch):
        """旧链接的字幕是旧内容（覆盖 44s / 视频 600s）→ 换新链接取回正确字幕"""
        monkeypatch.setattr('services.downloader._BILI_SUBTITLE_MAX_ATTEMPTS', 2)
        monkeypatch.setattr('services.downloader._subtitle_retry_wait',
                            lambda _s: asyncio.sleep(0))
        stale = [{'from': 0, 'to': 44, 'content': '旧字幕'}]
        correct = [{'from': i * 5, 'to': i * 5 + 5, 'content': '对'} for i in range(120)]

        async def fake_fetch(url, bvid=''):
            return stale if 'stale' in url else correct

        monkeypatch.setattr('services.downloader._fetch_subtitle_body', fake_fetch)
        monkeypatch.setattr('services.downloader._refresh_subtitle_urls',
                            lambda *a: ['https://cdn/fresh.json'])

        result = await _acquire_bilibili_subtitle(
            [{'lan': 'zh-CN', 'subtitle_url': 'https://cdn/stale.json'}],
            1, 2, 'BV1abc123456', 600.0, tmp_path)

        assert result['success'] is True
        assert result['body_count'] == 120


class TestExtractBilibiliSubtitlesEndToEnd:
    """extract_bilibili_subtitles 端到端（此前零覆盖）：不依赖第三方库的单一主路径"""

    BILI_URL = 'https://www.bilibili.com/video/BV1abc123456'

    @staticmethod
    def _stub_meta(monkeypatch, info=None):
        monkeypatch.setattr('services.downloader.load_cookies', lambda: {'SESSDATA': 's'})
        monkeypatch.setattr(
            'services.downloader._fetch_video_info_http',
            lambda bvid: info if info is not None
            else {'aid': 1, 'cid': 2, 'title': '标题', 'duration': 600})

    @staticmethod
    def _stub_ytdlp(monkeypatch):
        called = {'n': 0}

        async def fake_ytdlp(*args, **kwargs):
            called['n'] += 1
            return {'success': False, 'message': 'ytdlp 兜底被调用'}

        monkeypatch.setattr('services.downloader._extract_bilibili_subtitles_ytdlp', fake_ytdlp)
        return called

    @pytest.mark.asyncio
    async def test_no_third_party_lib_no_downgrade_to_ytdlp(self, tmp_path, monkeypatch):
        """库缺失时走自研 HTTP 路径并成功拿到字幕，绝不降级到 yt-dlp（回归锁）"""
        self._stub_meta(monkeypatch)
        monkeypatch.setattr(
            'services.downloader._fetch_subtitles_via_player_v2',
            lambda aid, cid, bvid: ({'subtitles': [
                {'lan': 'ai-zh', 'ai_status': 2, 'subtitle_url': '//cdn/a.json'}]}, 600000, True))
        body = [{'from': i, 'to': i + 1, 'content': 'x'} for i in range(600)]

        async def fake_fetch(url, bvid=''):
            return body

        monkeypatch.setattr('services.downloader._fetch_subtitle_body', fake_fetch)
        called = self._stub_ytdlp(monkeypatch)

        result = await extract_bilibili_subtitles(self.BILI_URL, tmp_path)

        assert result['success'] is True
        assert result['title'] == '标题'
        assert called['n'] == 0
        srt_text = (tmp_path / 'bilibili_subtitle.srt').read_text('utf-8')
        assert srt_text.count('-->') == 600

    @pytest.mark.asyncio
    async def test_confirmed_no_subtitle_skips_ytdlp(self, tmp_path, monkeypatch):
        """接口正常响应但无字幕 → 直接判无字幕，不白跑 yt-dlp"""
        self._stub_meta(monkeypatch)
        monkeypatch.setattr(
            'services.downloader._fetch_subtitles_via_player_v2',
            lambda aid, cid, bvid: ({'subtitles': []}, 600000, True))
        called = self._stub_ytdlp(monkeypatch)

        result = await extract_bilibili_subtitles(self.BILI_URL, tmp_path)

        assert result['success'] is False
        assert result['reason'] == 'no_subtitle'
        assert called['n'] == 0

    @pytest.mark.asyncio
    async def test_metadata_unavailable_falls_back_to_ytdlp(self, tmp_path, monkeypatch):
        """视频信息都拿不到（风控/网络）才转 yt-dlp，且此时没有时长可供校验"""
        self._stub_meta(monkeypatch, info={})
        seen = {}

        async def fake_ytdlp(url, output_dir, sio=None, job_id='', video_duration=0.0):
            seen['duration'] = video_duration
            return {'success': False, 'message': 'ytdlp'}

        monkeypatch.setattr('services.downloader._extract_bilibili_subtitles_ytdlp', fake_ytdlp)

        result = await extract_bilibili_subtitles(self.BILI_URL, tmp_path)

        assert result['success'] is False
        assert seen['duration'] == 0.0

    @pytest.mark.asyncio
    async def test_quota_banned_track_api_forwards_duration_to_ytdlp(self, tmp_path, monkeypatch):
        """轨接口被风控（api_ok=False）转 yt-dlp 时必须把已知时长传下去，供其做覆盖校验"""
        self._stub_meta(monkeypatch)
        monkeypatch.setattr(
            'services.downloader._fetch_subtitles_via_player_v2',
            lambda aid, cid, bvid: ({}, 600000, False))
        seen = {}

        async def fake_ytdlp(url, output_dir, sio=None, job_id='', video_duration=0.0):
            seen['duration'] = video_duration
            return {'success': False, 'message': 'ytdlp'}

        monkeypatch.setattr('services.downloader._extract_bilibili_subtitles_ytdlp', fake_ytdlp)

        await extract_bilibili_subtitles(self.BILI_URL, tmp_path)

        assert seen['duration'] == 600.0


class TestSrtFallbackValidation:
    """yt-dlp 兜底路径的 SRT 解析与覆盖校验（此前只判 50 字节）"""

    def test_parse_srt_time(self):
        assert _parse_srt_time('00:01:02,500') == 62.5
        assert _parse_srt_time('01:00:00,000') == 3600.0
        assert _parse_srt_time('00:00:05,000 align:start') == 5.0
        assert _parse_srt_time('bad') is None
        assert _parse_srt_time('') is None

    def test_srt_to_entries_feeds_coverage_stats(self):
        text = ("1\n00:00:00,000 --> 00:00:05,000\n甲\n\n"
                "2\n00:01:00,000 --> 00:01:10,000\n乙\n")
        entries = _srt_to_entries(text)
        assert entries == [{'from': 0.0, 'to': 5.0}, {'from': 60.0, 'to': 70.0}]
        assert _subtitle_body_stats(entries) == (2, 70.0)

    def test_subtitle_file_lan_and_ranking(self, tmp_path):
        cc_simplified = tmp_path / 'v.zh-CN.srt'
        cc_traditional = tmp_path / 'v.zh-TW.srt'
        ai = tmp_path / 'v.ai-zh.srt'
        en = tmp_path / 'v.en.srt'
        for path in (cc_simplified, cc_traditional, ai, en):
            path.write_text('x', encoding='utf-8')

        ranked = sorted([en, ai, cc_traditional, cc_simplified], key=_rank_subtitle_file)

        assert [p.name for p in ranked] == \
            ['v.zh-CN.srt', 'v.zh-TW.srt', 'v.en.srt', 'v.ai-zh.srt']
        assert _subtitle_file_lan(ai) == 'ai-zh'
        assert _subtitle_file_lan(cc_simplified) == 'zh-cn'

    @pytest.mark.asyncio
    async def test_rejects_srt_whose_coverage_is_too_short(self, tmp_path, monkeypatch):
        """覆盖 44s / 视频 600s 的 srt 必须被丢弃（旧代码只看 ≥50 字节就放行）"""
        def fake_run(cmd, capture_output, timeout):
            (tmp_path / 'video.ai-zh.srt').write_text(
                '1\n00:00:00,000 --> 00:00:44,000\n只覆盖44秒但字节数够\n', encoding='utf-8')
            return SimpleNamespace(returncode=0, stderr=b'')

        monkeypatch.setattr('services.downloader.subprocess.run', fake_run)
        monkeypatch.setattr('services.downloader.load_cookies', lambda: {})

        result = await _extract_bilibili_subtitles_ytdlp(
            'https://www.bilibili.com/video/BV1abc123456', tmp_path, video_duration=600.0)

        assert result['success'] is False

    @pytest.mark.asyncio
    async def test_accepts_full_coverage_and_prefers_simplified_cc(self, tmp_path, monkeypatch):
        """覆盖完整时通过，且简体 CC 优先于繁体（旧代码按 mtime 随机挑）"""
        body = ''.join(
            f'{i + 1}\n{_format_srt_time(i)} --> {_format_srt_time(i + 1)}\n行\n\n'
            for i in range(300)
        )

        def fake_run(cmd, capture_output, timeout):
            (tmp_path / 'video.zh-TW.srt').write_text(body, encoding='utf-8')
            (tmp_path / 'video.zh-CN.srt').write_text(body, encoding='utf-8')
            return SimpleNamespace(returncode=0, stderr=b'')

        monkeypatch.setattr('services.downloader.subprocess.run', fake_run)
        monkeypatch.setattr('services.downloader.load_cookies', lambda: {})

        result = await _extract_bilibili_subtitles_ytdlp(
            'https://www.bilibili.com/video/BV1abc123456', tmp_path, video_duration=300.0)

        assert result['success'] is True
        assert result['srt_path'].name == 'video.zh-CN.srt'


class TestBiliRiskControlAndBackoff:
    """B站风控冷却 + 字幕递增退避（2026-09-21 批量成功率加固）

    背景：批量日志显示每个视频 412、且同一视频 2 秒内连撞两次；业界实战结论是
    "限流是递增惩罚，间隔必须递增"。这两组用例锁定该行为，防止回退成固定短间隔。
    """

    def test_retry_delay_increases_then_caps(self):
        """首次不等待；随后递增；封顶后不再增长（抖动上限 ±25%）"""
        assert _subtitle_retry_delay(1) == 0.0
        assert 3.75 <= _subtitle_retry_delay(2) <= 6.25      # 基准 5s
        assert 6.0 <= _subtitle_retry_delay(3) <= 10.0       # 基准 8s
        assert _subtitle_retry_delay(50) <= _BILI_SUBTITLE_RETRY_MAX * 1.25

    def test_risk_streak_escalates_to_long_cooldown(self, monkeypatch):
        """连续 412 达到阈值 → 冷却升级为长冷却"""
        monkeypatch.setattr('services.downloader._BILI_RISK_COOLDOWN', 1.0)
        monkeypatch.setattr('services.downloader._BILI_RISK_LONG_COOLDOWN', 99.0)
        for _ in range(_BILI_RISK_STREAK_THRESHOLD - 1):
            assert note_bili_risk_control() == 1.0
        assert note_bili_risk_control() == 99.0
        streak, remain = bili_risk_snapshot()
        assert streak == _BILI_RISK_STREAK_THRESHOLD
        assert remain > 0

    def test_success_resets_risk_streak(self):
        """任一接口正常响应 → 连续 412 计数清零"""
        note_bili_risk_control()
        note_bili_risk_control()
        assert bili_risk_snapshot()[0] == 2
        note_bili_api_success()
        assert bili_risk_snapshot()[0] == 0

    def test_412_marks_risk_control_end_to_end(self, monkeypatch):
        """接口返回 -412 → 全局冷却被激活（后续 B站请求会先等待）"""
        class FakeResponse:
            status_code = 200

            def json(self):
                return {'code': -412, 'message': 'request was banned'}

        monkeypatch.setattr('services.downloader.load_cookies', lambda: {})
        monkeypatch.setattr('services.downloader._throttle_bili_api', lambda: None)
        monkeypatch.setattr('services.downloader.httpx.get',
                            lambda url, headers, timeout: FakeResponse())

        _fetch_subtitles_via_player_v2(1, 2, 'BV1abc123456')

        streak, remain = bili_risk_snapshot()
        assert streak >= 1
        assert remain > 0

    def test_cooldown_window_actually_waits(self, monkeypatch):
        """冷却窗内必须先等待——否则等于在惩罚期继续敲门"""
        monkeypatch.setattr('services.downloader._BILI_RISK_COOLDOWN_UNTIL',
                            time.time() + 0.05)
        started = time.time()
        _wait_bili_risk_cooldown()
        assert time.time() - started >= 0.04


# ============ B2：frozen(打包版) 的 yt-dlp 调用必须真的超时（2026-10-13） ============
# 回归症状：getattr(sys,'frozen',False) 为真时走 _yt_dlp.main() 分支，该分支**完全不消费
# timeout**（只有非 frozen 的 subprocess.run 消费它）。项目以 MediaSense.spec 打包发行，
# 实际用户跑的就是这个分支 → yt-dlp 遇 412 重试循环/半开连接即长期不返回 →
# 「下载超时(600s)」「字幕抓取超时(120s)」提示永不出现，任务永久挂住并一直占着
# 并发信号量（MAX_CONCURRENT_JOBS=2 → 挂 2 个整站排队卡死）。

class TestFrozenYtdlpTimeout:
    """装一个会 sleep 的假 yt_dlp 模块，验证 timeout 真的能打断等待。"""

    @staticmethod
    def _install_fake_yt_dlp(monkeypatch, fake_main):
        import sys as _sys
        import types
        mod = types.ModuleType('yt_dlp')
        mod.main = fake_main
        monkeypatch.setitem(_sys.modules, 'yt_dlp', mod)
        monkeypatch.setattr(downloader.sys, 'frozen', True, raising=False)

    def test_hanging_main_raises_timeout_expired(self, monkeypatch):
        def slow_main(args):
            # 模拟 yt-dlp 卡死。★ 输出必须写在超时**之前**：本用例留下的僵尸线程
            # （Python 线程不可杀）会活过本用例，而 pytest 在用例之间会替换 sys.stdout，
            # 僵尸醒来后写的那一句会落进**下一条**用例的 capsys 缓冲（已实测复现，
            # 与被测实现无关）。hang 由 30s 收到 3s：仍远大于 timeout=1，同时不让
            # 下一条用例为等这把锁白等近 30s。
            print('[download] 正在下载…')
            time.sleep(3)  # 模拟 yt-dlp 卡死

        self._install_fake_yt_dlp(monkeypatch, slow_main)
        started = time.time()
        with pytest.raises(subprocess.TimeoutExpired):
            downloader._run_ytdlp(['--skip-download', 'https://x'], timeout=1)
        assert time.time() - started < 10, 'frozen 分支没有真正消费 timeout'

    def test_fast_main_returns_compat_result(self, monkeypatch, capsys):
        """未超时时行为不变：SystemExit 码与 stdout/stderr 原样带回"""

        def quick_main(args):
            print('[download] ok')
            raise SystemExit(0)

        self._install_fake_yt_dlp(monkeypatch, quick_main)
        result = downloader._run_ytdlp(['--skip-download', 'https://x'], timeout=30)
        assert result.returncode == 0
        assert b'[download] ok' in result.stdout
        assert capsys.readouterr().out == '', 'yt-dlp 输出泄漏到进程 stdout'

    def test_main_exception_is_reraised(self, monkeypatch):
        def bad_main(args):
            raise RuntimeError('yt-dlp 内部炸了')

        self._install_fake_yt_dlp(monkeypatch, bad_main)
        with pytest.raises(RuntimeError, match='yt-dlp 内部炸了'):
            downloader._run_ytdlp(['--skip-download', 'https://x'], timeout=30)


# ============ P0-3：frozen 超时后进程级 stdout 被永久损坏（2026-10-13） ============
# 回归症状：锁由调用方持有，TimeoutExpired 的 raise 在 with 块内 → 锁先于僵尸释放，
# 而僵尸仍在 _yt_dlp.main() 里、仍把 sys.stdout 指向自己的 wrapper。紧接着的第二次
# 调用会与僵尸交错：捕获到僵尸的 wrapper 当 old_out；僵尸结束时把 sys.stdout 顶回真实
# stdout → 第二次调用的重定向被顶掉（缓冲不完整）；第二次调用结束又把 sys.stdout 指回
# 已 detach 的僵尸 wrapper → 此后进程内任何 print() 永久 ValueError。
# 现在锁由 worker 自己持有，调用方只等一个 per-call 完成事件，拿不到锁就干净超时。

class TestFrozenYtdlpStdoutIntegrity:
    """超时 → 立即再调一次 → 僵尸在中途结束：缓冲完整 + 进程 stdout 仍可写。"""

    @staticmethod
    def _install_fake_yt_dlp(monkeypatch, fake_main):
        import types
        mod = types.ModuleType('yt_dlp')
        mod.main = fake_main
        monkeypatch.setitem(sys.modules, 'yt_dlp', mod)
        monkeypatch.setattr(downloader.sys, 'frozen', True, raising=False)

    def test_timeout_then_retry_never_corrupts_process_stdout(self, monkeypatch, capsys):
        entry_stdout = sys.stdout
        second_inside = threading.Event()   # 第二次调用已进入 fake_main（stdio 已接管）
        release_zombie = threading.Event()  # 放卡死的第一次调用退出
        b_printed = threading.Event()       # 第二次调用的标记内容已写出
        state = {'n': 0}

        def fake_main(args):
            state['n'] += 1
            if state['n'] == 1:
                print('[yt-dlp] A1')
                # 卡死：等 sequencer 放行；最多挂 2 秒，保证两种实现下都不会死锁
                release_zombie.wait(2.0)
                return
            # 第二次调用：先通知「我已接管 stdio」，等僵尸退出后（它会还原
            # sys.stdout 并 detach 自己的 wrapper）再打印 —— 这正是危险的交错窗口。
            second_inside.set()
            time.sleep(0.2)
            for mark in ('B1', 'B2', 'B3'):
                print(f'[yt-dlp] {mark}')
            b_printed.set()
            raise SystemExit(0)

        def sequencer():
            # 旧实现：第二次调用立刻拿到锁并接管 sys.stdout → 此时放僵尸退出。
            # 新实现：第二次调用卡在等锁（没接管 stdio），本线程等满 5 秒不做事，
            # 由僵尸自己在 2 秒上限后退出。
            second_inside.wait(5.0)
            time.sleep(0.05)
            release_zombie.set()

        self._install_fake_yt_dlp(monkeypatch, fake_main)
        threading.Thread(target=sequencer, name='sequencer', daemon=True).start()
        try:
            # 第一次调用：卡死 → 必须抛标准超时异常
            with pytest.raises(subprocess.TimeoutExpired):
                downloader._run_ytdlp(['--skip-download', 'https://x/1'], timeout=1)

            # 紧接着立即再调一次（僵尸此刻仍在跑）
            result = downloader._run_ytdlp(['--skip-download', 'https://x/2'], timeout=30)

            # (a) 第二次调用返回的 stdout 缓冲完整：三条标记都在、顺序不变
            out = result.stdout
            assert b_printed.is_set(), '第二次调用未真正跑完'
            assert out.count(b'[yt-dlp] B') == 3, f'yt-dlp 输出不完整: {out!r}'
            assert b'B1' in out and b'B2' in out and b'B3' in out
            assert out.index(b'B1') < out.index(b'B2') < out.index(b'B3')
            # 输出没有漏进进程 stdout（漏出去说明重定向被僵尸顶掉了）
            assert capsys.readouterr().out == ''

            # (b) 进程级 stdout 仍可写：既没被换掉，也没停在已 detach 的 wrapper 上
            assert sys.stdout is entry_stdout, 'sys.stdout 被僵尸/第二次调用留在了别的对象上'
            sys.stdout.write('[probe-stdout-alive]')
            sys.stdout.flush()

            # 哨兵 wrapper：write()+flush() 必须不抛 ValueError（底层 buffer 已 detach 时会抛）
            sentinel = io.BytesIO()
            wrapper = io.TextIOWrapper(sentinel, encoding='utf-8')
            try:
                wrapper.write('[sentinel-ok]')
                wrapper.flush()
            except ValueError as exc:
                raise AssertionError(f'哨兵 wrapper 不可写（stdio 已损坏）: {exc}')
            assert '[sentinel-ok]' in sentinel.getvalue().decode('utf-8')
        finally:
            release_zombie.set()
            sys.stdout = entry_stdout  # 防止旧实现下损坏态污染后续测试输出
            time.sleep(0.05)


# ============ B8：临时 cookie 文件在异常/取消路径也必须删除（2026-10-13） ============
# 回归症状：删除语句只在「成功」与「走完循环」两条路径上；协程被取消
# （CancelledError 是 BaseException，`except Exception` 抓不到）时明文 SESSDATA
# 留在 DATA_DIR。

class TestBilibiliCookieCleanup:

    @staticmethod
    def _cookie_file(data_dir):
        return data_dir / '.bilibili_cookies.txt'

    @pytest.fixture
    def cookie_env(self, tmp_path, monkeypatch):
        data_dir = tmp_path / 'data'
        data_dir.mkdir()
        out_dir = tmp_path / 'job'
        out_dir.mkdir()
        monkeypatch.setattr(downloader, 'DATA_DIR', data_dir)
        monkeypatch.setattr(downloader, 'load_cookies', lambda: {'SESSDATA': 'plain-secret'})
        monkeypatch.setattr(downloader, '_ensure_buvid', lambda: {'buvid3': 'B'})
        return data_dir, out_dir

    @pytest.mark.asyncio
    async def test_cancelled_does_not_leak_plaintext_cookie(self, cookie_env, monkeypatch):
        data_dir, out_dir = cookie_env

        def boom(args, **kwargs):
            raise asyncio.CancelledError()

        monkeypatch.setattr(downloader, '_run_ytdlp', boom)
        with pytest.raises(asyncio.CancelledError):
            await downloader._extract_bilibili_subtitles_ytdlp(
                'https://www.bilibili.com/video/BV1xx411c7mD', out_dir)
        assert not self._cookie_file(data_dir).exists(), '取消后明文 SESSDATA 残留'

    @pytest.mark.asyncio
    async def test_uncaught_exception_does_not_leak_cookie(self, cookie_env, monkeypatch):
        data_dir, out_dir = cookie_env

        async def boom(*a, **kw):
            raise RuntimeError('抓取过程炸了')

        monkeypatch.setattr(downloader, '_bili_ytdlp_subs', boom)
        with pytest.raises(RuntimeError):
            await downloader._extract_bilibili_subtitles_ytdlp(
                'https://www.bilibili.com/video/BV1xx411c7mD', out_dir)
        assert not self._cookie_file(data_dir).exists(), '异常路径明文 SESSDATA 残留'

    @pytest.mark.asyncio
    async def test_cookie_deleted_on_normal_failure(self, cookie_env, monkeypatch):
        data_dir, out_dir = cookie_env
        monkeypatch.setattr(
            downloader, '_run_ytdlp',
            lambda args, **kw: SimpleNamespace(returncode=1, stdout=b'', stderr=b'412'))
        result = await downloader._extract_bilibili_subtitles_ytdlp(
            'https://www.bilibili.com/video/BV1xx411c7mD', out_dir)
        assert result['success'] is False
        assert not self._cookie_file(data_dir).exists()

    @pytest.mark.asyncio
    async def test_cookie_deleted_on_success(self, cookie_env, monkeypatch):
        data_dir, out_dir = cookie_env
        body = (
            '1\n00:00:00,000 --> 00:01:00,000\n'
            '这是一条足够长的中文字幕内容用于通过时间覆盖校验\n\n'
        )
        state = {'n': 0}

        def fake(args, **kw):
            # 第一次调用时产出字幕（模拟 yt-dlp 写盘）
            state['n'] += 1
            if state['n'] == 1:
                (out_dir / '测试标题.srt').write_text(body, encoding='utf-8')
            return SimpleNamespace(returncode=0, stdout=b'', stderr=b'')

        monkeypatch.setattr(downloader, '_run_ytdlp', fake)
        result = await downloader._extract_bilibili_subtitles_ytdlp(
            'https://www.bilibili.com/video/BV1xx411c7mD', out_dir, video_duration=60.0)
        assert result['success'] is True
        assert not self._cookie_file(data_dir).exists()
