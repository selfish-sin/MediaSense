"""
YouTube Tool V2 - 模型配置数据库操作
"""
import json
import logging
from typing import Optional, List, Dict, Any
from db.database import get_connection
from config import DEFAULT_MODEL

logger = logging.getLogger(__name__)

DEFAULT_MODEL_SETTING_KEY = 'default_model'
# AI 校正默认模型（校正模型选择器留空时使用；独立于总结主模型默认）
DEFAULT_CORRECT_MODEL_SETTING_KEY = 'default_correct_model'
# 模型库为空/未设置默认模型时的统一提示：HTTP 400、任务失败原因、AI 入口共用同一句，
# 免得再出现"模型  不存在"这种带空 key、用户看不懂也动不了的报错。
NO_MODEL_HINT = '模型库为空：请先在「模型管理」页添加模型，或设置一个默认模型'
# AI 调用兜底环（2026-10-05）：用户显式排序的备用模型列表，**不设上限**。
# 存 app_settings 同一张键值表，不新增表/列——与 default_model 同构。
FALLBACK_CHAIN_SETTING_KEY = 'llm_fallback_ring'


def get_explicit_default_model_key() -> str:
    """用户**显式**设置的默认模型 key（原样返回，不做存在性校验、不自动回退）。

    ★ 兜底环剔除"默认模型"时必须用这个：自动回退出来的默认（库里第一个可用模型）
      不是用户的选择，把它从环里剔掉会悄悄少一个备选。
    """
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key = ?", (DEFAULT_MODEL_SETTING_KEY,)
        ).fetchone()
    finally:
        conn.close()
    return (row['value'] or '') if row else ''


def get_default_model_key() -> str:
    """获取默认模型 key。

    回退顺序（2026-10-17 改）：
      1. 用户显式设置的 default_model（且模型仍存在）；
      2. **库里第一个可用模型**（有 api_key、不是脱敏串，按添加顺序）——
         旧实现直接回退 config.DEFAULT_MODEL，而配置里写死的 key 早已被删除，
         一旦用户默认设置失效，任务就会拿到一个不存在的模型；
      3. 库为空时才用 config.DEFAULT_MODEL（仅作最后兜底）。
    """
    key = get_explicit_default_model_key()
    if key and get_model_by_key(key):
        return key
    for m in get_all_models():
        api_key = (m.get('api_key') or '').strip()
        # 脱敏串（含 ****）不能当可用 key 发给服务商
        if api_key and '****' not in api_key:
            return m['key']
    return DEFAULT_MODEL


def set_default_model(key: str) -> bool:
    """设置默认模型；模型必须存在，成功返回 True。

    ★ 2026-10-05：设为默认的模型会自动从兜底环里摘除。
      默认模型是首选档，它留在环里等于同一模型占两格、白占一次重试机会。
      规则落在这里而非调用方——不管从 /models 表格、批量接口还是将来任何入口改默认，
      环都会自动保持无重复。摘除不改变其余模型的相对顺序。
    """
    if not get_model_by_key(key):
        return False
    conn = get_connection()
    try:
        conn.execute(
            "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = CURRENT_TIMESTAMP",
            (DEFAULT_MODEL_SETTING_KEY, key),
        )
        conn.commit()
        logger.info(f"设置默认模型: {key}")
    except Exception as e:
        logger.error(f"设置默认模型失败: {e}")
        return False
    finally:
        conn.close()

    # 新默认模型原先若在兜底环里，摘掉（失败不阻断"设默认"本身——默认已落库）
    try:
        cfg = get_fallback_chain()
        if key in cfg['chain']:
            set_fallback_chain([k for k in cfg['chain'] if k != key], enabled=cfg['enabled'])
            logger.info(f"模型 {key} 已设为默认，自动从兜底环摘除")
    except Exception as e:
        logger.warning(f"默认模型变更后清理兜底环失败（不影响设默认）: {e}")
    return True


def get_default_correct_model_key() -> str:
    """获取 AI 校正默认模型 key；未设置或模型已删除时返回空串（由调用方回退主模型）"""
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key = ?", (DEFAULT_CORRECT_MODEL_SETTING_KEY,)
        ).fetchone()
    finally:
        conn.close()
    if row and row['value']:
        key = row['value']
        # 模型可能已被删除，视为未设置
        if get_model_by_key(key):
            return key
    return ''


