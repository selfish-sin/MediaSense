"""
YouTube Tool V2 - 导出路由 (Word/PDF/HTML/TXT/批量ZIP)

★ 渲染全部委托 `services/md_render`：那里是唯一解析点（markdown-it token → 块结构），
  四个格式各一个渲染器。本模块只做「校验 → 调渲染 → FileResponse」。

★ 2026-10-29 批量导出升级：
  - 内容可选（结果 / 转录 / 纯净文本 / 校正前原文 / 字幕 / 音频 / 视频 / 任务信息）
  - ZIP 内每任务一个文件夹（命名规则见 `services/export_naming`），根目录带 `清单.md`
  - ZIP 落盘到 `data/exports/`，返回下载 URL（浏览器直下，GB 级包不进前端内存）
  - 含音视频时按媒体总量设闸，超限 413，用户二次确认后放行
"""
import asyncio
import logging
import os
import tempfile
import uuid
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

import config
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from models.schemas import (
    BatchExportPreviewRequest,
    BatchExportRequest,
    ExportRequest,
)
from db.job_repo import get_job, get_summary_version
from config import DATA_DIR
from services import export_naming, md_render
from services.naming import safe_filename
from routers.download import resolve_data_file

logger = logging.getLogger(__name__)
router = APIRouter()

EXPORT_DIR = DATA_DIR / "exports"
EXPORT_DIR.mkdir(parents=True, exist_ok=True)

DOCX_MEDIA = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

# 结果格式白名单（与前端下拉一致）
RESULT_FORMATS = ('md', 'docx', 'pdf', 'html', 'txt')
# 从 job.files 直接搬文件的内容（音频/视频体积大，用 STORED 不浪费 CPU）
MEDIA_CONTENTS = ('audio', 'video')
FILE_CONTENTS = ('transcript', 'clean', 'raw', 'subtitle')

# 媒体总量上限：config.py 是用户本地文件（gitignored），老安装没有该常量，getattr 兜底
MEDIA_LIMIT_BYTES = (
    getattr(config, 'BATCH_EXPORT_MEDIA_LIMIT_MB',
            int(os.getenv('YT_BATCH_EXPORT_MEDIA_LIMIT_MB', '2048')))
    * 1024 * 1024
)


# ============ 单篇导出 ============

def _load_job(req: ExportRequest) -> Dict[str, Any]:
    """取任务并校验可导出（404 任务不存在 / 400 无结果文本）。

    ★ 2026-10-11 支持指定历史版本：req.version 非空时，返回**该版本视图**——
      result_text / summary_type / model / tags / summary_version 全部取自 summary_history，
      而不是 jobs 表的最新版。四个格式与 doc_meta（文档信息）都只消费这一个 dict，
      所以版本一致只需在这里做一次，不会出现「正文是 v1、文档信息写 v2 模型」的分裂。
      传当前最新版版本号等同不传（前端两种路径都要能用）。
    """
    job = get_job(req.job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"任务 {req.job_id} 不存在")
    if not job.get('result_text'):
        raise HTTPException(status_code=400, detail="任务没有结果文本")

    version = getattr(req, 'version', None)
    if not version:
        return {**job, '_export_version': None}

    current_version = job.get('summary_version') or 1
    if version == current_version:
        return {**job, '_export_version': None}  # 就是当前版本，无需查历史表

    ver = get_summary_version(req.job_id, version)
    if not ver:
        raise HTTPException(status_code=404, detail=f"版本 v{version} 不存在，无法导出")
    if not (ver.get('result_text') or '').strip():
        raise HTTPException(status_code=400, detail=f"版本 v{version} 没有结果文本，无法导出")

    return {**job,
            'result_text': ver['result_text'],
            'summary_type': ver.get('summary_type') or job.get('summary_type', ''),
            'model': ver.get('model') or job.get('model', ''),
            'tags': ver.get('tags') or [],
            'summary_version': version,
            '_export_version': version}


