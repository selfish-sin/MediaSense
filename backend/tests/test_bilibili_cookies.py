"""
bilibili_cookies B站 Cookie 管理测试
"""
import pytest
import json
from unittest.mock import patch
from pathlib import Path
from urllib.parse import urlencode

import services.bilibili_cookies as bc
from routers.bilibili import _cookies_from_headers, _cookies_from_url, _url_shape


@pytest.fixture(autouse=True)
def _reset_global():
    bc._bilibili_cookies.clear()
    yield
    bc._bilibili_cookies.clear()


class TestLoadCookies:
    def test_empty_no_file(self):
        with patch.object(Path, "exists", return_value=False):
            bc._bilibili_cookies.clear()
            result = bc.load_cookies()
            assert result is None

    def test_from_memory(self):
        bc._bilibili_cookies["test"] = "val"
        result = bc.load_cookies()
        assert result == {"test": "val"}

    def test_from_file(self, tmp_path):
        bc._bilibili_cookies.clear()
        cookie_file = tmp_path / "cookies.json"
        cookie_file.write_text(json.dumps({"a": "b"}), encoding="utf-8")
        with patch("services.bilibili_cookies.BILIBILI_COOKIE_FILE", cookie_file):
            result = bc.load_cookies()
            assert result == {"a": "b"}

    def test_corrupt_file(self, tmp_path):
        bc._bilibili_cookies.clear()
        cookie_file = tmp_path / "cookies.json"
        cookie_file.write_text("not json", encoding="utf-8")
        with patch("services.bilibili_cookies.BILIBILI_COOKIE_FILE", cookie_file):
            result = bc.load_cookies()
            assert result is None


class TestSaveCookies:
    def test_saves_to_file(self, tmp_path):
        bc._bilibili_cookies.clear()
        cookie_file = tmp_path / "cookies.json"
        with patch("services.bilibili_cookies.BILIBILI_COOKIE_FILE", cookie_file):
            bc.save_cookies({"key": "val"})
            assert cookie_file.exists()
            saved = json.loads(cookie_file.read_text("utf-8"))
            assert saved["key"] == "val"


class TestUpdateCookies:
    def test_updates_both(self, tmp_path):
        bc._bilibili_cookies.clear()
        bc._bilibili_cookies["existing"] = "old"
        cookie_file = tmp_path / "cookies.json"
        with patch("services.bilibili_cookies.BILIBILI_COOKIE_FILE", cookie_file):
            bc.update_cookies({"new": "data"}, refresh_token="rft")
        assert bc._bilibili_cookies["new"] == "data"
        assert bc._bilibili_cookies["refresh_token"] == "rft"

    def test_no_refresh_token(self, tmp_path):
        bc._bilibili_cookies.clear()
        cookie_file = tmp_path / "cookies.json"
        with patch("services.bilibili_cookies.BILIBILI_COOKIE_FILE", cookie_file):
            bc.update_cookies({"new": "data"})
        assert bc._bilibili_cookies["new"] == "data"
        assert "refresh_token" not in bc._bilibili_cookies


class TestClearCookies:
    def test_clears_memory_and_file(self, tmp_path):
        bc._bilibili_cookies["a"] = "b"
        cookie_file = tmp_path / "cookies.json"
        cookie_file.write_text(json.dumps({"x": "y"}), encoding="utf-8")
        with patch("services.bilibili_cookies.BILIBILI_COOKIE_FILE", cookie_file):
            bc.clear_cookies()
            assert bc._bilibili_cookies == {}
            assert not cookie_file.exists()


class TestGetStatus:
    def test_logged_in(self):
        bc._bilibili_cookies["a"] = "b"
        status = bc.get_status()
        assert status["logged_in"] is True
        assert status["cookies_count"] == 1

    def test_not_logged_in(self):
        bc._bilibili_cookies.clear()
        status = bc.get_status()
        assert status["logged_in"] is False
        assert status["cookies_count"] == 0


