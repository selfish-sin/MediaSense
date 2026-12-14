"""
YouTube Tool V2 - ASR（转录）配置数据层

两块配置：
1. `asr_providers` 表：云端 ASR provider（MiMo 付费档 / 免费档：XingChen、Groq、Gitee AI、
   Cloudflare / 用户自定义）。
   - `engine` 是它在引擎回退链里的**槽位**（cloud / cloud_free），一个槽位可挂多个 provider，
     运行时取「该槽位 enabled 且 sort_order 最小」的那一个（get_provider_for_engine）。
   - `api` 是请求姿势（chat = chat/completions 音频多模态；multipart = /audio/transcriptions）。
2. `app_settings`（既有 KV 表）：转录默认引擎 / Whisper 档位 / 转录设备。

设计约束（勿破坏）：
- 引擎值 cloud/cloud_free/firered/local 语义冻结（历史 job options 已存这些值）。
- 本模块是 ASR 配置的唯一落库点；provider 配置的**唯一读取点**是
  `services/cloud_asr._provider_cfg()`，其它模块不要直接查 asr_providers。
- 内置 provider 不可删除（可编辑/停用）；DB 为空时 cloud_asr 会回退 config.py 属性，
  即"没有本表也能跑"，保证升级/回滚平滑。
"""
import logging
from typing import Any, Dict, List, Optional

from config import DEFAULT_WHISPER_MODEL
from db.database import get_connection

logger = logging.getLogger(__name__)

# 回退链槽位（与 transcriber._FALLBACK_CHAINS 的云端两档一一对应）
VALID_ENGINES = ('cloud', 'cloud_free')
# 请求姿势：chat（chat/completions + base64 音频）/ multipart（OpenAI /audio/transcriptions）
# cloudflare = Workers AI 的 POST /accounts/{id}/ai/run/{model}（JSON + base64 音频）
# stepfun_sse = 阶跃星辰 /v1/audio/asr/sse（JSON + base64，SSE 事件流返回）
# unisound_async = 云知声 u2-asr（上传→建任务→轮询）
# teleai_async = 天翼星辰 largeFileTrans（公网 file_link→提交→动态 resultUrl 轮询）
VALID_APIS = ('chat', 'multipart', 'cloudflare', 'stepfun_sse', 'unisound_async', 'teleai_async')

# app_settings 键
SETTING_DEFAULT_ENGINE = 'asr_default_engine'
SETTING_WHISPER_MODEL = 'asr_whisper_model'
SETTING_WHISPER_DEVICE = 'asr_whisper_device'

VALID_TRANSCRIBE_ENGINES = ('cloud', 'cloud_free', 'firered', 'local')
VALID_WHISPER_SIZES = ('tiny', 'base', 'small', 'medium')
VALID_WHISPER_DEVICES = ('auto', 'cuda', 'cpu')
# 默认引擎可写成 `engine::provider`（工作台任务选项同格式）：把某家服务商长期设为默认
DEFAULT_ENGINE_SEP = '::'