def _paths(job: Dict[str, Any], ext: str) -> Tuple[Path, str]:
    """(磁盘路径, 对外下载名)——磁盘名附 job_id 短码防同标题互相覆盖。

    ★ 2026-10-29 对外名改为 `{标题}_{总结类型}[_vN]`：同名视频的不同总结类型
      （如「深度解读」「学习笔记」）此前导出后完全分不出哪个是哪个。
    ★ 历史版本仍带 vN 后缀：否则同一任务先导 v1 再导 v2 会写同一个磁盘路径。
    """
    download_name = export_naming.single_export_basename(job, job.get('_export_version'))
    stem = f"{download_name}_{job['id'][:8]}"
    return EXPORT_DIR / f"{stem}.{ext}", download_name


@router.post("/docx")
async def export_docx(req: ExportRequest):
    """导出为 Word 文档（python-docx，渲染见 services/md_render.render_docx）"""
    job = _load_job(req)
    output_path, download_name = _paths(job, "docx")
    try:
        await asyncio.to_thread(md_render.render_docx, job, job['result_text'], output_path)
    except ImportError as exc:
        raise HTTPException(status_code=500, detail="python-docx 未安装，请运行: pip install python-docx") from exc
    except Exception as exc:
        logger.error(f"Word 生成失败 job={job['id']}: {exc}")
        raise HTTPException(status_code=500, detail=f"Word 生成失败: {exc}") from exc
    return FileResponse(path=str(output_path), filename=f"{download_name}.docx", media_type=DOCX_MEDIA)


@router.post("/pdf")
async def export_pdf(req: ExportRequest):
    """导出为 PDF（渲染见 services/md_render.render_pdf：weasyprint 优先 → fpdf2 兜底）"""
    job = _load_job(req)
    output_path, download_name = _paths(job, "pdf")
    try:
        await asyncio.to_thread(md_render.render_pdf, job, job['result_text'], output_path)
    except Exception as exc:
        logger.error(f"PDF 生成失败 job={job['id']}: {exc}")
        raise HTTPException(status_code=500, detail=f"PDF 生成失败: {exc}") from exc
    return FileResponse(path=str(output_path), filename=f"{download_name}.pdf", media_type="application/pdf")


@router.post("/html")
async def export_html(req: ExportRequest):
    """导出为 HTML 页面"""
    job = _load_job(req)
    output_path, download_name = _paths(job, "html")
    content = md_render.render_html(job, job['result_text'])
    await asyncio.to_thread(output_path.write_text, content, 'utf-8')
    return FileResponse(path=str(output_path), filename=f"{download_name}.html", media_type="text/html")


@router.post("/txt")
async def export_txt(req: ExportRequest):
    """导出为纯文本"""
    job = _load_job(req)
    output_path, download_name = _paths(job, "txt")
    content = md_render.render_text(job, job['result_text'])
    await asyncio.to_thread(output_path.write_text, content, 'utf-8')
    return FileResponse(path=str(output_path), filename=f"{download_name}.txt", media_type="text/plain")


# ============ 批量导出（2026-10-29 升级） ============

def _format_size(bytes_val: int) -> str:
    """延迟复用 jobs.py 的实现，避免模块导入期循环依赖。"""
    from routers.jobs import format_size
    return format_size(bytes_val)


def _normalize_contents(contents: List[str]) -> List[str]:
    """去重 + 白名单校验（按用户勾选顺序保留）。"""
    normalized: List[str] = []
    for item in contents or []:
        key = str(item or '').strip()
        if key and key not in normalized:
            normalized.append(key)
    if not normalized:
        raise HTTPException(status_code=400, detail="至少选择一项导出内容")
    unknown = [key for key in normalized if key not in export_naming.CONTENT_LABELS]
    if unknown:
        raise HTTPException(status_code=400, detail=f"不支持的导出内容: {', '.join(unknown)}")
    return normalized


def _normalize_format(fmt: str) -> str:
    value = str(fmt or 'md').strip().lower()
    if value not in RESULT_FORMATS:
        raise HTTPException(status_code=400, detail=f"不支持的导出格式: {value}")
    return value