def set_default_correct_model(key: str) -> bool:
    """设置 AI 校正默认模型；模型必须存在，成功返回 True"""
    if not get_model_by_key(key):
        return False
    conn = get_connection()
    try:
        conn.execute(
            "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = CURRENT_TIMESTAMP",
            (DEFAULT_CORRECT_MODEL_SETTING_KEY, key),
        )
        conn.commit()
        logger.info(f"设置校正默认模型: {key}")
        return True
    except Exception as e:
        logger.error(f"设置校正默认模型失败: {e}")
        return False
    finally:
        conn.close()


def get_fallback_chain() -> Dict[str, Any]:
    """获取 AI 调用兜底环配置。

    返回 {'enabled': bool, 'chain': [...]}：
    - 未配置过时 enabled=False、chain=[]（保持"不自动换模型"的既有行为，不擅自改变语义）。
    - 读出时剔除两类 key：**已不存在的模型**（模型被删后留下悬空 key 会让候选静默失真）
      与**当前默认模型**（它已是首选档，再排进环里等于同一模型占两格、白白浪费一次尝试）。
    - **不设条数上限**：环长由用户自己负责，失败耗时与"环里大半失效"直接相关，
      靠每次切换都推日志让人看得见，而不是用硬上限替用户做决定。
    """
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key = ?", (FALLBACK_CHAIN_SETTING_KEY,)
        ).fetchone()
    except Exception as e:
        logger.error(f"读取兜底环配置失败: {e}")
        row = None
    finally:
        conn.close()

    if not row or not row['value']:
        return {'enabled': False, 'chain': []}
    try:
        data = json.loads(row['value'])
    except (ValueError, TypeError):
        # 存储被手改成非法 JSON：按未配置处理并留下痕迹，不让一次脏数据打挂整页
        logger.warning(f"兜底环配置 JSON 非法，按未配置处理: {row['value']!r}")
        return {'enabled': False, 'chain': []}

    enabled = bool(data.get('enabled', False)) if isinstance(data, dict) else False
    raw_chain = data.get('chain') if isinstance(data, dict) else None
    if not isinstance(raw_chain, list):
        raw_chain = []

    existing = {m['key'] for m in get_all_models()}
    default_key = get_explicit_default_model_key()
    chain, seen = [], set()
    for k in raw_chain:
        k = str(k or '').strip()
        if not k or k in seen or k not in existing or k == default_key:
            continue
        seen.add(k)
        chain.append(k)
    return {'enabled': enabled, 'chain': chain}


def set_fallback_chain(chain: List[str], enabled: bool = True) -> bool:
    """保存 AI 调用兜底环（按传入顺序即优先级）。模型必须存在、去重，并剔除当前默认模型。"""
    existing = {m['key'] for m in get_all_models()}
    default_key = get_explicit_default_model_key()
    cleaned, seen = [], set()
    for k in (chain or []):
        k = str(k or '').strip()
        if not k or k in seen or k not in existing or k == default_key:
            continue
        seen.add(k)
        cleaned.append(k)

    conn = get_connection()
    try:
        conn.execute(
            "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = CURRENT_TIMESTAMP",
            (FALLBACK_CHAIN_SETTING_KEY, json.dumps(
                {'enabled': bool(enabled), 'chain': cleaned}, ensure_ascii=False)),
        )
        conn.commit()
        logger.info(f"设置兜底环: enabled={enabled} chain={cleaned}")
        return True
    except Exception as e:
        logger.error(f"设置兜底环失败: {e}")
        return False
    finally:
        conn.close()


def resolve_ai_candidates(model: str) -> List[str]:
    """AI 调用的候选顺序（**全项目唯一解析点**）。

    = [本次所选模型] + [兜底环里其余模型（保持用户排的优先级）]

    语义（2026-10-05）：兜底环是**环**——没有固定主档，起点永远是本次选的模型，
    顺次往后走，每个模型只试一次、不回头。终止条件天然成立：环走完即止，
    不需要额外的防死循环开关（回头重试已知失效的中转纯属浪费——
    典型如"账号池耗尽"的 503，30 秒内不会恢复）。

    环未启用时只返回本次所选模型——保持"失败就失败"的既有行为，不擅自改语义。

    ★ 429 降权（2026-11-01）：刚被限流的 host（账号级并发/配额打满）排到末位——
      仍保留在候选里（兜底环的意义是"总能试到一个"），只是不再让每次调用都先
      白撞一次 429。实测追问首选 stepfun 撞 `concurrency reached 6/5` 后白等 1m43s。
      降权在**候选解析这一步**做，四个 AI 入口与追问自然共享，不必各自实现。
    """
    # 未指定模型时取默认（显式默认 → 库内首个可用 → config 末位兜底），
    # 不能直接用 config.DEFAULT_MODEL：它已留空，会解析出空模型名。
    primary = str(model or '').strip() or get_default_model_key()
    cfg = get_fallback_chain()
    if not cfg['enabled']:
        candidates = [primary]
    else:
        seen = {primary}
        candidates = [primary] + [k for k in cfg['chain'] if not (k in seen or seen.add(k))]

    # 迟到导入：db 层不该在导入期依赖 services（且 llm_throttle 只是纯内存状态）
    try:
        from services import llm_throttle
        endpoints = _endpoints_for(candidates)
        return llm_throttle.rank_candidates(candidates, endpoints.get)
    except Exception as e:  # 降权失败绝不能让"拿不到候选"这种致命后果发生
        logger.warning(f'候选 429 降权失败（按原顺序使用）: {e}')
        return candidates


