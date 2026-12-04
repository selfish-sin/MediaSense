"""
YouTube Tool V2 - B站登录路由
使用统一的 bilibili_cookies 模块管理 cookie
"""
import asyncio
import logging
from typing import Dict
from urllib.parse import urlparse, parse_qs, unquote

import requests
import httpx
from fastapi import APIRouter

from services.bilibili_cookies import update_cookies, clear_cookies, get_status

logger = logging.getLogger(__name__)
router = APIRouter()

# 最简请求头（对齐v1版，太多头反而触发B站风控）
BILIBILI_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
}

# 只有这些字段是登录态 Cookie；refresh_token 是续期凭证，走独立字段保存、绝不发成 Cookie
_LOGIN_COOKIE_KEYS = ('SESSDATA', 'bili_jct', 'DedeUserID', 'DedeUserID__ckMd5', 'sid')
_MAX_REDIRECT_DEPTH = 4


def _add_login_cookie(target: Dict[str, str], key: str, value: str, *, do_unquote: bool = False) -> None:
    """只收登录态字段，且绝不覆盖先取到的值（响应头优先于 URL）。"""
    if key in _LOGIN_COOKIE_KEYS and value and key not in target:
        target[key] = unquote(value.strip().strip('"')) if do_unquote else value


def _cookies_from_headers(headers) -> Dict[str, str]:
    """从 poll 响应的 Set-Cookie 头取凭证（B站新版流程的可靠来源）。

    手工拆 `;` 而不用 SimpleCookie：SESSDATA 的值本身含逗号
    (`token,expires,hash`)，SimpleCookie 会把它当属性分隔符截掉。
    """
    cookies: Dict[str, str] = {}
    for raw in headers.get_list('set-cookie'):
        head = raw.split(';', 1)[0]
        if '=' not in head:
            continue
        key, value = head.split('=', 1)
        _add_login_cookie(cookies, key.strip(), value, do_unquote=True)
    return cookies


def _cookies_from_url(url: str, depth: int = 0) -> Dict[str, str]:
    """从回调 URL 取凭证：兼容顶层 query、fragment 和嵌套跳转参数。

    B站的 `data.url` 形态不唯一（社区文档记 crossDomain 直跳，实测也会见到
    `account.bilibili.com` 这类中间跳转页）。只解析顶层 query 会对嵌套形态
    返回 0 个 Cookie（2026-12-04 三次扫码实测）；凭证同时一定在 Set-Cookie 里。
    """
    cookies: Dict[str, str] = {}
    if not url or depth > _MAX_REDIRECT_DEPTH:
        return cookies
    try:
        parsed = urlparse(url)
    except ValueError:
        return cookies
    for part in (parsed.query, parsed.fragment):
        if not part:
            continue
        for key, values in parse_qs(part, keep_blank_values=True).items():
            for value in values:
                _add_login_cookie(cookies, key, value)
                # parse_qs 已把 %3A%2F%2F 解回来；嵌套 URL / 相对跳转都再钻一层
                if value.startswith(('http://', 'https://', '/')) or 'crossDomain' in value:
                    for nested_key, nested_value in _cookies_from_url(value, depth + 1).items():
                        cookies.setdefault(nested_key, nested_value)
    return cookies


def _url_shape(url: str) -> Dict[str, object]:
    """诊断用的脱敏结构：只留 host/path 和参数名，绝不写参数值。"""
    if not url:
        return {'host': '', 'path': '', 'query_keys': [], 'fragment_keys': []}
    try:
        parsed = urlparse(url)
        return {
            'host': parsed.netloc,
            'path': parsed.path,
            'query_keys': sorted(parse_qs(parsed.query, keep_blank_values=True)),
            'fragment_keys': sorted(parse_qs(parsed.fragment, keep_blank_values=True)),
        }
    except ValueError:
        return {'host': '', 'path': '', 'query_keys': [], 'fragment_keys': []}


@router.get("/qr")
async def get_bilibili_qr():
    """获取B站登录二维码（完全对齐v1版requests实现）"""
    try:
        # 对齐v1：用同步 requests，包装成异步避免阻塞事件循环
        def _do():
            return requests.get(
                "https://passport.bilibili.com/x/passport-login/web/qrcode/generate",
                headers=BILIBILI_HEADERS,
                timeout=10,
            )
        resp = await asyncio.to_thread(_do)

        data = resp.json()
        if data.get('code') != 0:
            return {"error": data.get('message', '生成失败')}
        return {
            "url": data['data'].get('url', ''),
            "qrcode_key": data['data'].get('qrcode_key', ''),
        }

    except Exception as e:
        logger.error(f"获取二维码异常: {e}")
        return {"error": str(e)}


@router.get("/qr/check")
async def check_bilibili_qr(qrcode_key: str):
    """检查B站二维码扫码状态"""
    try:
        async with httpx.AsyncClient(timeout=10.0, headers=BILIBILI_HEADERS) as client:
            resp = await client.get(
                "https://passport.bilibili.com/x/passport-login/web/qrcode/poll",
                params={"qrcode_key": qrcode_key}
            )
            if resp.status_code == 200:
                data = resp.json().get('data', {})
                code = data.get('code', -1)

                # 扫码成功时保存 cookies（统一模块）
                if code == 0:
                    refresh_token = data.get('refresh_token', '')
                    cookie_url = data.get('url', '')

                    # ★ 2026-12-04：三条来源都收，响应头优先；旧版只认顶层 query，
                    # 新版账号流程把凭证藏在嵌套跳转参数里 ⇒ 连续三次扫码成功却存 0 个 cookie。
                    cookies_dict = _cookies_from_headers(resp.headers)
                    for key, value in resp.cookies.items():
                        _add_login_cookie(cookies_dict, key, value)
                    for key, value in _cookies_from_url(cookie_url).items():
                        cookies_dict.setdefault(key, value)

                    logger.info('扫码成功，提取到 %d 个cookie: %s', len(cookies_dict), sorted(cookies_dict))

                    if cookies_dict:
                        update_cookies(cookies_dict, refresh_token)
                    else:
                        # 只记脱敏结构（host/path/参数名），绝不写 URL 参数值或 Set-Cookie 内容
                        set_cookie_names = sorted(
                            raw.split(';', 1)[0].split('=', 1)[0].strip()
                            for raw in resp.headers.get_list('set-cookie')
                            if '=' in raw.split(';', 1)[0]
                        )
                        logger.warning(
                            '扫码成功但未提取到cookie，url_shape=%s set_cookie_names=%s',
                            _url_shape(cookie_url),
                            set_cookie_names,
                        )

                return {"code": code, "message": data.get('message', ''), "status": data.get('status', '')}
            return {"code": -1, "error": f"检查失败: {resp.status_code}"}
    except Exception as e:
        return {"code": -1, "error": str(e)}


@router.get("/status")
async def bilibili_status():
    """检查B站登录状态"""
    return get_status()


@router.post("/logout")
async def bilibili_logout():
    """B站登出"""
    clear_cookies()
    return {"success": True, "message": "已登出"}