def _assert_job_ids(job_ids: List[str]) -> List[str]:
    ids = [str(job_id) for job_id in (job_ids or []) if job_id]
    if not ids:
        raise HTTPException(status_code=400, detail="job_ids 不能为空")
    # 数量上限：打包是同步 IO，无上限时会变成一次长时间阻塞的请求
    from routers.jobs import assert_batch_size
    assert_batch_size(ids)
    return ids


def _job_file(job: Dict[str, Any], content: str) -> Optional[Path]:
    """取 job.files 里的文件；缺失或越界一律返回 None（打包时记为跳过）。"""
    key = export_naming.CONTENT_FILE_KEYS.get(content)
    raw = (job.get('files') or {}).get(key) if key else None
    if not raw:
        return None
    try:
        return resolve_data_file(str(raw))
    except HTTPException:
        return None
    except (OSError, ValueError):
        return None


def _available_contents(job: Dict[str, Any], contents: List[str]) -> List[str]:
    available: List[str] = []
    for content in contents:
        if content == 'meta':
            available.append(content)
        elif content == 'result':
            if (job.get('result_text') or '').strip():
                available.append(content)
        elif _job_file(job, content):
            available.append(content)
    return available


def _content_bytes(job: Dict[str, Any], contents: List[str]) -> int:
    total = 0
    if 'result' in contents:
        total += len((job.get('result_text') or '').encode('utf-8'))
    for content in FILE_CONTENTS + MEDIA_CONTENTS:
        if content not in contents:
            continue
        path = _job_file(job, content)
        if path:
            try:
                total += path.stat().st_size
            except OSError:
                pass
    return total


def _media_bytes(job: Dict[str, Any], contents: List[str]) -> int:
    total = 0
    for content in MEDIA_CONTENTS:
        if content not in contents:
            continue
        path = _job_file(job, content)
        if path:
            try:
                total += path.stat().st_size
            except OSError:
                pass
    return total


def _folder_name(job: Dict[str, Any], index: int, contents: List[str]) -> str:
    """ZIP 内文件夹名：只有「这次真的会导出该任务的总结」时才带总结类型。

    否则失败/无结果任务的文件夹会写「综合总结」，打开却只有字幕或任务信息。
    """
    include_type = 'result' in contents and bool((job.get('result_text') or '').strip())
    return export_naming.job_folder_name(job, index, include_type=include_type)


def _contents_desc(contents: List[str], fmt: str) -> str:
    parts = []
    for content in contents:
        label = export_naming.CONTENT_LABELS.get(content, content)
        parts.append(f'{label}（{fmt}）' if content == 'result' else label)
    return '、'.join(parts)


def _missing_reason(contents: List[str], available: List[str]) -> str:
    missing = [export_naming.CONTENT_LABELS.get(c, c) for c in contents if c not in available]
    return f"无可用内容（缺：{'、'.join(missing)}）" if missing else '无可用内容'


def _md_cell(value) -> str:
    text = str(value or '').replace('|', '\\|').replace('\n', ' ').strip()
    return text or '—'


def _job_meta_md(job: Dict[str, Any], produced: List[str], skips: List[Tuple[str, str]]) -> str:
    """任务信息.md：单个任务的可读卡片（导出物的"身份证"）。"""
    title = export_naming.job_title(job, max_len=200)
    rows: List[str] = []
    for label, value in (
        ('平台', export_naming.platform_label(job.get('platform'))),
        ('链接', job.get('input_url')),
        ('创建时间', export_naming.created_datetime_text(job)),
        ('总结类型', export_naming.summary_type_label(job.get('summary_type'))),
        ('模型', job.get('model')),
        ('标签', '、'.join(job.get('tags') or [])),
        ('任务 ID', job.get('id')),
    ):
        if value:
            rows.append(f'| {label} | {_md_cell(value)} |')

    lines = [f'# {title}', '', '| 项 | 值 |', '|---|---|', *rows]
    if produced:
        lines += ['', '## 导出文件', '', *[f'- `{name}`' for name in produced]]
    if skips:
        lines += ['', '## 未导出', '', *[f'- {label}：{reason}' for label, reason in skips]]
    return '\n'.join(lines) + '\n'