def _endpoints_for(keys) -> Dict[str, str]:
    """批量取 endpoint（一次查询，避免每个候选各建一次连接）。"""
    uniq = [k for k in dict.fromkeys(keys) if k]
    if not uniq:
        return {}
    conn = get_connection()
    try:
        placeholders = ','.join('?' * len(uniq))
        rows = conn.execute(
            f'SELECT key, endpoint FROM model_configs WHERE key IN ({placeholders})',
            uniq,
        ).fetchall()
        return {r['key']: (r['endpoint'] or '') for r in rows}
    finally:
        conn.close()


def get_all_models() -> List[Dict[str, Any]]:
    """获取所有模型配置（本地工具，返回完整信息含 api_key）"""
    conn = get_connection()
    rows = conn.execute("SELECT key, name, engine, api_key, endpoint, model_id, auth_type, temperature, max_tokens, skip_ssl_verify, is_builtin FROM model_configs ORDER BY created_at ASC").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_model_by_key(key: str) -> Optional[Dict[str, Any]]:
    """获取单个模型配置（含api_key，仅内部使用）"""
    conn = get_connection()
    row = conn.execute("SELECT * FROM model_configs WHERE key = ?", (key,)).fetchone()
    conn.close()
    if not row:
        return None
    return dict(row)


def model_display_labels(keys) -> Dict[str, str]:
    """批量把模型 key 映射成展示名「引擎-名称」（模型管理页的叫法）。

    ★ 2026-10-18：日志/进度文案此前直接打印内部 key（`兜底环生效，候选顺序:
      ['gemini-4-argon-ultra-0-5x', 'gpt-6-astra', ...]`），而页面上同一模型叫
      「美年达-gemini-4-argon-ultra-0.5x」——两套叫法让用户以为日志里的 ID
      是错的/硬编码、没跟着模型管理更新。展示名解析必须与前端同源：引擎 + 名称。
      查不到的 key（模型已删）原样返回，宁可露出 key 也不能显示空白。
    """
    wanted = [str(k or '').strip() for k in (keys or [])]
    wanted = [k for k in dict.fromkeys(wanted) if k]
    if not wanted:
        return {}
    conn = get_connection()
    try:
        placeholders = ','.join('?' * len(wanted))
        rows = conn.execute(
            f"SELECT key, name, engine FROM model_configs WHERE key IN ({placeholders})",
            wanted,
        ).fetchall()
    finally:
        conn.close()
    found: Dict[str, str] = {}
    for r in rows:
        name = (r['name'] or '').strip() or r['key']
        engine = (r['engine'] or '').strip()
        found[r['key']] = f'{engine}-{name}' if engine else name
    return {k: found.get(k, k) for k in wanted}


def model_display_label(key: str) -> str:
    """单个模型 key → 展示名「引擎-名称」（查不到退回 key）。"""
    k = str(key or '').strip()
    if not k:
        return ''
    return model_display_labels([k]).get(k, k)


