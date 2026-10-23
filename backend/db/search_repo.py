"""联网检索配置仓储（app_settings KV，2026-10-23）

为什么存 DB 而不是 config.py：`config.py` 在 PyInstaller 打包后是编译进 exe 的
只读资源，页面改它等于「改了不生效」；`app_settings` 是既有的运行时可写 KV 表
（default_model / llm_fallback_ring / ASR 三项默认值都用它），零 schema 变更。

键（统一前缀 `web_search.`，后缀即下方 API 的 suffix）：
- `api_key.{provider}`   明文（与 `asr_providers.api_key` 同口径；出网前一律脱敏）
- `enabled.{provider}`   "1"/"0"；键缺失 = 启用（默认值与 web_search.py 的链路一致）
- `timeout.{provider}`   秒，键缺失 = 各后端自身默认值
- `total_budget`         整条链总预算秒；"<=0" = 关闭预算（逐级回各自默认超时）

provider 取值：ollama / tavily / firecrawl / ddgs（ddgs 只有 `enabled.ddgs`，无 Key/超时）
"""
import logging
from typing import Dict

from db.database import get_connection

logger = logging.getLogger(__name__)

PREFIX = 'web_search.'
PROVIDERS = ('ollama', 'tavily', 'firecrawl')


def get_all() -> Dict[str, str]:
    """读取全部 `web_search.*` 配置，返回 {suffix: value}。

    读取失败返回空 dict（调用方按「未配置」降级）——但必须留日志，
    否则页面配的 Key 不生效时无从排查。
    """
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT key, value FROM app_settings WHERE key LIKE ?", (f'{PREFIX}%',)
        ).fetchall()
    except Exception as e:
        logger.error(f'读取联网检索配置失败: {type(e).__name__}: {e}')
        return {}
    finally:
        conn.close()
    out: Dict[str, str] = {}
    for row in rows:
        key = row['key'] or ''
        if key.startswith(PREFIX):
            out[key[len(PREFIX):]] = row['value'] or ''
    return out


def get_value(suffix: str) -> str:
    """读取单个配置项；不存在或读取失败返回空串（空串 = 未配置）"""
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key = ?", (PREFIX + suffix,)
        ).fetchone()
    except Exception as e:
        logger.error(f'读取联网检索配置 {suffix} 失败: {type(e).__name__}: {e}')
        return ''
    finally:
        conn.close()
    return (row['value'] or '') if row else ''


def set_value(suffix: str, value: str) -> bool:
    """写入配置项；失败返回 False（调用方负责把失败变成可见错误，不静默）"""
    conn = get_connection()
    try:
        conn.execute(
            "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = CURRENT_TIMESTAMP",
            (PREFIX + suffix, value),
        )
        conn.commit()
        return True
    except Exception as e:
        logger.error(f'写入联网检索配置 {suffix} 失败: {type(e).__name__}: {e}')
        return False
    finally:
        conn.close()


def delete_value(suffix: str) -> bool:
    """删除配置项（回到 env/config.py 兜底或默认值）"""
    conn = get_connection()
    try:
        conn.execute("DELETE FROM app_settings WHERE key = ?", (PREFIX + suffix,))
        conn.commit()
        return True
    except Exception as e:
        logger.error(f'删除联网检索配置 {suffix} 失败: {type(e).__name__}: {e}')
        return False
    finally:
        conn.close()