def _manifest_md(rows: List[Dict[str, Any]], contents: List[str], fmt: str,
                 included: int, now: datetime) -> str:
    """根目录清单.md：一眼看清这一包是什么、每个任务产出了什么、谁被跳过。"""
    lines = [
        '# 批量导出清单',
        '',
        f'- 导出时间：{now:%Y-%m-%d %H:%M}',
        f'- 任务数：{len(rows)}（导出 {included}，跳过 {len(rows) - included}）',
        f'- 导出内容：{_contents_desc(contents, fmt)}',
        '',
        '| # | 标题 | 平台 | 创建时间 | 总结类型 | 产出 / 原因 |',
        '|---|---|---|---|---|---|',
    ]
    for row in rows:
        job = row['job']
        title = _md_cell(export_naming.job_title(job, max_len=120))
        url = str(job.get('input_url') or '').strip()
        if url:
            title = f'[{title}]({url})'
        if row['produced']:
            result_text = '、'.join(row['produced'])
            if row.get('skips'):
                # 部分内容缺失也要在清单里写明原因，不能因为导出了结果就静默少文件
                skipped_text = '、'.join(f'{label}：{why}' for label, why in row['skips'])
                result_text += f'（跳过：{skipped_text}）'
            result = _md_cell(result_text)
        else:
            result = _md_cell(f"跳过：{row['reason']}")
        lines.append(
            '| {} | {} | {} | {} | {} | {} |'.format(
                _md_cell(row['index']),
                title,
                _md_cell(export_naming.platform_label(job.get('platform'))),
                _md_cell(export_naming.created_datetime_text(job)),
                _md_cell(export_naming.summary_type_label(job.get('summary_type'))),
                result,
            )
        )
    return '\n'.join(lines) + '\n'