class TestParseSessdataExpiry:
    """★ 2026-11-01：真实 SESSDATA 是 3 段 `<token>,<expires>,<hash>`。

    旧实现要求 `len(parts) == 2` ⇒ 对真实 cookie 恒返回 None，"过期检测"从上线起
    就没生效过（实测 expires_at 永远 None）。这组用例把三种形态都钉死。
    """

    def test_three_segment_real_format(self):
        # 真实格式：token,expires(秒),hash —— 取第 2 段的秒级时间戳
        assert bc._parse_sessdata_expiry('47cfe0be,1800459426,b1f4b*72Cj') == 1800459426.0

    def test_two_segment_legacy_format(self):
        assert bc._parse_sessdata_expiry('token,1800459426') == 1800459426.0

    def test_millisecond_magnitude_normalized(self):
        # 13 位毫秒量级 → 折回秒
        assert bc._parse_sessdata_expiry('t,1800459426000,h') == 1800459426.0

    def test_garbage_returns_none(self):
        assert bc._parse_sessdata_expiry('') is None
        assert bc._parse_sessdata_expiry('no-digits-here') is None

    def test_status_reports_real_expiry(self):
        bc._bilibili_cookies['SESSDATA'] = 'tok,1800459426,hash'
        status = bc.get_status()
        assert status['expires_at'] == 1800459426.0
        assert status['sessdata_expired'] is False


class _FakeHeaders:
    """只提供 httpx.Headers.get_list 这一段的测试替身。"""

    def __init__(self, values):
        self._values = values

    def get_list(self, name):
        assert name == 'set-cookie'
        return self._values


class TestQrLoginCookieExtraction:
    """★ 2026-12-04：扫码成功但存 0 个 cookie 的回归锁。

    真实日志三次 `code=0` + `从URL提取到 0 个cookie`，旧实现只解析顶层 query。
    新实现兼容：顶层 query / fragment / 嵌套跳转 URL / Set-Cookie 响应头。
    """

    def test_flat_query(self):
        url = ('https://passport.biligame.com/crossDomain?DedeUserID=123'
               '&SESSDATA=tok%2C1800000000%2Cabc&bili_jct=jwt&sid=sid')
        assert _cookies_from_url(url) == {
            'DedeUserID': '123', 'SESSDATA': 'tok,1800000000,abc',
            'bili_jct': 'jwt', 'sid': 'sid',
        }

    def test_nested_redirect_url(self):
        inner = ('https://passport.biligame.com/crossDomain?'
                 'SESSDATA=tok%2C1800000000%2Cabc&bili_jct=jwt')
        outer = 'https://account.bilibili.com/auth?' + urlencode({'url': inner, 'from': 'web'})
        cookies = _cookies_from_url(outer)
        assert cookies['SESSDATA'] == 'tok,1800000000,abc'
        assert cookies['bili_jct'] == 'jwt'
        assert 'refresh_token' not in cookies

    def test_fragment_params(self):
        url = 'https://passport.biligame.com/crossDomain#DedeUserID=123&SESSDATA=tok'
        assert _cookies_from_url(url) == {'DedeUserID': '123', 'SESSDATA': 'tok'}

    def test_set_cookie_header_keeps_commas_in_sessdata(self):
        headers = _FakeHeaders([
            'SESSDATA=tok,1800000000,abc; Path=/; HttpOnly',
            'bili_jct=jwt; Path=/',
            'buvid3=not-a-login-cookie; Path=/',
        ])
        assert _cookies_from_headers(headers) == {
            'SESSDATA': 'tok,1800000000,abc', 'bili_jct': 'jwt',
        }

    def test_url_shape_never_contains_values(self):
        url = ('https://account.bilibili.com/auth?url=https%3A%2F%2Fpassport.biligame.com'
               '%2FcrossDomain%3FSESSDATA%3DTOP_SECRET%26bili_jct%3DJWT_SECRET')
        shape = _url_shape(url)
        assert shape['host'] == 'account.bilibili.com'
        assert 'url' in shape['query_keys']
        assert 'TOP_SECRET' not in json.dumps(shape)
        assert 'JWT_SECRET' not in json.dumps(shape)
