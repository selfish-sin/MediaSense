"""导出命名单点（2026-10-29，批量导出 / 单篇导出）。

**为什么单独立模块**：原批量 ZIP 用 `{标题}.md` 平铺，标题长就是一团粘连文字；
ZIP 名是 `{首篇}等N个.zip`，没有日期、看不出内容。这里把命名规则收成纯函数：

- 单篇：`{标题}_{总结类型}[_vN].docx`
- 批量：ZIP 内每任务一个文件夹 `{序号}_{日期}_{平台}_{标题≤30}_{类型}`，
  文件夹内短名（`AI总结.md` / `字幕.srt` / …）——标题只出现一次。
- ZIP：`{首篇标题≤40}等N篇_{YYYYMMDD}.zip`（N=1 时无「等N篇」）。

清洗仍走 `services/naming`（保留中文标点、剔 Windows 非法字符），不在这里写第二份。
"""
import re
from datetime import datetime, timezone, timedelta

from services.naming import safe_basename

# 平台内部值 → 导出物里给用户看的短名
PLATFORM_LABELS = {
    'bilibili': 'B站',
    'bili': 'B站',
    'youtube': 'YouTube',
    'douyin': '抖音',
    'iesdouyin': '抖音',
}

# 内容 key → 文件夹内文件名主干（扩展名由调用方给）
CONTENT_LABELS = {
    'result': 'AI总结',
    'transcript': '转录文本',
    'clean': '转录文本_纯净版',
    'raw': '转录文本_校正前',
    'subtitle': '字幕',
    'audio': '纯音频',
    'video': '视频',
    'meta': '任务信息',
}

# 内容 key → job.files 里的键
CONTENT_FILE_KEYS = {
    'transcript': 'txt',
    'clean': 'txt_clean',
    'raw': 'txt_raw',
    'subtitle': 'srt',
    'audio': 'audio',
    'video': 'video',
}

_DATE_RE = re.compile(r'^(\d{4})-(\d{2})-(\d{2})')

# 业务时区固定东八区：导出物上写 UTC 会与用户本地时间差 8 小时
_LOCAL_TZ = timezone(timedelta(hours=8))


def _parse_created_at(value):
    """把 DB 的 UTC 时间（`YYYY-MM-DD HH:MM:SS` / ISO）解析成 aware datetime。"""
    text = str(value or '').strip()
    if not text:
        return None
    try:
        if 'T' in text:
            parsed = datetime.fromisoformat(text.replace('Z', '+00:00'))
        else:
            parsed = datetime.strptime(text[:19], '%Y-%m-%d %H:%M:%S')
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def created_date(job) -> str:
    """任务创建日期（本地 +08，`YYYY-MM-DD`）；解析不出来用今天。"""
    parsed = _parse_created_at((job or {}).get('created_at'))
    if parsed is None:
        return datetime.now(_LOCAL_TZ).strftime('%Y-%m-%d')
    return parsed.astimezone(_LOCAL_TZ).strftime('%Y-%m-%d')


def created_datetime_text(job) -> str:
    """清单里展示的创建时间（本地 +08，`YYYY-MM-DD HH:MM`）。"""
    parsed = _parse_created_at((job or {}).get('created_at'))
    if parsed is None:
        return str((job or {}).get('created_at') or '-')
    return parsed.astimezone(_LOCAL_TZ).strftime('%Y-%m-%d %H:%M')


def summary_type_label(key) -> str:
    """总结类型 key → 中文名（`config.SUMMARY_TYPES`），未知 key 原样保留。"""
    key = str(key or '').strip()
    if not key:
        return ''
    try:
        from config import SUMMARY_TYPES
        name = (SUMMARY_TYPES.get(key) or {}).get('name')
    except Exception:
        name = None
    return safe_basename(name or key, max_len=20)


def platform_label(platform) -> str:
    text = str(platform or '').strip()
    if not text:
        return ''
    return PLATFORM_LABELS.get(text.lower(), safe_basename(text, max_len=10))


def job_title(job, *, max_len: int = 40) -> str:
    """任务可读标题：title → 平台视频 ID → `任务 {id}`（与 export_basename 同一兜底链）。"""
    from services.naming import export_basename
    return safe_basename(export_basename(job or {}), max_len=max_len, fallback='未命名')


def job_folder_name(job, index: int, *, include_type: bool = True) -> str:
    """批量 ZIP 内的任务文件夹名：`01_2026-10-29_B站_标题_深度解读`。

    `include_type=False` 时不带总结类型：这次导出没有勾「AI 总结」时，
    文件夹还写「深度解读」会让人以为里面有总结（实际只有字幕/音频）。
    """
    job = job or {}
    parts = [
        f'{int(index):02d}',
        created_date(job),
        platform_label(job.get('platform')),
        job_title(job, max_len=30),
    ]
    if include_type:
        parts.append(summary_type_label(job.get('summary_type')))
    return '_'.join(part for part in parts if part)


def unique_folder_name(base: str, seen: dict) -> str:
    """同名任务追加序号，保证 ZIP 内文件夹唯一（`seen` 由调用方跨任务持有）。"""
    name = base
    if name in seen:
        seen[name] += 1
        name = f'{base}_{seen[name]}'
    else:
        seen[base] = 1
    return name


def archive_name(jobs, *, now=None) -> str:
    """ZIP 下载名：`{首篇标题}等N篇_{YYYYMMDD}.zip`；单个任务不带「等N篇」。"""
    jobs = list(jobs or [])
    stamp = (now or datetime.now(_LOCAL_TZ)).strftime('%Y%m%d')
    if not jobs:
        return f'导出_{stamp}.zip'
    first = job_title(jobs[0], max_len=40)
    if len(jobs) == 1:
        return f'{first}_{stamp}.zip'
    return f'{first}等{len(jobs)}篇_{stamp}.zip'


def single_export_basename(job, version=None) -> str:
    """单篇导出名主干：`{标题}_{总结类型}[_vN]`。"""
    job = job or {}
    title = safe_basename(job.get('title'), max_len=60)
    if not title:
        # 无标题的老任务：沿用 export_basename 的兜底链（平台视频 ID → job_xxx）
        title = job_title(job, max_len=60)
    parts = [
        title,
        summary_type_label(job.get('summary_type')),
    ]
    if version:
        parts.append(f'v{int(version)}')
    parts = [part for part in parts if part]
    if not parts:
        return job_title(job, max_len=60)
    return '_'.join(parts)


def content_filename(content: str, ext: str) -> str:
    """文件夹内文件名：`AI总结.md` / `字幕.srt` / `纯音频.m4a`。"""
    label = CONTENT_LABELS.get(content, content)
    ext = str(ext or '').lstrip('.').lower()
    return f'{label}.{ext}' if ext else label