def _build_archive(
    jobs: List[Dict[str, Any]],
    contents: List[str],
    fmt: str,
    zip_path: Path,
) -> Dict[str, Any]:
    """同步打包（由 `asyncio.to_thread` 调用）：磁盘 → ZIP，不把素材读进内存。"""
    now = datetime.now()
    seen_folders: Dict[str, int] = {}
    rows: List[Dict[str, Any]] = []
    included = 0

    with tempfile.TemporaryDirectory(prefix='export_') as tmp:
        tmp_dir = Path(tmp)
        with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zf:
            for index, job in enumerate(jobs, 1):
                folder_base = _folder_name(job, index, contents)
                folder = export_naming.unique_folder_name(folder_base, seen_folders)
                produced: List[str] = []
                skips: List[Tuple[str, str]] = []

                # 1) AI 总结（md/html/txt 直接写字串；docx/pdf 渲染到临时文件）
                if 'result' in contents:
                    text = (job.get('result_text') or '').strip()
                    if not text:
                        skips.append(('AI总结', '无结果文本'))
                    else:
                        name = export_naming.content_filename('result', fmt)
                        arcname = f'{folder}/{name}'
                        try:
                            if fmt == 'md':
                                title = job.get('title') or f"任务 {job.get('id', '')}"
                                zf.writestr(arcname, f'# {title}\n\n{text}\n')
                            elif fmt == 'html':
                                zf.writestr(arcname, md_render.render_html(job, text))
                            elif fmt == 'txt':
                                zf.writestr(arcname, md_render.render_text(job, text))
                            else:
                                tmp_file = tmp_dir / f'{uuid.uuid4().hex}.{fmt}'
                                if fmt == 'docx':
                                    md_render.render_docx(job, text, tmp_file)
                                else:
                                    md_render.render_pdf(job, text, tmp_file)
                                zf.write(tmp_file, arcname)
                            produced.append(name)
                        except Exception as exc:  # 单任务渲染失败不拖垮整包
                            logger.error(f"批量导出渲染失败 job={job.get('id')} fmt={fmt}: {exc}")
                            skips.append(('AI总结', f'渲染失败：{exc}'))

                # 2) 字幕 / 转录类文本（小文件，读进内存写字串即可）
                for content in FILE_CONTENTS:
                    if content not in contents:
                        continue
                    label = export_naming.CONTENT_LABELS[content]
                    path = _job_file(job, content)
                    if not path:
                        skips.append((label, '文件不存在或已被清理'))
                        continue
                    name = export_naming.content_filename(content, path.suffix or '.txt')
                    try:
                        zf.writestr(f'{folder}/{name}', path.read_bytes())
                        produced.append(name)
                    except OSError as exc:
                        skips.append((label, f'读取失败：{exc}'))

                # 3) 音视频：直接搬磁盘文件，已压缩格式不再 deflate
                for content in MEDIA_CONTENTS:
                    if content not in contents:
                        continue
                    label = export_naming.CONTENT_LABELS[content]
                    path = _job_file(job, content)
                    if not path:
                        skips.append((label, '文件不存在或已被清理'))
                        continue
                    name = export_naming.content_filename(content, path.suffix or '.bin')
                    try:
                        zf.write(path, f'{folder}/{name}', compress_type=zipfile.ZIP_STORED)
                        produced.append(name)
                    except OSError as exc:
                        skips.append((label, f'读取失败：{exc}'))

                # 4) 任务信息：勾选了就写；它本身也算产出（只有 meta 也可导）
                if 'meta' in contents:
                    name = export_naming.content_filename('meta', 'md')
                    zf.writestr(f'{folder}/{name}', _job_meta_md(job, produced, skips))
                    produced.append(name)

                if produced:
                    included += 1
                    rows.append({'index': f'{index:02d}', 'job': job,
                                 'produced': produced, 'skips': skips, 'reason': ''})
                else:
                    reason = '；'.join(f'{label}：{why}' for label, why in skips) or '无可用内容'
                    rows.append({'index': f'{index:02d}', 'job': job,
                                 'produced': [], 'skips': skips, 'reason': reason})

            # 5) 根清单最后写（需要所有行的结果）
            zf.writestr('清单.md', _manifest_md(rows, contents, fmt, included, now))

    return {'included': included, 'rows': rows}


@router.post("/batch/preview")
async def preview_batch(req: BatchExportPreviewRequest):
    """批量导出预估：体积、各内容可用数量、跳过项、文件夹名样例。

    前端用它显示「已选 N 项 · 预计 X MB」和「含字幕 N / 缺结果 M」，
    命名样例由后端给（避免前后端各维护一套命名规则导致预览与实际不一致）。
    """
    job_ids = _assert_job_ids(req.job_ids)
    contents = _normalize_contents(req.contents)
    fmt = _normalize_format(req.format)

    counts = {content: 0 for content in contents}
    skipped: List[Dict[str, str]] = []
    exportable: List[Dict[str, Any]] = []
    total_bytes = 0
    media_bytes = 0

    for job_id in job_ids:
        job = get_job(job_id)
        if not job:
            skipped.append({'job_id': job_id, 'title': '', 'reason': '任务不存在'})
            continue
        available = _available_contents(job, contents)
        if not available:
            skipped.append({
                'job_id': job_id,
                'title': export_naming.job_title(job, max_len=40),
                'reason': _missing_reason(contents, available),
            })
            continue
        for content in available:
            counts[content] += 1
        total_bytes += _content_bytes(job, available)
        media_bytes += _media_bytes(job, available)
        exportable.append(job)

    return {
        'job_count': len(job_ids),
        'exportable_count': len(exportable),
        'total_bytes': total_bytes,
        'total_size_desc': _format_size(total_bytes),
        'media_bytes': media_bytes,
        'limit_bytes': MEDIA_LIMIT_BYTES,
        'format': fmt,
        'counts': counts,
        'skipped': skipped,
        'samples': [
            _folder_name(job, index, contents)
            for index, job in enumerate(exportable[:3], 1)
        ],
    }