def add_model(key: str, name: str, endpoint: str, api_key: Optional[str] = None,
              model_id: Optional[str] = None, auth_type: str = "bearer",
              temperature: float = 0.3, max_tokens: Optional[int] = None,
              engine: str = "", skip_ssl_verify: bool = False) -> bool:
    """添加新模型"""
    conn = get_connection()
    try:
        conn.execute("""
            INSERT INTO model_configs (key, name, engine, api_key, endpoint, model_id, auth_type, temperature, max_tokens, skip_ssl_verify)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (key, name, engine, api_key, endpoint, model_id, auth_type, temperature, max_tokens, int(bool(skip_ssl_verify))))
        conn.commit()
        logger.info(f"添加模型: {key} ({name})")
        return True
    except Exception as e:
        logger.error(f"添加模型失败: {e}")
        return False
    finally:
        conn.close()


def update_model(key: str, **kwargs) -> bool:
    """更新模型配置"""
    conn = get_connection()
    try:
        fields = []
        values = []
        for k, v in kwargs.items():
            fields.append(f"{k} = ?")
            values.append(v)
        values.append(key)
        sql = f"UPDATE model_configs SET {', '.join(fields)} WHERE key = ?"
        cursor = conn.execute(sql, values)
        affected = cursor.rowcount
        conn.commit()
        return affected > 0
    finally:
        conn.close()


def rename_model_key(old_key: str, new_key: str) -> bool:
    """重命名模型标识（主键）并级联更新全部引用，成功返回 True。

    ★ 2026-11-01：key 之前是"保存后不可修改"，用户每次换新模型还得留着旧标识
      （或删掉重建，连带默认/兜底环全断）。既然 key 由模型ID 自动派生、用户平时
      根本不用感知它，编辑态就应允许它跟随新模型ID——前提是把散落各处的引用
      一次改干净，否则默认模型/兜底环/历史记录会静默断链。

    级联点（同一事务，要么全成要么全不动）：
      - model_configs.key（主键）
      - app_settings.default_model / default_correct_model
      - app_settings.llm_fallback_ring（JSON 数组内的 key）
      - jobs.model / summary_history.model（历史记录：模型还是那个模型，只是标识变了）
    ai_cache 不需要级联：缓存命中按 endpoint+model_id 计算，model 列只是记录。
    """
    old_key = str(old_key or '').strip()
    new_key = str(new_key or '').strip()
    if not old_key or not new_key or old_key == new_key:
        return False
    if not get_model_by_key(old_key) or get_model_by_key(new_key):
        # 旧 key 不存在，或新 key 已被别的模型占用——都不动库（撞名由路由层给出可行动提示）
        return False

    conn = get_connection()
    try:
        conn.execute("UPDATE model_configs SET key = ? WHERE key = ?", (new_key, old_key))
        for setting in (DEFAULT_MODEL_SETTING_KEY, DEFAULT_CORRECT_MODEL_SETTING_KEY):
            conn.execute(
                "UPDATE app_settings SET value = ? WHERE key = ? AND value = ?",
                (new_key, setting, old_key),
            )
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key = ?", (FALLBACK_CHAIN_SETTING_KEY,)
        ).fetchone()
        if row and row['value']:
            try:
                data = json.loads(row['value'])
                chain = data.get('chain') if isinstance(data, dict) else None
                if isinstance(chain, list) and old_key in chain:
                    data['chain'] = [new_key if k == old_key else k for k in chain]
                    conn.execute(
                        "UPDATE app_settings SET value = ? WHERE key = ?",
                        (json.dumps(data, ensure_ascii=False), FALLBACK_CHAIN_SETTING_KEY),
                    )
            except (ValueError, TypeError):
                # 脏配置不打断重命名本身；下次读环时同样按未配置容错
                logger.warning(f"重命名模型时兜底环 JSON 非法，跳过环内更新: {row['value']!r}")
        conn.execute("UPDATE jobs SET model = ? WHERE model = ?", (new_key, old_key))
        conn.execute("UPDATE summary_history SET model = ? WHERE model = ?", (new_key, old_key))
        conn.commit()
        logger.info(f"模型标识已重命名: {old_key} → {new_key}（默认/校正默认/兜底环/历史记录已级联）")
        return True
    except Exception as e:
        conn.rollback()
        logger.error(f"重命名模型标识失败 {old_key} → {new_key}: {e}")
        return False
    finally:
        conn.close()


def delete_model(key: str) -> bool:
    """删除模型（内置模型不可删除）"""
    conn = get_connection()
    # 先检查是否内置
    row = conn.execute("SELECT is_builtin FROM model_configs WHERE key = ?", (key,)).fetchone()
    if row and row['is_builtin']:
        conn.close()
        logger.warning(f"内置模型 {key} 不可删除")
        return False
    cursor = conn.execute("DELETE FROM model_configs WHERE key = ?", (key,))
    affected = cursor.rowcount
    conn.commit()
    conn.close()
    return affected > 0
