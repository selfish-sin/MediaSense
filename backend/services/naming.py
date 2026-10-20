"""文件命名单点（导出 / 下载素材公共）。

**为什么单独立一个模块**：导出 4 格式、批量 ZIP、下载素材三处此前各自处理文件名，
`routers/export.py._sanitize_title` 会把《》、，、-、· 等标点**全部删掉**并硬截断到
50 字符，长标题因此变成一长串粘连文字（实测：「北京中医药大学刘景源讲温病学72集全
国家中医药管理局02年发起全国示范教程_p34_34温病学春温热灼真阴.docx」），用户根本
认不出是哪个视频；标题为空时还会落到 `AI总结_<job_id>` 这种零信息量名字。
本模块是唯一实现，**勿在别处再抄一份文件名清洗逻辑**。

不变量：
- 只剔除 Windows 非法字符（``\\ / : * ? " < > |``）与控制字符，**保留中文标点**与空格；
- 结果长度 ≤ ``max_len`` 个码点，且不以点号/空格结尾（Windows 路径不允许）；
- 空结果不编造名字：由调用方经 ``fallback`` / ``export_basename`` 兜底。
"""
import re
from pathlib import Path

# Windows 保留字符 + ASCII 控制符 + DEL
_ILLEGAL_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]')
_WHITESPACE = re.compile(r'\s+')
# B站 BV 号（固定 BV + 10 位）
_BV_RE = re.compile(r'BV[0-9A-Za-z]{10}')
# YouTube：watch?v= / youtu.be/ / shorts/ / embed/ / live/
_YT_RE = re.compile(r'(?:v=|youtu\.be/|shorts/|embed/|live/)([0-9A-Za-z_-]{11})')
# 上传暂存名前缀：<8位hex>_原名.ext（routers/jobs.py 生成，标识"服务端创建的暂存文件"）
_STAGED_PREFIX_RE = re.compile(r'^[0-9a-f]{8}_')
# Windows 保留设备名（不能直接当文件名主干）
_RESERVED_NAMES = frozenset(
    ['CON', 'PRN', 'AUX', 'NUL']
    + [f'COM{i}' for i in range(1, 10)]
    + [f'LPT{i}' for i in range(1, 10)]
)

DEFAULT_MAX_LEN = 80


def safe_basename(name, *, max_len: int = DEFAULT_MAX_LEN, fallback: str = '') -> str:
    """清洗为可读的文件名主干（不含扩展名）。

    保留中文标点与空格（只折叠连续空白为单个空格），超长按码点截断。

    ★ 顺序敏感：必须**先**把 \\t\\n\\r 等空白折叠成空格**再**剔控制字符——反过来
    会把换行/制表符直接删掉，导致相邻文字粘连（「多个\\t空白」→「多个空白」）。
    """
    text = _WHITESPACE.sub(' ', str(name or ''))
    text = _ILLEGAL_CHARS.sub('', text).strip(' .')
    if len(text) > max_len:
        text = text[:max_len].strip(' .')
    return text or fallback


def staged_original_name(name) -> str:
    """上传暂存名 → 原始文件名（剥掉 8 位 hex 前缀）。

    暂存名形如 ``a1b2c3d4_第01讲.mp4``（前缀是"服务端创建的暂存文件"标识，
    见 ``routers/jobs.STAGED_UPLOAD_PATTERN``）。任务目录里要用**原名**：
    任务标题取的是文件名主干，带前缀会让历史页/批量面板显示成
    ``a1b2c3d4_第01讲``，用户认不出自己的文件。
    """
    text = str(name or '')
    return _STAGED_PREFIX_RE.sub('', text) or text


def safe_filename(name, *, max_len: int = DEFAULT_MAX_LEN, fallback: str = 'file') -> str:
    """完整文件名（含扩展名）清洗：主干走 ``safe_basename``，扩展名原样保留。

    - 保留原扩展名大小写（``.mp4`` / ``.MP4`` 不互相改写，避免与来源文件对不上）；
    - 主干命中 Windows 保留设备名（``CON`` / ``NUL`` / ``COM1``…）时加下划线前缀：
      暂存目录里因为带 hex 前缀所以合法，剥掉前缀后直接用会创建失败；
    - ★ 不走 ``Path`` 解析扩展名：Windows 上 ``Path('a:b.mp4')`` 被当成「盘符 a: 的
      相对路径」，主干/扩展名会解析成完全另一回事（``b`` / ``.mp4``），文件名直接错位。
      这里自己按最后一个点切。
    """
    text = str(name or '').strip()
    stem, dot, ext = text.rpartition('.')
    if not dot or not stem:
        stem, ext = text, ''
    cleaned = safe_basename(stem, max_len=max_len)
    if cleaned.upper() in _RESERVED_NAMES:
        cleaned = f'_{cleaned}'
    if not cleaned:
        cleaned = fallback
    suffix = _ILLEGAL_CHARS.sub('', ext).strip(' .')
    return f'{cleaned}.{suffix}' if suffix else cleaned


def extract_video_id(url) -> str:
    """从 URL 提取平台视频 ID（B站 BV 号优先，其次 YouTube video id）。"""
    if not url:
        return ''
    url = str(url)
    match = _BV_RE.search(url)
    if match:
        return match.group(0)
    match = _YT_RE.search(url)
    if match:
        return match.group(1)
    return ''


def derived_sibling(path, *, stem_suffix: str = '', suffix: str = '', extension: str | None = None) -> str:
    """在同目录派生一个新文件名（原文件不动）。

    - ``stem_suffix``：追加到主干后面（``a`` → ``a__summary``）
    - ``suffix``：追加到完整文件名后面、扩展名之前（``a.txt`` → ``a.raw.txt``）
    - ``extension``：替换扩展名（``a.txt`` → ``a__summary.md``）；**不传则保留原扩展名**

    ★ 禁止用 ``path.replace('.txt', ...)`` 干这件事（2026-10-13 修复）：
      ``str.replace`` 是**全串替换**，而媒体文件名来自 yt-dlp 的 ``%(title)s``
      （见 ``services/downloader.py`` 的 ``output_template``），标题里只要含 ``.txt``
      （如「Python.txt 教程」），每一处都会被替换掉，产出 ``Python__md 教程__md``
      这种错乱名；文件名再长一点还会撞 Windows 的 ENAMETOOLONG 让整个任务失败。
    """
    p = Path(str(path))
    stem = p.stem + stem_suffix
    ext = p.suffix if extension is None else extension
    return str(p.with_name(stem + suffix + ext))


def export_basename(job, *, max_len: int = DEFAULT_MAX_LEN) -> str:
    """任务导出/下载名主干：标题 → 平台视频 ID（BV/YT）→ ``job_{id}``。

    兜底链保证导出名始终可辨识，杜绝 ``AI总结_<job_id>`` 这类无信息量名字。
    """
    job = job or {}
    base = safe_basename(job.get('title'), max_len=max_len)
    if base:
        return base
    video_id = extract_video_id(job.get('input_url'))
    if video_id:
        return video_id
    job_id = job.get('id') or ''
    if not job_id:
        return 'result'
    return safe_basename(f"job_{job_id}", max_len=max_len, fallback='result')