@router.post("/batch")
async def export_batch(req: BatchExportRequest):
    """批量导出：按勾选内容打包成 ZIP（每任务一个文件夹 + 根清单）。

    - 未完成任务/缺内容不报错：跳过该项，清单里写明原因
    - 含音视频且媒体总量超上限：413，前端二次确认后带 confirm_large=true 重试
    - ZIP 落盘到 data/exports，返回 JSON 下载 URL（浏览器直下，不占前端内存）
    - 非倒序、按请求的 job_ids 顺序打包
    """
    job_ids = _assert_job_ids(req.job_ids)
    contents = _normalize_contents(req.contents)
    fmt = _normalize_format(req.format)

    jobs: List[Dict[str, Any]] = []
    missing: List[Dict[str, str]] = []
    media_bytes = 0
    for job_id in job_ids:
        job = get_job(job_id)
        if not job:
            missing.append({'job_id': job_id, 'title': '', 'reason': '任务不存在'})
            continue
        available = _available_contents(job, contents)
        if not available:
            missing.append({
                'job_id': job_id,
                'title': export_naming.job_title(job, max_len=40),
                'reason': _missing_reason(contents, available),
            })
            continue
        jobs.append(job)
        media_bytes += _media_bytes(job, contents)

    if not jobs:
        raise HTTPException(status_code=400, detail="选中的任务都没有可导出的内容")

    if media_bytes > MEDIA_LIMIT_BYTES and not req.confirm_large:
        raise HTTPException(
            status_code=413,
            detail=(
                f"选中音频/视频约 {_format_size(media_bytes)}，超过单次打包上限 "
                f"{_format_size(MEDIA_LIMIT_BYTES)}。请减少任务或去掉音视频后重试；"
                "确认要打包请再点一次「仍然导出」。"
            ),
        )

    download_name = export_naming.archive_name(jobs)
    zip_path = EXPORT_DIR / f"batch_{datetime.now():%Y%m%d-%H%M%S}_{uuid.uuid4().hex[:8]}.zip"

    try:
        result = await asyncio.to_thread(_build_archive, jobs, contents, fmt, zip_path)
    except Exception as exc:
        zip_path.unlink(missing_ok=True)
        logger.error(f"批量导出失败: {exc}")
        raise HTTPException(status_code=500, detail=f"打包失败: {exc}") from exc

    if not result['included']:
        zip_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="选中的任务都没有可导出的内容")

    skipped = missing + [
        {
            'job_id': row['job'].get('id', ''),
            'title': export_naming.job_title(row['job'], max_len=40),
            'reason': row['reason'],
        }
        for row in result['rows'] if not row['produced']
    ]
    size = zip_path.stat().st_size
    download_url = (
        '/api/export/archive'
        f'?path={quote(str(zip_path))}&name={quote(download_name)}'
    )
    return {
        'download_url': download_url,
        'filename': download_name,
        'size': size,
        'size_desc': _format_size(size),
        'included': result['included'],
        'skipped': skipped,
        'contents': contents,
        'format': fmt,
    }


@router.get("/archive")
async def download_archive(path: str, name: Optional[str] = None):
    """下载已打包的 ZIP（只允许 data/exports 内的文件，防止被当成任意文件读取接口）。

    两步式下载（POST 打包 → GET 直下）是为了 GB 级素材包：浏览器流式落盘，
    不经过前端 Blob 内存。产物由存储清理的 `export_ttl_days`（7 天）回收。
    """
    target = Path(path).resolve()
    export_root = EXPORT_DIR.resolve()
    if not target.is_file() or not target.is_relative_to(export_root):
        raise HTTPException(status_code=404, detail="导出文件不存在或已过期，请重新导出")
    if target.suffix.lower() != '.zip':
        raise HTTPException(status_code=400, detail="只能下载 ZIP 导出包")

    download_name = safe_filename(name, max_len=120, fallback=target.name) if name else target.name
    if not download_name.lower().endswith('.zip'):
        download_name = f'{download_name}.zip'
    return FileResponse(str(target), filename=download_name, media_type="application/zip")
