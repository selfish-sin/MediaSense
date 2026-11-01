"""
YouTube Tool V2 - B站 Cookie 统一管理
bilibili.py 和 downloader.py 共用同一份 cookie 存储
避免双份全局变量不一致的问题
"""
import json
import logging
import time
from typing import Dict, Optional, Any

from config import BILIBILI_COOKIE_FILE

logger = logging.getLogger(__name__)

# 全局唯一 cookies 存储（整个进程共享）
_bilibili_cookies: Dict[str, str] = {}


def load_cookies() -> Optional[Dict[str, str]]:
    """加载B站cookies：优先内存 → 文件"""
    if _bilibili_cookies:
        logger.info(f'使用内存中的 {len(_bilibili_cookies)} 个B站cookie')
        return dict(_bilibili_cookies)
    if BILIBILI_COOKIE_FILE.exists():
        try:
            with open(BILIBILI_COOKIE_FILE, 'r', encoding='utf-8') as f:
                cookies = json.load(f)
            if cookies:
                _bilibili_cookies.update(cookies)
                logger.info(f'从文件加载了 {len(cookies)} 个B站cookie')
                return dict(_bilibili_cookies)
        except Exception as e:
            logger.error(f'Cookie文件读取失败: {e}')
    return None


def save_cookies(cookies: Dict[str, str]):
    """保存cookies到内存+文件"""
    _bilibili_cookies.update(cookies)
    with open(BILIBILI_COOKIE_FILE, 'w', encoding='utf-8') as f:
        json.dump(_bilibili_cookies, f, ensure_ascii=False, indent=2)
    logger.info(f'保存了 {len(_bilibili_cookies)} 个B站cookie')


def update_cookies(cookies_data: Dict[str, str], refresh_token: str = ''):
    """扫码登录后更新cookies"""
    _bilibili_cookies.update(cookies_data)
    if refresh_token:
        _bilibili_cookies['refresh_token'] = refresh_token
    with open(BILIBILI_COOKIE_FILE, 'w', encoding='utf-8') as f:
        json.dump(_bilibili_cookies, f, ensure_ascii=False, indent=2)
    logger.info(f'扫码登录更新了 {len(_bilibili_cookies)} 个B站cookie')


def clear_cookies():
    """清除所有B站cookies"""
    _bilibili_cookies.clear()
    if BILIBILI_COOKIE_FILE.exists():
        try:
            BILIBILI_COOKIE_FILE.unlink()
        except OSError:
            pass
    logger.info('B站cookies已清除')


def _parse_sessdata_expiry(sessdata: str) -> Optional[float]:
    """
    解析 SESSDATA 的过期时间戳 → 秒级 float（epoch 秒）

    ★ 2026-11-01 修复：真实 SESSDATA 是 **3 段** `<token>,<expires>,<hash>`，
      旧实现要求 `len(parts) == 2` ⇒ 对真实 cookie 恒返回 None，"过期检测"从上线起
      就没生效过（实测 expires_at 永远 None）。现在改为「段数不敏感」：取末尾那段
      纯数字（hash 段含字母，自然被跳过），并兼容秒 / 毫秒两种量级。
      解析失败返回 None（无法判断，视为未过期）。
    """
    if not sessdata:
        return None
    try:
        from urllib.parse import unquote
        raw = unquote(sessdata)
        # 从后往前找第一段纯数字：3 段格式里第 3 段是 hash（含字母），第 2 段才是时间戳
        stamp = None
        for part in reversed(raw.split(',')):
            token = part.strip()
            if token.isdigit():
                stamp = token
                break
        if stamp:
            value = int(stamp)
            # 毫秒量级（13 位，> 1e11）→ 折算成秒；秒量级（10 位）原样
            return value / 1000.0 if value > 1e11 else float(value)
    except Exception:
        pass
    return None


def get_status() -> Dict[str, Any]:
    """
    查询B站登录状态
    增强：本地解析 SESSDATA 过期时间戳，判断 cookie 是否已失效（无需网络调用）
    """
    sessdata = _bilibili_cookies.get('SESSDATA', '')
    expires_at = _parse_sessdata_expiry(sessdata)
    now = time.time()
    expired = bool(expires_at) and expires_at <= now
    return {
        "logged_in": bool(_bilibili_cookies),
        "cookies_count": len(_bilibili_cookies),
        "has_sessdata": bool(sessdata),
        "sessdata_expired": expired,
        "expires_at": expires_at,
    }


# 启动时自动加载
load_cookies()