# 内置 provider（首次播种 + 后续补齐）——key 与 cloud_asr 的 provider 名保持一致，勿改
#
# 2026-11-15 新增三家**免费在线**服务商（都在 cloud_free 槽位）。注意槽位语义：
# 同一槽位只跑 `enabled=1` 且 `sort_order` 最小的那一个，其余是"改优先级/停用前者"才生效的备选；
# 所以新 provider 一律排在 xingchen（现网默认，sort_order=20）之后，不许插队——
# 未填密钥的新 provider 若排第一，会让 `recommended_engine()` 判免费档不可用而整体降级本地。
#
# `limits` 是首次播种写入的限流/重试初值（NULL 时才有意义，用户可在管理页改）：
# 各家免费档的公开配额不同，按配额预置，避免默认 8 路并发直接把免费额度打爆。
BUILTIN_PROVIDERS = (
    {'key': 'mimo', 'name': '小米 MiMo-ASR（付费）', 'engine': 'cloud', 'sort_order': 10,
     'remark': 'MiMo-v2.5-ASR，¥0.5/小时，术语最准（https://platform.xiaomimimo.com/）'},
    {'key': 'xingchen', 'name': '硅基流动 XingChen（免费）', 'engine': 'cloud_free', 'sort_order': 20,
     'remark': 'XingChenASR-V3.2-Ultra 限时免费，简单视频够用（https://cloud.siliconflow.cn/account/ak）'},
    {'key': 'groq', 'name': 'Groq Whisper（免费）', 'engine': 'cloud_free', 'sort_order': 30,
     'remark': ('whisper-large-v3-turbo（可改 whisper-large-v3 换更高准确率）：'
                '免费 2000 次/天、2 小时音频/小时、8 小时/天，单文件 ≤25MB'
                '（https://console.groq.com/keys）'),
     # 免费档公开限流：20 RPM / 7200 音频秒每小时 → 令牌桶压到 0.3 QPS（≈18 次/分钟）
     'limits': {'concurrency': 2, 'rate_limit_qps': 0.3,
                'cooldown_seconds': 20, 'max_retries': 3}},
    # 2026-12-14：天翼星辰 largeFileTrans 作为内置种子落库，目的只是让它在管理页"看得见"。
    # 显式禁用 + 空 Key：not configured → 不进路由、不进默认引擎下拉、不会被自动选中；
    # 用户要真正使用须在管理页填自己的 Key 与 extra_json 里的公网托管配置再启用。
    # 场景初值来自 spec（api=teleai_async / 端点 / 模型 2202034）；这里只覆盖 enabled 与备注。
    {'key': 'teleai', 'name': '天翼星辰 ASR（largeFileTrans）', 'engine': 'cloud', 'sort_order': 40,
     'remark': ('算法 2202034；只收公网 file_link，需在「额外请求体」填 file_link_base + serve_dir'
                '（本机 http.server + cloudflared 隧道）；回查地址由提交响应动态给出；'
                '多账号 Key 逗号分隔，5 QPS 账号填到下方 QPS 限流'),
     'enabled': False,
     'extra_json': '{\n  "file_link_base": "https://你的公网基址",\n'
                   '  "serve_dir": "D:/projects/youtube_tool_v2/backend/data/asr_public"\n}'},
)

# update_provider 允许写的列（白名单，防动态 SQL 注入到列名）
_WRITABLE_COLUMNS = (
    'name', 'engine', 'api', 'endpoint', 'api_key', 'model',
    'enabled', 'concurrency', 'timeout',
    'rate_limit_qps', 'cooldown_seconds', 'max_retries',
    'sort_order', 'remark', 'extra_json',
)

_SELECT_COLUMNS = (
    'key, name, engine, api, endpoint, api_key, model, enabled, concurrency, timeout, '
    'rate_limit_qps, cooldown_seconds, max_retries, '
    'is_builtin, sort_order, remark, extra_json, created_at, updated_at'
)


# ============ 云端 provider ============

def list_providers() -> List[Dict[str, Any]]:
    """全部云端 provider（按槽位与优先级排序；含 api_key，仅内部/路由脱敏后用）"""
    conn = get_connection()
    try:
        rows = conn.execute(
            f"SELECT {_SELECT_COLUMNS} FROM asr_providers "
            "ORDER BY engine ASC, sort_order ASC, created_at ASC"
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def get_provider(key: str) -> Optional[Dict[str, Any]]:
    """单个 provider（含 api_key）"""
    if not key:
        return None
    conn = get_connection()
    try:
        row = conn.execute(
            f"SELECT {_SELECT_COLUMNS} FROM asr_providers WHERE key = ?", (key,)
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def get_provider_for_engine(engine: str) -> Optional[str]:
    """槽位（cloud/cloud_free）→ 运行时首选 provider key；该槽位无可用 provider 时返回 None。

    排序：sort_order 小者优先，同值按创建时间（先建者优先，内置先于自定义）。
    """
    if engine not in VALID_ENGINES:
        return None
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT key FROM asr_providers WHERE engine = ? AND enabled = 1 "
            "ORDER BY sort_order ASC, created_at ASC LIMIT 1",
            (engine,),
        ).fetchone()
    finally:
        conn.close()
    return row['key'] if row else None


def add_provider(key: str, name: str, engine: str = 'cloud', api: str = 'chat',
                 endpoint: str = '', api_key: str = '', model: str = '',
                 enabled: bool = True, concurrency: Optional[int] = None,
                 timeout: Optional[int] = None, is_builtin: bool = False,
                 sort_order: int = 100, remark: str = '',
                 rate_limit_qps: Optional[float] = None,
                 cooldown_seconds: Optional[int] = None,
                 max_retries: Optional[int] = None,
                 extra_json: str = '') -> bool:
    """新增 provider（key 重复返回 False）"""
    conn = get_connection()
    try:
        conn.execute(
            """
            INSERT INTO asr_providers
                (key, name, engine, api, endpoint, api_key, model, enabled,
                 concurrency, timeout, rate_limit_qps, cooldown_seconds, max_retries,
                 is_builtin, sort_order, remark, extra_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (key, name, engine, api, endpoint, api_key, model, int(bool(enabled)),
             concurrency, timeout, rate_limit_qps, cooldown_seconds, max_retries,
             int(bool(is_builtin)), sort_order, remark, extra_json),
        )
        conn.commit()
        logger.info(f"添加 ASR provider: {key} ({name}) engine={engine} api={api}")
        return True
    except Exception as e:
        logger.error(f"添加 ASR provider 失败: {e}")
        return False
    finally:
        conn.close()


def update_provider(key: str, **kwargs) -> bool:
    """更新 provider（仅白名单列；无有效列时返回 False）"""
    fields: List[str] = []
    values: List[Any] = []
    for k, v in kwargs.items():
        if k not in _WRITABLE_COLUMNS or v is None:
            continue
        if k == 'enabled':
            v = int(bool(v))
        fields.append(f"{k} = ?")
        values.append(v)
    if not fields:
        return False
    fields.append("updated_at = CURRENT_TIMESTAMP")
    values.append(key)
    conn = get_connection()
    try:
        cursor = conn.execute(
            f"UPDATE asr_providers SET {', '.join(fields)} WHERE key = ?", values
        )
        affected = cursor.rowcount
        conn.commit()
        return affected > 0
    finally:
        conn.close()


def delete_provider(key: str) -> bool:
    """删除 provider（内置不可删，返回 False）"""
    conn = get_connection()
    try:
        row = conn.execute("SELECT is_builtin FROM asr_providers WHERE key = ?", (key,)).fetchone()
        if not row:
            return False
        if row['is_builtin']:
            logger.warning(f"内置 ASR provider {key} 不可删除")
            return False
        cursor = conn.execute("DELETE FROM asr_providers WHERE key = ?", (key,))
        affected = cursor.rowcount
        conn.commit()
        return affected > 0
    finally:
        conn.close()


def _insert_builtin(item: Dict[str, Any]) -> bool:
    """按 BUILTIN_PROVIDERS 的一条声明落库（初值来自 config.py，含 limits 预置）"""
    # 惰性导入避免 db → services 的模块级循环依赖
    from services.cloud_asr import _config_provider_cfg

    cfg = _config_provider_cfg(item['key'])
    limits = item.get('limits') or {}
    # 内置声明可显式覆盖 enabled（如 teleai 种子：可见但默认停用、Key 为空，不参与路由）。
    # 未声明时沿用 config.py 初值，保持既有内置 provider 行为逐字节不变。
    enabled = item['enabled'] if 'enabled' in item else bool(cfg['enabled'])
    return add_provider(
        key=item['key'], name=item['name'], engine=item['engine'], api=cfg['api'],
        endpoint=cfg['endpoint'], api_key=cfg['api_key'], model=cfg['model'],
        enabled=bool(enabled), is_builtin=True,
        sort_order=item['sort_order'], remark=item['remark'],
        concurrency=limits.get('concurrency'),
        timeout=limits.get('timeout'),
        rate_limit_qps=limits.get('rate_limit_qps'),
        cooldown_seconds=limits.get('cooldown_seconds'),
        max_retries=limits.get('max_retries'),
        # 内置种子可自带 extra_json 模板（如 teleai 的公网托管配置），让编辑弹窗开箱可填。
        extra_json=item.get('extra_json', ''),
    )


def seed_builtin_providers() -> int:
    """首次播种内置 provider（表为空时才会写入）；已有配置则原样保留。

    从 config.py 读初始值（endpoint/model/api_key），用户 config.py 里已填的 Key
    一次性迁进 DB——之后一律以 DB 为准，config.py 只作读取兜底。
    返回播种条数。
    """
    conn = get_connection()
    try:
        count = conn.execute("SELECT COUNT(*) AS n FROM asr_providers").fetchone()['n']
    finally:
        conn.close()
    if count:
        return 0

    seeded = 0
    for item in BUILTIN_PROVIDERS:
        seeded += 1 if _insert_builtin(item) else 0
    if seeded:
        logger.info(f"已播种 {seeded} 个内置 ASR provider（从 config.py 迁移初始值）")
    return seeded


# 已退役的内置 provider（用户明确要求清掉，连行含已填的 Key 一起删）。
# 2026-11-17：gitee（模力方舟）实测全部返回 400「无可用代金券」；
# cloudflare（Workers AI）用户不要且 Key 为空。请求姿势 api='cloudflare' 仍保留给自建 provider。
# 2026-12-02：阶跃 stepfun / stepfun3 用户明确不再使用，移出 BUILTIN_PROVIDERS 并加入退役清单，
#             服务重启时由 purge_retired_providers() 清行且不会被 ensure_builtin_providers() 复活。
RETIRED_PROVIDERS = ('gitee', 'cloudflare', 'stepfun', 'stepfun3')


def purge_retired_providers() -> int:
    """删除已退役的内置 provider 行（幂等；只删 RETIRED_PROVIDERS 白名单，不动别的行）。"""
    deleted = 0
    conn = get_connection()
    try:
        for key in RETIRED_PROVIDERS:
            cur = conn.execute("DELETE FROM asr_providers WHERE key = ?", (key,))
            deleted += cur.rowcount or 0
        conn.commit()
    finally:
        conn.close()
    if deleted:
        logger.info(f"已清理 {deleted} 个退役 ASR provider: {', '.join(RETIRED_PROVIDERS)}")
    return deleted


def ensure_builtin_providers() -> int:
    """补齐**缺失**的内置 provider（幂等，升级路径）。

    为什么需要它：`seed_builtin_providers()` 只在表为空时播种，已有用户库里
    永远看不到后新增的内置 provider（2026-11-15 新增 Groq / Gitee AI / Cloudflare 时踩到）。
    这里按 key 逐条「不存在才插入」——**不覆盖任何已有行**（用户改过的端点/密钥/排序全部保留），
    且内置行本就不可删除，所以不会把用户删掉的配置复活成"新配置"。
    返回补齐条数。
    """
    added = 0
    for item in BUILTIN_PROVIDERS:
        if get_provider(item['key']):
            continue
        added += 1 if _insert_builtin(item) else 0
    if added:
        logger.info(f"已补齐 {added} 个内置 ASR provider（升级新增，未触碰已有配置）")
    return added


# ============ 应用级设置（app_settings KV） ============

def _get_setting(key: str) -> str:
    conn = get_connection()
    try:
        row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    finally:
        conn.close()
    return (row['value'] or '') if row else ''


def _set_setting(key: str, value: str) -> bool:
    conn = get_connection()
    try:
        conn.execute(
            "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = CURRENT_TIMESTAMP",
            (key, value),
        )
        conn.commit()
        return True
    except Exception as e:
        logger.error(f"写入设置 {key} 失败: {e}")
        return False
    finally:
        conn.close()


def split_default_engine(value: str) -> tuple:
    """默认引擎值 → (引擎槽位, 具体 provider)。无 `::` 时 provider 为空串。"""
    text = str(value or '').strip()
    if DEFAULT_ENGINE_SEP in text:
        engine, _, provider = text.partition(DEFAULT_ENGINE_SEP)
        return engine.strip(), provider.strip()
    return text, ''


def default_engine_error(value: str, *, require_ready: bool = True) -> str:
    """校验默认引擎值；空串表示合法，否则返回可行动原因。

    `require_ready=False` 只校验形状（读取旧设置用）：provider 被停用/密钥被清掉时
    仍保留用户选择，由 recommended_engine() 显示降级，而不是悄悄把设置抹成空串。
    """
    text = str(value or '').strip()
    if not text:
        return ''
    engine, provider = split_default_engine(text)
    if engine not in VALID_TRANSCRIBE_ENGINES:
        return (f'默认引擎非法：{text}'
                f"（可选 {' / '.join(VALID_TRANSCRIBE_ENGINES)}，或 engine::provider）")
    if not provider:
        return ''
    if engine not in VALID_ENGINES:
        return f'默认引擎非法：{text}（本地引擎不支持指定服务商）'
    row = get_provider(provider)
    if not row:
        return f'默认引擎非法：服务商「{provider}」不存在'
    if row.get('engine') != engine:
        return (f'默认引擎非法：服务商「{provider}」属于 {row.get("engine")} 槽位，'
                f'与 {engine} 不符')
    if not require_ready:
        return ''
    if not row.get('enabled'):
        return f'默认引擎非法：服务商「{provider}」已停用'
    api_key = str(row.get('api_key') or '')
    if not row.get('endpoint') or not api_key or '****' in api_key:
        return f'默认引擎非法：服务商「{provider}」端点或密钥未配置'
    return ''


def get_default_engine() -> str:
    """用户设置的默认转录引擎（含 `engine::provider`）；未设置或形状非法时返回空串。"""
    value = _get_setting(SETTING_DEFAULT_ENGINE)
    return value if not default_engine_error(value, require_ready=False) else ''


def set_default_engine(engine: str) -> bool:
    """设置默认转录引擎；**空串 = 清除设置**（恢复"免费优先"自动推荐）。非法值拒绝返回 False。"""
    reason = default_engine_error(engine)
    if reason:
        logger.warning(reason)
        return False
    return _set_setting(SETTING_DEFAULT_ENGINE, str(engine or '').strip())


def get_whisper_model() -> str:
    """Whisper 档位（未设置/非法 → config.DEFAULT_WHISPER_MODEL）"""
    value = _get_setting(SETTING_WHISPER_MODEL)
    return value if value in VALID_WHISPER_SIZES else DEFAULT_WHISPER_MODEL


def set_whisper_model(size: str) -> bool:
    if size not in VALID_WHISPER_SIZES:
        return False
    return _set_setting(SETTING_WHISPER_MODEL, size)


def get_whisper_device() -> str:
    """转录设备（auto/cuda/cpu；未设置 → auto）"""
    value = _get_setting(SETTING_WHISPER_DEVICE)
    return value if value in VALID_WHISPER_DEVICES else 'auto'


def set_whisper_device(device: str) -> bool:
    if device not in VALID_WHISPER_DEVICES:
        return False
    return _set_setting(SETTING_WHISPER_DEVICE, device)
