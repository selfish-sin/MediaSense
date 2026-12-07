"""
YouTube Tool V2 - Whisper 转录服务
使用 faster-whisper（CTranslate2加速），本地模型优先，自动降级
"""
import asyncio
import json
import logging
import os
import re
import time
import shutil
import subprocess
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Optional, Tuple

from config import LOCAL_MODEL_DIRS, DEFAULT_WHISPER_MODEL

logger = logging.getLogger(__name__)


class TranscriptionCancelledError(Exception):
    """转录进行中检测到用户取消（由调用方注入的 cancel_check 触发）。

    转录在 worker 线程里跑，主流程的 check_cancelled 只能在阶段边界生效；
    不传入循环内部的话，取消后仍要白烧几分钟 GPU/CPU 直到当前音频跑完。
    """


# ============ Whisper 模型进程级缓存 ============
# 模型加载耗时数秒到数十秒且占用大块内存/显存；任务并发上限 2、
# B站字幕抽查也会单独转写，每次重新 WhisperModel(...) 会造成重复加载
# 与内存抖动。同一 (model_path, device, compute_type) 只实例化一次。
# LRU 上限 2：用户可切换 tiny/base/small/medium 四档，GPU→CPU 降级路径
# 还会各留一份，无淘汰会常驻多个大模型（medium GPU 版约 3GB 显存）。
_model_cache: "OrderedDict[tuple, object]" = OrderedDict()
_model_cache_lock = threading.Lock()
_MODEL_CACHE_MAX = 2


def _get_whisper_model(model_path: str, device: str, compute_type: str,
                       local_only: bool, cpu_threads: int, num_workers: int):
    """按 (model_path, device, compute_type) 缓存 WhisperModel（线程安全，LRU 淘汰）。

    淘汰只从缓存移除引用；正在转录的任务仍持有实例引用，用完自然释放。
    """
    key = (model_path, device, compute_type)
    with _model_cache_lock:
        model = _model_cache.get(key)
        if model is not None:
            _model_cache.move_to_end(key)  # LRU touch
            return model
        from faster_whisper import WhisperModel
        model = WhisperModel(
            model_path, device=device, compute_type=compute_type,
            local_files_only=local_only, cpu_threads=cpu_threads, num_workers=num_workers,
        )
        _model_cache[key] = model
        while len(_model_cache) > _MODEL_CACHE_MAX:
            _model_cache.popitem(last=False)  # 淘汰最久未用
    return model

# 本地 ffmpeg/ffprobe 路径（项目自带，无需系统 PATH）
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_FFMPEG_BIN = str(_PROJECT_ROOT / "bin" / "ffmpeg.exe")
_FFPROBE_BIN = str(_PROJECT_ROOT / "bin" / "ffprobe.exe")


def _model_complete(model_dir: Path) -> bool:
    """检查模型是否完整（model.bin存在且>10MB，且词表 tokenizer.json 存在）

    历史坑：只查 model.bin 会导致「仅下载了 model.bin、漏了 tokenizer.json」的
    残缺模型被误判为可用，加载时才报
    'Cannot load the vocabulary from the model directory'。
    这里把词表也纳入检查，残缺模型会正确降级而非静默选坏。
    """
    mb = model_dir / 'model.bin'
    tok = model_dir / 'tokenizer.json'
    return (
        model_dir.exists()
        and mb.exists() and mb.stat().st_size > 10_000_000
        and tok.exists()
    )


def _select_model(model_size: str, platform: str = '') -> Tuple[str, str, bool]:
    """
    选择可用的Whisper模型，自动降级
    返回：(model_path, actual_model_size, is_local_only)
    """
    local_dir = LOCAL_MODEL_DIRS.get(model_size)
    if local_dir and _model_complete(local_dir):
        return str(local_dir), model_size, True

    # 本地没有 → 自动降级
    if model_size == 'small':
        fallback_order = ['base', 'tiny']
    else:
        fallback_order = ['base', 'tiny', 'medium']

    for fb in fallback_order:
        if fb != model_size and _model_complete(LOCAL_MODEL_DIRS.get(fb, Path('.'))):
            logger.warning(f'模型 {model_size} 未就绪，自动降级为 {fb}')
            return str(LOCAL_MODEL_DIRS[fb]), fb, True

    available = [k for k, v in LOCAL_MODEL_DIRS.items() if _model_complete(v)]
    raise Exception(
        f'模型 {model_size} 尚未下载到本地，且无可用降级模型。'
        f'本地可用模型: {", ".join(available) if available else "无"}'
    )


# ============ 本地 Whisper 模型清单与删除（模型管理页「本地 ASR」） ============

def _dir_size(path: Path) -> int:
    """目录递归字节数（不存在/无权限的项按 0 计，不让状态接口整体失败）"""
    if not path.exists():
        return 0
    total = 0
    for p in path.rglob('*'):
        try:
            if p.is_file():
                total += p.stat().st_size
        except OSError:
            continue
    return total


def list_local_models() -> list:
    """本地 Whisper 各档就绪状态与磁盘占用（模型管理页用；含"残缺模型"提示）"""
    models = []
    for size, path in LOCAL_MODEL_DIRS.items():
        models.append({
            'size': size,
            'path': str(path),
            'ready': _model_complete(path),
            # 目录存在但未通过完整性校验 = 残缺（缺 tokenizer.json / model.bin 过小），UI 需能区分
            'partial': path.exists() and not _model_complete(path),
            'bytes': _dir_size(path),
        })
    return models


def any_whisper_ready() -> bool:
    """本地是否有任意一档 Whisper 模型就绪（工作台引擎下拉用，不遍历目录大小）"""
    return any(_model_complete(p) for p in LOCAL_MODEL_DIRS.values())


def remove_local_model(size: str) -> dict:
    """删除本地 Whisper 指定档位模型目录，返回释放字节数（档位非法抛 ValueError）。"""
    path = LOCAL_MODEL_DIRS.get(size)
    if path is None:
        raise ValueError(f'未知的 Whisper 档位: {size}')
    freed = _dir_size(path)
    if path.exists():
        shutil.rmtree(path, ignore_errors=True)
    # 进程级模型缓存按 model_path 键控：删完必须清缓存，否则下一次转录仍用内存里的旧实例，
    # 「删了还在跑」会被误判成删除无效（缓存实例只影响本进程，重启自然消失）
    with _model_cache_lock:
        stale = [k for k in _model_cache if k[0] == str(path)]
        for k in stale:
            _model_cache.pop(k, None)
    logger.info(f'已删除本地 Whisper 档位 {size}（释放 {freed} 字节，清理 {len(stale)} 个缓存实例）')
    return {'size': size, 'freed_bytes': freed, 'ready': _model_complete(path)}


def _format_srt_time(seconds: float) -> str:
    """格式化SRT时间戳"""
    if seconds is None:
        return "00:00:00,000"
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    ms = int((seconds % 1) * 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _format_mmss(seconds: float) -> str:
    """格式化 MM:SS"""
    if seconds is None:
        return "00:00"
    total_s = int(seconds + 0.5)
    return f"{total_s // 60:02d}:{total_s % 60:02d}"


def _format_duration(seconds: float) -> str:
    """格式化时长为人性化字符串"""
    if seconds is None:
        return ""
    s = max(0, int(seconds + 0.5))
    if s < 60:
        return f"{s}秒"
    elif s < 3600:
        return f"{s//60}分{s%60}秒"
    else:
        h = s // 3600
        m = (s % 3600) // 60
        sec = s % 60
        return f"{h}小时{m}分{sec}秒"


def _is_cuda_runtime_missing(e: Exception) -> bool:
    """判断是否为 CUDA 运行时 DLL 缺失类错误。

    这类错误在模型「加载」阶段不暴露（CT2 初始化能通过），
    直到真正做矩阵运算（model.encode）调用 cublas/cudart 时才崩。
    典型表现：'Library cublas64_12.dll is not found or cannot be loaded'。
    捕获后自动降级 CPU 重跑，避免整任务失败。
    """
    s = str(e).lower()
    return ('cublas' in s or 'cudart' in s or 'cuda' in s) and (
        'not found' in s or 'cannot be loaded' in s or '.dll' in s
    )


def _cuda_runtime_usable() -> bool:
    """Windows 下探测 CUDA 运行时 DLL 是否真的能加载。

    ctranslate2.get_cuda_device_count() 在有 GPU 但缺 cublas/cudnn 时
    仍会报告可用，直到矩阵运算才崩（本机实测 cublas64_12.dll 缺失）。
    提前探测可以直接一开始就走 CPU，避免先白跑一段推理再降级。
    非 Windows 交给 ctranslate2 自身探测。
    """
    if os.name != 'nt':
        return True
    import ctypes

    def _find(prefixes):
        for p in prefixes:
            try:
                ctypes.WinDLL(p)
                return True
            except OSError:
                continue
        return False

    cublas = _find(('cublas64_12.dll', 'cublas64_11.dll'))
    cudnn = _find(('cudnn64_8.dll', 'cudnn64_9.dll', 'cudnn64_7.dll'))
    return bool(cublas and cudnn)


def _resolve_device(requested: str = 'auto', progress_callback=None) -> Tuple[str, str, Optional[str]]:
    """按用户选择解析 Whisper 运行设备（单点决策，单段/分片共用）。

    返回 (device, compute_type, fallback_reason)
    requested: 'auto' | 'cuda' | 'cpu'（前端「转录设备」选项，非法值按 auto）
    - 'cpu'：跳过 CUDA 探测直接 CPU（打包 CPU-only 版本时无探测开销）
    - 'cuda'：探测 CUDA 可用性；不可用则回退 CPU 并给可见原因，流程不中断
    - 'auto'：原自动探测行为（有 GPU 且运行时 DLL 齐全才用 GPU）
    WHISPER_FORCE_CPU 环境变量仍是最高优先级（历史逃生门）。
    """
    if os.environ.get('WHISPER_FORCE_CPU', '').lower() in ('1', 'true', 'yes'):
        return 'cpu', 'int8', '环境变量 WHISPER_FORCE_CPU 强制 CPU'

    requested = requested or 'auto'
    if requested not in ('auto', 'cuda', 'cpu'):
        logger.warning(f'未知转录设备选择 {requested!r}，按自动处理')
        requested = 'auto'

    if requested == 'cpu':
        return 'cpu', 'int8', None

    try:
        import ctranslate2
        cuda_usable = ctranslate2.get_cuda_device_count() > 0 and _cuda_runtime_usable()
    except Exception:
        cuda_usable = False

    if requested == 'cuda':
        if cuda_usable:
            return 'cuda', 'int8_float16', None
        reason = 'CUDA 不可用（无 GPU 或缺 cublas/cudnn 运行时 DLL），已自动回退 CPU'
        logger.warning(reason)
        if progress_callback:
            progress_callback(5, f'⚠ {reason}')
        return 'cpu', 'int8', reason

    # auto：与原自动探测行为一致
    return ('cuda', 'int8_float16', None) if cuda_usable else ('cpu', 'int8', None)


def _transcribe_with_model(model, audio_path, language, progress_callback, speaker_diarization,
                           cancel_check=None):
    """用已加载的模型完成转录并写入 SRT/TXT，返回 (srt_path, txt_path, seg_count)。

    从 _transcribe_sync 抽出，便于 GPU→CPU 降级时整段重跑。
    cancel_check: 可选可调用对象，返回 True 即抛 TranscriptionCancelledError 中止。
    """
    # ★ 阶段3：开始转录
    if progress_callback:
        progress_callback(8, f'模型已加载，开始转录（语言: {language or "自动检测"}）')
    logger.info(f'开始转录: {Path(audio_path).name}, 语言: {language or "自动检测"}')
    segments_gen, info = model.transcribe(
        audio_path,
        language=language,
        beam_size=5,
        vad_filter=True,
    )

    total_duration = info.duration
    detected_lang = info.language
    lang_prob = info.language_probability
    logger.info(f'检测语言: {detected_lang} (置信度: {lang_prob:.2f})')
    logger.info(f'总时长: {_format_duration(total_duration)}')

    if progress_callback:
        progress_callback(10, f'开始转录... 语言: {detected_lang} 时长: {_format_duration(total_duration)}')

    # 写入SRT和TXT
    srt_path = str(Path(audio_path).with_suffix('.srt'))
    txt_path = str(Path(audio_path).with_suffix('.txt'))

    segments = []
    transcribe_start = time.time()
    last_emit_pct = 0
    last_emit_time = 0
    current_speaker = 0
    last_seg_end = 0

    with open(srt_path, 'w', encoding='utf-8') as f_srt, \
         open(txt_path, 'w', encoding='utf-8') as f_txt:

        for i, seg in enumerate(segments_gen):
            if cancel_check and cancel_check():
                raise TranscriptionCancelledError('用户取消，转录中止')
            segments.append(seg)

            # 说话人分离
            speaker_label = ""
            if speaker_diarization:
                gap = seg.start - last_seg_end if last_seg_end > 0 else 0
                if gap > 1.5 and i > 0:
                    current_speaker = (current_speaker % 2) + 1
                if current_speaker == 0:
                    current_speaker = 1
                speaker_label = f" [说话人{current_speaker}]"
                last_seg_end = seg.end

            # 写入文件
            start_str = _format_srt_time(seg.start)
            end_str = _format_srt_time(seg.end)
            f_srt.write(f"{i+1}\n{start_str} --> {end_str}\n{seg.text}\n\n")
            f_txt.write(f"[{_format_mmss(seg.start)} - {_format_mmss(seg.end)}] {seg.text}{speaker_label}\n")

            # 计算进度
            if total_duration > 0:
                time_pct = min(seg.end / total_duration * 100, 99)
                progress_pct = int(10 + time_pct * 0.88)
            else:
                progress_pct = 0

            # 控制发送频率
            now = time.time()
            should_emit = (
                (i + 1) % 5 == 0
                or abs(progress_pct - last_emit_pct) >= 2
                or (now - last_emit_time) > 1.5
            )

            if should_emit or i == 0:
                elapsed = time.time() - transcribe_start
                # 实时倍率：已处理音频秒数 / 墙钟秒数（>1 表示快于实时）
                speed_x = (seg.end / elapsed) if elapsed > 0.5 and seg.end > 0 else 0.0
                eta = None
                if time_pct > 0.5 and elapsed > 2:
                    eta = _format_duration(elapsed / time_pct * (100 - time_pct))

                msg = (
                    f'转录中 {progress_pct}% | '
                    f'{_format_mmss(seg.end)} / {_format_mmss(total_duration)} | '
                    f'第 {i+1} 段 | '
                    f'已用 {_format_duration(elapsed)}'
                )
                if speed_x > 0:
                    msg += f' | 速度 {speed_x:.1f}x'
                if eta:
                    msg += f' | 预计剩余 {eta}'
                if progress_callback:
                    progress_callback(progress_pct, msg)

                last_emit_time = now
                last_emit_pct = progress_pct

    total = len(segments)
    elapsed = time.time() - transcribe_start
    speed_x = (total_duration / elapsed) if elapsed > 0 and total_duration > 0 else 0.0
    logger.info(f'转录完成: {total} 段, 耗时 {_format_duration(elapsed)}')
    logger.info(f'SRT: {Path(srt_path).name}')
    logger.info(f'TXT: {Path(txt_path).name}')

    if progress_callback:
        done_msg = f'转录完成，共 {total} 段 | 音频 {_format_duration(total_duration)} | 耗时 {_format_duration(elapsed)}'
        if speed_x > 0:
            done_msg += f' | 均速 {speed_x:.1f}x'
        progress_callback(99, done_msg + '，正在保存文件...')
        progress_callback(100, '转录完成！')

    return srt_path, txt_path, total


# ============ 长音频分片支持 ============

def _get_audio_duration_seconds(audio_path: str) -> Optional[float]:
    """用 ffprobe 获取音频时长（秒），失败返回 None"""
    ffprobe = shutil.which('ffprobe') or _FFPROBE_BIN
    try:
        result = subprocess.run(
            [ffprobe, '-v', 'quiet', '-show_entries', 'format=duration',
             '-of', 'csv=p=0', audio_path],
            # 防御性显式编码（2026-10-21）：-v quiet 成功时 stderr 为空，实测不触发；
            # 一旦换成带日志的 verbosity 或 ffprobe 报错信息含中文路径，GBK 解码会在
            # reader 线程崩掉、stdout 拿不全 → 返回 None → 静默跳过 Whisper 自动分片
            capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=15,
        )
        return float(result.stdout.strip())
    except Exception:
        logger.warning('ffprobe 获取音频时长失败，跳过自动分片')
        return None


def media_duration_seconds(path) -> Optional[float]:
    """媒体文件是否可解码 + 时长（秒）。**None = 取不到**（ffprobe 缺失/文件截断/无音轨）。

    断点续传场景的通用有效性闸门（2026-10-13）：只看「后缀在白名单 + size > 1000」
    会把下载中断留下的半截文件当完整素材复用——抖音直链下载曾直接往最终 `.mp4`
    写（现已改为 `.part` + 原子改名），升级前遗留的坏文件仍会被捡起，
    最终产出静默截断的转录并标记 completed。mp4 的 moov 默认在文件尾，
    截断后 ffprobe 取不到时长，正好被这里拦住。

    可用性前提：`ffprobe` 可解析时长才返回数值；环境里没有 ffprobe 时返回 None，
    调用方需自行决定「跳过校验」而不是「判定文件损坏」——
    见 main.py `_acquire_audio` 里的 ffprobe 可用性前置判断。
    """
    return _get_audio_duration_seconds(str(path))


def _split_audio_chunks(audio_path: str, chunk_seconds: int = 300) -> list:
    """将音频切分为等长 WAV 片段

    返回 [(chunk_path, offset_seconds), ...]。
    如果时长 <= chunk_seconds 或 ffmpeg 不可用，返回 [(audio_path, 0.0)]。
    """
    ffmpeg = shutil.which('ffmpeg') or _FFMPEG_BIN
    duration = _get_audio_duration_seconds(audio_path)
    if not duration or duration <= chunk_seconds:
        return [(audio_path, 0.0)]

    base_dir = Path(audio_path).parent
    stem = Path(audio_path).stem
    chunks = []
    chunk_left = float(duration)
    for i, start_sec in enumerate(range(0, int(duration), chunk_seconds)):
        actual_t = min(chunk_seconds, chunk_left)
        chunk_left -= actual_t
        chunk_path = base_dir / f"{stem}_chunk{i:03d}.wav"
        # ★ 断点续传：上次运行遗留的有效分片直接复用，省一次 ffmpeg 重切
        # （同一音频文件重试时切分结果确定不变；失败恢复场景常见）。
        #   有效性按 ffprobe 时长校验——崩溃时写一半的截断 WAV 同样 size>0，
        #   直接复用会让该片推理必炸（旧代码每次 ffmpeg -y 重切，天然自愈）。
        reuse = False
        if chunk_path.exists() and chunk_path.stat().st_size > 0:
            leftover = _get_audio_duration_seconds(str(chunk_path))
            reuse = leftover is not None and abs(leftover - actual_t) <= 2.0
            if not reuse:
                logger.warning(f'遗留分片 {chunk_path.name} 时长异常（{leftover}s ≠ 预期 {actual_t:.0f}s），重切')
        if not reuse:
            cmd = [
                ffmpeg, '-y', '-v', 'quiet',
                '-i', audio_path,
                '-ss', str(start_sec), '-t', str(actual_t),
                '-acodec', 'pcm_s16le',
                str(chunk_path),
            ]
            subprocess.run(cmd, capture_output=True, check=False, timeout=120)
        if chunk_path.exists() and chunk_path.stat().st_size > 0:
            chunks.append((str(chunk_path), float(start_sec)))
            logger.info(f'音频分片 [{i}] 偏移 {start_sec:.0f}s → {chunk_path.name} ({chunk_path.stat().st_size} bytes)')
    if not chunks:
        logger.warning('音频分片全部失败，回退单次转录')
        return [(audio_path, 0.0)]
    return chunks


# ============ 分片检查点（长音频断点恢复，2026-10-07） ============
#
# 每片转录完成立即落盘 {stem}_chunkNNN.transcript.json（offset + segments），
# 中途失败/取消后重试时逐片复用，只重跑缺失片。全部完成后随合并结果一起清理。
# 检查点不是 ASR v2 缓存：它属于崩溃恢复，键绑定切片 offset 而非模型身份——
# 但 bypass_cache=true 时同样不读（用户要全新识别，不能把旧结果混进来）。

def _chunk_checkpoint_path(chunk_path: str) -> Path:
    return Path(str(chunk_path) + '.transcript.json')


def _store_chunk_checkpoint(chunk_path: str, offset: float, segments: list) -> None:
    """把已完成分片的识别结果写入检查点（失败只告警，不影响转录主流程）。"""
    payload = {
        'version': 1,
        'audio': Path(chunk_path).name,
        'offset': offset,
        'segments': segments,
    }
    try:
        _chunk_checkpoint_path(chunk_path).write_text(
            json.dumps(payload, ensure_ascii=False), encoding='utf-8')
    except Exception as e:
        logger.warning(f'分片检查点写入失败（不影响转录）: {chunk_path} - {e}')


def _load_chunk_checkpoint(chunk_path: str, offset: float) -> Optional[list]:
    """读取有效检查点；offset 不一致或内容残缺按未命中处理（防错位复用）。"""
    cp = _chunk_checkpoint_path(chunk_path)
    if not cp.exists():
        return None
    try:
        payload = json.loads(cp.read_text(encoding='utf-8'))
        segments = payload.get('segments')
        if not isinstance(segments, list):
            return None
        if abs(float(payload.get('offset', -1.0)) - float(offset)) > 0.5:
            logger.warning(f'分片检查点 offset 不匹配，忽略: {cp.name}')
            return None
        for seg in segments:
            if not isinstance(seg, dict) or 'start' not in seg or 'end' not in seg or 'text' not in seg:
                return None
        return segments
    except Exception as e:
        logger.warning(f'分片检查点读取失败，忽略: {cp.name} - {e}')
        return None


def _cleanup_chunk_checkpoints(audio_path: str) -> None:
    """合并结果写盘后清理同目录下全部相关检查点（音频可能被重命名过，按前缀匹配）。

    按文件名过滤而非 glob 模式：标题做 stem 时可能含 [ ] 等字符，
    进 glob 会被当字符类解析导致失配（检查点泄漏）。
    """
    stem = Path(audio_path).stem
    try:
        for cp in Path(audio_path).parent.iterdir():
            if not cp.name.startswith(f'{stem}_chunk') or not cp.name.endswith('.transcript.json'):
                continue
            try:
                cp.unlink()
            except OSError:
                pass
    except OSError:
        pass


def _transcribe_chunked(
    audio_path: str,
    model_size: str,
    platform: str,
    speaker_diarization: bool,
    language: Optional[str],
    progress_callback,
    cancel_check=None,
    device: str = 'auto',
    bypass_cache: bool = False,
) -> Tuple[str, str, int]:
    """长音频分片转录：切分 → 逐段转录（模型只加载一次）→ 时间戳合并

    每片完成后写入检查点（`_store_chunk_checkpoint`）：失败/取消后重试只重跑
    缺失片；bypass_cache=true 时不读检查点（全新识别语义优先）但照常写。
    返回：(srt_path, txt_path, total_segments)
    """
    CHUNK_SECONDS = 300  # 每段 5 分钟
    chunks = _split_audio_chunks(audio_path, CHUNK_SECONDS)
    total_chunks = len(chunks)
    if total_chunks <= 1:
        # 切分失败或音频本身 ≤5 分钟 → 走正常单次流程
        return _transcribe_sync_single(
            audio_path, model_size, platform, speaker_diarization, language, progress_callback,
            cancel_check=cancel_check, device=device,
        )

    logger.info(f'长音频分片转录启动: {total_chunks} 段, 音频: {Path(audio_path).name}')

    # ── 模型选择（一次） ──
    model_path, actual_size, local_only = _select_model(model_size, platform)
    if actual_size == 'tiny' and '哔哩' in platform:
        base_dir = LOCAL_MODEL_DIRS.get('base')
        if base_dir and _model_complete(base_dir):
            model_path = str(base_dir)
            actual_size = 'base'
            local_only = True

    # ── 模型加载（一次） ──
    resolved_device, compute_type, _fallback_reason = _resolve_device(device, progress_callback)
    use_cuda = (resolved_device == 'cuda')

    device = 'cuda' if use_cuda else 'cpu'
    compute_type = 'int8_float16' if use_cuda else 'int8'
    if progress_callback:
        progress_callback(
            5,
            f'加载模型 {actual_size} | 设备: {device} | 计算: {compute_type} | '
            f'请等待（大模型首次加载可能数十秒）...'
        )
    try:
        model = _get_whisper_model(
            model_path, device, compute_type,
            local_only=local_only, cpu_threads=4 if not use_cuda else 1, num_workers=1,
        )
    except ImportError:
        raise Exception('faster-whisper 未安装')
    except Exception as e:
        if use_cuda:
            logger.warning(f'GPU 加载失败 ({e})，降级到 CPU')
            device = 'cpu'
            compute_type = 'int8'
            model = _get_whisper_model(
                model_path, device, compute_type,
                local_only=local_only, cpu_threads=4, num_workers=1,
            )
        else:
            raise Exception(f'模型加载失败: {e}')

    # ── 逐段转录 ──
    all_srt_entries = []
    all_txt_lines = []
    segment_idx = 0
    transcribe_start = time.time()

    # 估算总音频时长（末片偏移 + 片长），用于整体进度与 ETA
    last_offset = chunks[-1][1] if chunks else 0.0
    estimated_total = last_offset + CHUNK_SECONDS
    try:
        probed = _get_audio_duration_seconds(audio_path)
        if probed and probed > 0:
            estimated_total = probed
    except Exception:
        pass

    for ci, (chunk_path, offset) in enumerate(chunks):
        if cancel_check and cancel_check():
            raise TranscriptionCancelledError('用户取消，转录中止')
        chunk_base_pct = int(10 + ci / total_chunks * 85)

        # ── 分片检查点：已完成的片直接复用（崩溃/失败恢复的核心） ──
        cached_segments = None if bypass_cache else _load_chunk_checkpoint(chunk_path, offset)
        if cached_segments is not None:
            chunk_segments = cached_segments
            if progress_callback:
                progress_callback(
                    chunk_base_pct,
                    f'♻ 复用已完成分片 {ci+1}/{total_chunks}（断点恢复），跳过识别'
                )
            logger.info(f'分片 [{ci+1}/{total_chunks}] 命中检查点，复用 {len(chunk_segments)} 段')
        else:
            if progress_callback:
                elapsed0 = time.time() - transcribe_start
                progress_callback(
                    chunk_base_pct,
                    f'分片转录 {ci+1}/{total_chunks} | 偏移 {_format_mmss(offset)} | '
                    f'设备 {device} | 已用 {_format_duration(elapsed0)} | 开始本片...'
                )
            logger.info(f'转录分段 [{ci+1}/{total_chunks}] 偏移 {offset:.0f}s')

            try:
                segs, info = model.transcribe(chunk_path, language=language, beam_size=5, vad_filter=True)
                # ★ 物化生成器：faster-whisper 是惰性编码，CUDA 运行时缺失类错误
                # （如 cublas64_12.dll 找不到）在迭代时才抛出；必须把迭代收进 try
                # 才能触发 GPU→CPU 降级，否则分片任务会整段失败。
                raw_segments = list(segs)
            except RuntimeError as e:
                if use_cuda and _is_cuda_runtime_missing(e):
                    logger.warning('GPU 推理失败，降级 CPU')
                    device = 'cpu'
                    compute_type = 'int8'
                    model = _get_whisper_model(
                        model_path, device, compute_type,
                        local_only=local_only, cpu_threads=4, num_workers=1,
                    )
                    segs, info = model.transcribe(chunk_path, language=language, beam_size=5, vad_filter=True)
                    raw_segments = list(segs)
                else:
                    raise

            # 统一为纯 dict（检查点可序列化；复用路径与实时路径同一消费形态）
            chunk_segments = [
                {'start': seg.start, 'end': seg.end, 'text': seg.text}
                for seg in raw_segments
            ]
            _store_chunk_checkpoint(chunk_path, offset, chunk_segments)

        current_speaker = 0
        last_seg_end = 0
        last_emit_time = 0.0
        for seg in chunk_segments:
            if cancel_check and cancel_check():
                raise TranscriptionCancelledError('用户取消，转录中止')
            seg_start = seg['start'] + offset
            seg_end_val = seg['end'] + offset
            text = seg['text']
            segment_idx += 1

            speaker_label = ""
            if speaker_diarization:
                gap = seg_start - last_seg_end if last_seg_end > 0 else 0
                if gap > 1.5 and segment_idx > 1:
                    current_speaker = (current_speaker % 2) + 1
                if current_speaker == 0:
                    current_speaker = 1
                speaker_label = f" [说话人{current_speaker}]"
                last_seg_end = seg_end_val

            all_srt_entries.append(
                f"{segment_idx}\n{_format_srt_time(seg_start)} --> {_format_srt_time(seg_end_val)}\n{text}\n"
            )
            all_txt_lines.append(
                f"[{_format_mmss(seg_start)} - {_format_mmss(seg_end_val)}] {text}{speaker_label}\n"
            )

            # 片内实时进度（足量信息：进度/位置/速度/ETA）
            now = time.time()
            if segment_idx == 1 or (now - last_emit_time) >= 1.2 or segment_idx % 8 == 0:
                elapsed = now - transcribe_start
                if estimated_total > 0:
                    time_pct = min(seg_end_val / estimated_total * 100, 99)
                    progress_pct = int(10 + time_pct * 0.88)
                else:
                    time_pct = 0
                    progress_pct = chunk_base_pct
                speed_x = (seg_end_val / elapsed) if elapsed > 0.5 and seg_end_val > 0 else 0.0
                eta = None
                if time_pct > 0.5 and elapsed > 2:
                    eta = _format_duration(elapsed / time_pct * (100 - time_pct))
                msg = (
                    f'分片转录 {ci+1}/{total_chunks} | {progress_pct}% | '
                    f'{_format_mmss(seg_end_val)} / {_format_mmss(estimated_total)} | '
                    f'第 {segment_idx} 段 | 已用 {_format_duration(elapsed)}'
                )
                if speed_x > 0:
                    msg += f' | 速度 {speed_x:.1f}x'
                if eta:
                    msg += f' | 预计剩余 {eta}'
                if progress_callback:
                    progress_callback(progress_pct, msg)
                last_emit_time = now

        # 清理临时 chunk 文件
        if chunk_path != audio_path:
            try:
                Path(chunk_path).unlink(missing_ok=True)
            except Exception:
                pass

    # ── 写入合并结果 ──
    srt_path = str(Path(audio_path).with_suffix('.srt'))
    txt_path = str(Path(audio_path).with_suffix('.txt'))
    with open(srt_path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(all_srt_entries))
    with open(txt_path, 'w', encoding='utf-8') as f:
        f.writelines(all_txt_lines)
    # 合并结果落盘即终态，检查点使命完成（复用完整转录文件的断点续传接手）
    _cleanup_chunk_checkpoints(audio_path)

    total = segment_idx
    elapsed = time.time() - transcribe_start
    speed_x = (estimated_total / elapsed) if elapsed > 0 and estimated_total > 0 else 0.0
    logger.info(f'分片转录完成: {total} 段, {total_chunks} 段音频, 耗时 {_format_duration(elapsed)}')
    if progress_callback:
        done_msg = f'转录完成，共 {total} 段 | 耗时 {_format_duration(elapsed)}'
        if speed_x > 0:
            done_msg += f' | 均速 {speed_x:.1f}x'
        progress_callback(99, done_msg)
        progress_callback(100, '转录完成！')
    return srt_path, txt_path, total


# 纯净文本行清洗：剥掉行首 [MM:SS - MM:SS] 前缀与行内 [说话人X] 标签
_CLEAN_TS_RE = re.compile(r'^\s*\[\d{1,2}:\d{2}(?::\d{2})?\s*(?:-\s*\d{1,2}:\d{2}(?::\d{2})?)?\]\s*')
_CLEAN_SPEAKER_RE = re.compile(r'\s*\[(?:说话人|Speaker| speaker)\s*\w+\]', re.IGNORECASE)


def write_clean_text(txt_path: str) -> Optional[str]:
    """从转录 txt 生成纯净阅读版（无时间戳/说话人标记），返回 clean 文件路径。

    行格式约定见本模块写盘处：`[MM:SS - MM:SS] 文本[说话人X]`。空行丢弃、行序保留；
    校对开启时应在校正写回后调用，使纯净版反映最终文本。读不到或无有效内容返回 None。
    """
    src = Path(txt_path)
    if not src.exists():
        return None
    out_lines = []
    for line in src.read_text(encoding='utf-8').splitlines():
        t = _CLEAN_TS_RE.sub('', line)
        t = _CLEAN_SPEAKER_RE.sub('', t).strip()
        if t:
            out_lines.append(t)
    if not out_lines:
        return None
    clean_path = src.with_suffix('.clean.txt')
    clean_path.write_text('\n'.join(out_lines) + '\n', encoding='utf-8')
    return str(clean_path)


# 引擎回退链（路由递归的静态视图）：用户选的引擎失败后按序降级，链尾 Whisper 兜底。
# - 'local'（Whisper）语义不变：历史 job options 已存 'local'
# - 'cloud'=MiMo（付费主力），'cloud_free'=XingChen Ultra（免费档，简单视频）
# - cloud（付费）失败先落 cloud_free（免费）：云端之间互为梯队且成本只降不升；
#   反向不成立——用户选免费档失败绝不转付费引擎
# - 本地 ONNX 引擎（firered / firered_ctc）只在**模型就绪**时参与兜底
#   （下载只发生在用户显式选择该引擎的首次使用，绝不作为兜底的隐性副作用）
# - 本地大模型**不进云端降级路径**：云端失败不擅自切到本地模型
_LOCAL_ONNX_ENGINES = ('firered', 'firered_ctc')

_FALLBACK_CHAINS = {
    'cloud': ('cloud', 'cloud_free', 'firered', 'local'),
    'cloud_free': ('cloud_free', 'firered', 'local'),
    'firered': ('firered', 'local'),
    'firered_ctc': ('firered_ctc', 'local'),
    'local': ('local',),
}

_ENGINE_LABELS = {
    'cloud': '云端 MiMo',
    'cloud_free': '云端 XingChen（免费）',
    'firered': '本地 FireRedASR',
    'firered_ctc': '本地 FireRedASR（快速）',
    'local': '本地 Whisper',
}


def engine_label(engine: str) -> str:
    """引擎显示名（唯一事实源；未知值按 cloud）。日志/UI 一律经此取标签，勿再复制映射。"""
    return _ENGINE_LABELS.get(engine, _ENGINE_LABELS['cloud'])


# 引擎值白名单（提交入口校验用）：单点，勿在 main.py 等处再抄一份字面量
ENGINE_VALUES: Tuple[str, ...] = tuple(_ENGINE_LABELS)


def _fallback_chain(engine: str) -> Tuple[str, ...]:
    """用户选择的引擎 → 实际回退链。

    本地 ONNX 引擎模型未就绪时从**兜底**链路中剔除；用户自己选的那一档永远保留
    （显式选择才允许触发按需下载）。

    ★ 未知引擎回落 `cloud_free` 链（**永不回付费**）：付费档只能由用户显式选择触发，
    缺省/非法值不得隐式落到它（历史泄漏：漏传 engine → 默认 cloud=MiMo 付费）。
    """
    chain = _FALLBACK_CHAINS.get(engine, _FALLBACK_CHAINS['cloud_free'])
    if engine in _LOCAL_ONNX_ENGINES:
        return chain
    from services import local_asr
    return tuple(e for e in chain
                 if e not in _LOCAL_ONNX_ENGINES or local_asr.engine_ready(e))


def _transcribe_by_engine(
    engine: str,
    audio_path: str,
    model_size: str,
    platform: str,
    speaker_diarization: bool,
    language: Optional[str],
    progress_callback,
    cancel_check,
    device: str,
    bypass_cache: bool = False,
    asr_provider: str = '',
) -> Tuple[str, str, int]:
    """单引擎尝试（不处理回退）。未知引擎一律按 cloud。

    asr_provider：工作台直选的具体 provider（来自 `engine::provider` 复合值）。
    只在它属于当前槽位时生效；回退到别的槽位时会被 provider_for_engine 忽略。
    """
    if engine in _LOCAL_ONNX_ENGINES:
        # 惰性导入避免循环依赖（local_asr → cloud_asr → 本模块）。
        # 模型缺失时按需下载——只有用户显式选择该引擎才会走到这里
        from services import local_asr
        return local_asr.transcribe_audio_local(
            engine,
            audio_path,
            progress_callback=progress_callback,
            cancel_check=cancel_check,
            language=language,
            speaker_diarization=speaker_diarization,
        )
    if engine == 'local':
        duration = _get_audio_duration_seconds(audio_path)
        if duration and duration > 1200:
            logger.info(f'检测到长音频 {_format_duration(duration)}，启用分片转录')
            if progress_callback:
                progress_callback(1, f'检测到长音频（{_format_duration(duration)}），启用分片转录（每段5分钟）...')
            return _transcribe_chunked(
                audio_path, model_size, platform, speaker_diarization, language, progress_callback,
                cancel_check=cancel_check, device=device, bypass_cache=bypass_cache,
            )
        return _transcribe_sync_single(
            audio_path, model_size, platform, speaker_diarization, language, progress_callback,
            cancel_check=cancel_check, device=device,
        )
    # cloud / cloud_free：槽位 → 运行时首选 provider（模型管理页可增删/启停）；
    # 无可用 provider 或未配置密钥即视为该引擎失败，交给回退链（勿硬编码 provider 名）
    from services import cloud_asr
    provider = cloud_asr.provider_for_engine(engine, language=language, override=asr_provider)
    if not provider or not cloud_asr.cloud_asr_configured(provider):
        raise Exception(
            f'{engine_label(engine)} 无可用 provider（未配置或已停用）——'
            f'可在「模型管理 → ASR 模型 → 云端 ASR」中补全端点与密钥'
        )
    return cloud_asr.transcribe_audio_cloud(
        audio_path,
        progress_callback=progress_callback,
        cancel_check=cancel_check,
        language=language,
        speaker_diarization=speaker_diarization,
        provider=provider,
    )


def _transcribe_sync(
    audio_path: str,
    model_size: str = DEFAULT_WHISPER_MODEL,
    platform: str = '',
    speaker_diarization: bool = False,
    language: Optional[str] = None,
    progress_callback=None,
    cancel_check=None,
    device: str = 'auto',
    engine: str = 'cloud_free',
    execution_state: Optional[dict] = None,
    bypass_cache: bool = False,
    asr_provider: str = '',
) -> Tuple[str, str, int]:
    """同步转录入口（引擎路由递归回退 + Whisper 长音频分片）

    engine: 'cloud' | 'cloud_free' | 'firered' | 'local'（缺省/非法值按 cloud_free）
    asr_provider: 工作台直选的具体 provider（`engine::provider` 复合值已由调用方拆出）；
    仅作用于它所属槽位，回退到其他槽位时自动忽略。
    ★ 缺省与非法值都落**免费档**链：付费档（cloud）只能由用户显式选择触发，
    缺省值绝不隐式付费（历史泄漏：漏传 engine → 默认 cloud=MiMo 付费）。
    回退链：cloud → cloud_free → firered(模型就绪时) → local；cloud_free → firered → local；
    firered → local；local 无回退。
    每次回退原因经 progress_callback 可见；用户取消在任何一环都直接上抛不回退。
    """
    chain = _fallback_chain(engine)
    for i, eng in enumerate(chain):
        try:
            result = _transcribe_by_engine(
                eng, audio_path,
                model_size=model_size, platform=platform,
                speaker_diarization=speaker_diarization, language=language,
                progress_callback=progress_callback, cancel_check=cancel_check,
                device=device, bypass_cache=bypass_cache,
                asr_provider=asr_provider,
            )
            if execution_state is not None:
                execution_state['engine'] = eng
            return result
        except TranscriptionCancelledError:
            raise  # 用户主动取消不是故障，不回退
        except Exception as e:
            label = _ENGINE_LABELS.get(eng, eng)
            remaining = chain[i + 1:]
            if not remaining:
                raise  # 链尾（Whisper）失败：无路可退，上抛给调用方
            reason = f'{label} 转录失败（{type(e).__name__}: {e}），自动回退 {_ENGINE_LABELS[remaining[0]]}'
            logger.warning(reason)
            if progress_callback:
                progress_callback(2, f'⚠ {reason}')


def _transcribe_sync_single(
    audio_path: str,
    model_size: str = DEFAULT_WHISPER_MODEL,
    platform: str = '',
    speaker_diarization: bool = False,
    language: Optional[str] = None,
    progress_callback=None,
    cancel_check=None,
    device: str = 'auto',
) -> Tuple[str, str, int]:
    """单段音频转录（原有逻辑，供分片流程复用）
    返回：(srt_path, txt_path, segment_count)
    """
    # ★ 阶段1：选择模型
    if progress_callback:
        progress_callback(2, f'选择 Whisper 模型（请求: {model_size}，平台: {platform or "通用"}）...')
    # 选择模型
    model_path, actual_size, local_only = _select_model(model_size, platform)
    logger.info(f'使用模型: {actual_size} (路径: {model_path})')

    # B站中文平台: tiny自动升级到base
    if actual_size == 'tiny' and '哔哩' in platform:
        base_dir = LOCAL_MODEL_DIRS.get('base')
        if base_dir and _model_complete(base_dir):
            logger.info('tiny模型中文转录质量差，自动切换为base')
            model_path = str(base_dir)
            actual_size = 'base'
            local_only = True

    # ★ 阶段2：加载模型（按用户选择解析设备，默认自动探测 CUDA）
    # 自动检测 CUDA，有GPU就用GPU（快3-5倍），没有就CPU；
    # 用户显式选 CPU 时跳过探测，选 CUDA 不可用则回退 CPU（见 _resolve_device）
    resolved_device, compute_type, _fallback_reason = _resolve_device(device, progress_callback)
    use_cuda = (resolved_device == 'cuda')

    device = 'cuda' if use_cuda else 'cpu'
    compute_type = 'int8_float16' if use_cuda else 'int8'
    device_label = f'GPU (CUDA, {compute_type})' if use_cuda else f'CPU ({compute_type})'

    if progress_callback:
        progress_callback(
            5,
            f'加载 Whisper 模型: {actual_size} | 设备: {device_label} | '
            f'计算: {compute_type} | 路径: {Path(model_path).name} | 请等待（大模型首次加载可能数十秒）...'
        )

    logger.info(f'加载模型: {actual_size} | device={device}, compute_type={compute_type}')
    try:
        model = _get_whisper_model(
            model_path, device, compute_type,
            local_only=local_only, cpu_threads=4 if not use_cuda else 1, num_workers=1,
        )
    except ImportError:
        raise Exception('faster-whisper未安装，请运行: pip install faster-whisper')
    except Exception as e:
        # CUDA 加载失败时自动降级到 CPU
        if use_cuda:
            logger.warning(f'GPU加载失败 ({e})，降级到CPU')
            if progress_callback:
                progress_callback(5, f'GPU加载失败，降级到CPU: {actual_size}（稍候...）')
            device = 'cpu'
            compute_type = 'int8'
            model = _get_whisper_model(
                model_path, device, compute_type,
                local_only=local_only, cpu_threads=4, num_workers=1,
            )
        else:
            raise Exception(f'模型加载失败: {e}')

    # ★ 阶段3：开始转录（GPU推理若缺CUDA运行时DLL，自动降级CPU重跑）
    try:
        srt_path, txt_path, total = _transcribe_with_model(
            model, audio_path, language, progress_callback, speaker_diarization,
            cancel_check=cancel_check,
        )
    except RuntimeError as e:
        # 加载期不暴露、推理期才崩的 CUDA 运行时缺失（如 cublas64_12.dll 找不到）
        if use_cuda and _is_cuda_runtime_missing(e):
            logger.warning(f'GPU推理失败 ({e})，降级到CPU重跑')
            if progress_callback:
                progress_callback(8, '⚠ GPU推理失败（缺CUDA运行时），降级到CPU重跑...')
            device = 'cpu'
            compute_type = 'int8'
            model = _get_whisper_model(
                model_path, device, compute_type,
                local_only=local_only, cpu_threads=4, num_workers=1,
            )
            srt_path, txt_path, total = _transcribe_with_model(
                model, audio_path, language, progress_callback, speaker_diarization,
                cancel_check=cancel_check,
            )
        else:
            raise
    return srt_path, txt_path, total


def transcribe_audio_sample(audio_path: str, max_seconds: float = 90.0, language: Optional[str] = None,
                            initial_prompt: Optional[str] = None) -> str:
    """转写音频开头片段（用于字幕内容抽查校验），返回拼接后的纯文本。

    固定走 CPU int8 + 最轻的可用模型：抽查只关心“开头说了什么”，
    不依赖本机 CUDA 环境（避免 cublas 缺失把校验本身搞挂）。
    language 必须与字幕语言一致（中文必须传 'zh'）：base 模型语言自动检测
    会把清晰中文幻觉成英文（“什么是经方”→"What is the old?"），
    导致相似度恒≈0 误杀所有中文字幕（见 2026-09-08 复盘）。
    失败抛异常，由调用方决定是否保留原字幕。

    ★ B7 修复（2026-10-13）：`subprocess.run(..., timeout=120)` 原先在 try 之外，
    ffmpeg 超时/异常时还没进负责 `sample_wav.unlink()` 的 finally → 补录路径对**每个**
    失败分片都调本函数，一次云端抖动可能留下 N 个 `*_cloud_NNN_sample.wav`。
    现在 ffmpeg 也在清理范围内。
    """
    src = Path(audio_path)
    sample_wav = src.with_name(f'{src.stem}_sample.wav')
    ffmpeg = shutil.which('ffmpeg') or _FFMPEG_BIN
    cmd = [
        ffmpeg, '-y', '-v', 'quiet',
        '-i', str(src),
        '-t', str(max_seconds),
        '-acodec', 'pcm_s16le',
        str(sample_wav),
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, check=False, timeout=120)
        if not sample_wav.exists() or sample_wav.stat().st_size <= 0:
            raise Exception(f'ffmpeg 截取音频开头失败（returncode={result.returncode}）')
        model_path, _actual_size, local_only = _select_model('base')
        model = _get_whisper_model(
            model_path, 'cpu', 'int8',
            local_only=local_only, cpu_threads=4, num_workers=1,
        )
        kwargs = {}
        if initial_prompt:
            # 弹简体中文输出：Whisper 中文默认出繁体，与B站简体字幕比对时
            # 会多损失一段相似度；给一句简中提示词同时锁定语言与字形
            kwargs['initial_prompt'] = initial_prompt
        segs, _info = model.transcribe(
            str(sample_wav), language=language, beam_size=1, vad_filter=False, **kwargs
        )
        parts = [seg.text.strip() for seg in segs]
        return ' '.join(p for p in parts if p)
    finally:
        try:
            sample_wav.unlink(missing_ok=True)
        except OSError as e:
            logger.warning(f'清理抽查音频片段失败（{sample_wav.name}: {e}），请手动删除')


def _transcription_cache_key(audio_path, engine, language, speaker_diarization,
                             model_size, platform, device, asr_provider=''):
    """只记录影响识别结果的上下文，配置白名单不包含密钥。在线程内计算。

    asr_provider 必须参与身份：指定 Groq 与指定 XingChen 的识别结果可能不同，
    不区分会拿 A 的缓存冒充 B 的结果（且用户以为换了引擎却没生效）。
    """
    from services import ai_cache, cloud_asr, local_asr

    chain = _FALLBACK_CHAINS.get(engine, _FALLBACK_CHAINS['cloud_free'])
    providers = []
    models = []

    def stamp(path):
        path = Path(path)
        try:
            stat = path.stat()
            return [str(path), stat.st_size, stat.st_mtime_ns]
        except FileNotFoundError:
            return [str(path), None, None]

    for candidate in chain:
        if candidate in ('cloud', 'cloud_free'):
            provider = cloud_asr.provider_for_engine(candidate, override=asr_provider)
            cfg = cloud_asr._provider_cfg(provider) if provider else {}
            providers.append({
                'engine': candidate, 'key': provider,
                **{field: cfg.get(field) for field in ('enabled', 'endpoint', 'model', 'api')},
            })
        elif candidate == 'local':
            for size, path in sorted(LOCAL_MODEL_DIRS.items()):
                models.append([size, [stamp(path / name) for name in
                                     ('model.bin', 'tokenizer.json', 'config.json')]])
        elif candidate in local_asr.LOCAL_ENGINES:
            models.append([candidate, [stamp(part.resolver.resolve() or part.resolver.primary())
                                      for part in local_asr.LOCAL_ENGINES[candidate].parts]])
    return ai_cache.transcription_key(audio_path, engine, language, speaker_diarization, {
        'model_size': model_size, 'platform': platform, 'device': device,
        'providers': providers, 'models': models,
    })


async def transcribe_audio(
    audio_path: str,
    model_size: str = DEFAULT_WHISPER_MODEL,
    platform: str = '',
    speaker_diarization: bool = False,
    language: Optional[str] = None,
    sio=None,
    job_id: str = '',
    cancel_check=None,
    device: str = 'auto',
    engine: str = 'cloud_free',
    bypass_cache: bool = False,
    asr_provider: str = '',
    info: Optional[dict] = None,
) -> Tuple[str, str, int]:
    """
    异步转录音频（在线程池中运行同步引擎，云端/本地由 engine 路由）
    使用 asyncio.Queue 跨线程桥接进度回调
    engine 缺省/非法值落免费档链（付费档只能显式选择；见 `_transcribe_sync`）
    返回：(srt_path, txt_path, segment_count)

    bypass_cache（2026-10-06）：True 跳过 ASR 缓存**读取**（用户勾了"忽略缓存"，
    缓存不全/有害时强制重新识别）；重新生成的结果仍回写缓存池修复旧条目。

    asr_provider（2026-11-17）：工作台直选的具体云端 provider（调用方已从
    `engine::provider` 复合值拆出并校验）；空串 = 用槽位首选。参与缓存身份，
    换 provider 不会命中上一个 provider 的结果。

    info（2026-10-07 结果可解释性）：可选出参 dict，成功路径回填本次识别的来源信息——
    engine（实际整体引擎）/ engine_label / requested_engine / cache（hit|miss|bypassed）/
    degraded（实际引擎≠请求引擎）。失败路径不写入，调用方以空 dict 兜底。
    """
    engine = engine if engine in ENGINE_VALUES else 'cloud_free'
    if cancel_check and cancel_check():
        raise TranscriptionCancelledError('用户取消，转录中止')
    if sio:
        from socket_handlers import emit_progress, emit_log
        # 引擎标签单一事实源：engine_label() → _ENGINE_LABELS（cloud/cloud_free/firered/firered_ctc/local）
        label = engine_label(engine)
        if asr_provider:
            # 指定了具体 provider 时把名字也打进日志，避免"选了 Groq 却看不出跑的是谁"
            from services.cloud_asr import provider_label
            label = f'{label} / {provider_label(asr_provider)}'
        await emit_progress(sio, job_id, 'transcribe', 0, f'正在初始化转录（引擎: {label}, 模型: {model_size}, 语言: {language or "自动检测"}）...')
        await emit_log(sio, job_id, f'🎬 开始转录 | 音频: {Path(audio_path).name} | 引擎: {label} | 模型: {model_size} | 语言: {language or "自动检测"}')

    # ASR v2 身份包含请求档位、设备/平台、provider 配置与本地模型文件签名。
    #   同一视频反复提交/失败重试时直接复用上次识别结果，不重跑分片调用或本地推理
    #   （实测同一 B 站视频一天内被重复提交 3 次，每次都白跑 72 片 XingChen）。
    # 旧键不读；一次调用共用同一键，不让读取和写入各算一套身份。
    from services import ai_cache as _ai_cache
    cache_key = None
    if _ai_cache.config.AI_CACHE_ENABLED:
        try:
            cache_key = await asyncio.to_thread(
                _transcription_cache_key, audio_path, engine, language, bool(speaker_diarization),
                model_size, platform, device, asr_provider,
            )
        except Exception as e:
            logger.warning(f'转录缓存身份生成失败（本次跳过缓存）: {e}')
    if cancel_check and cancel_check():
        raise TranscriptionCancelledError('用户取消，转录中止')
    if not bypass_cache and cache_key:
        _cached = await asyncio.to_thread(
            _ai_cache.lookup_transcription, audio_path, engine, language, bool(speaker_diarization),
            cache_key=cache_key,
        )
        if _cached:
            if info is not None:
                info.update({
                    'engine': _cached['engine'],
                    'engine_label': engine_label(_cached['engine']),
                    'requested_engine': engine,
                    'requested_engine_label': engine_label(engine),
                    'cache': 'hit',
                    'degraded': False,
                    'model_size': model_size if _cached['engine'] == 'local' else None,
                })
            if sio:
                from socket_handlers import emit_progress, emit_log
                await emit_log(sio, job_id,
                               f"⚡ 命中转录缓存（引擎 {_cached['engine']}，{_cached['created_at']} 识别）"
                               f"——相同音频直接复用上次结果，共 {_cached['seg_count']} 段，不重新识别")
                await emit_progress(sio, job_id, 'transcribe', 100, '转录完成（缓存命中）！')
            return _cached['srt_path'], _cached['txt_path'], _cached['seg_count']
    elif bypass_cache and sio:
        from socket_handlers import emit_log
        await emit_log(sio, job_id, '⏭ 已忽略转录缓存（用户勾选），将全新识别')

    # 跨线程进度桥接：线程 → Queue → async emit
    # 队列容量放大，避免密集进度回调丢消息
    progress_queue: asyncio.Queue = asyncio.Queue(maxsize=256)

    def progress_callback(pct, msg):
        """同步回调 → 将进度推入asyncio.Queue（满时丢弃最旧再写）"""
        try:
            progress_queue.put_nowait((pct, msg))
        except asyncio.QueueFull:
            try:
                progress_queue.get_nowait()
            except Exception:
                pass
            try:
                progress_queue.put_nowait((pct, msg))
            except Exception:
                pass
        except Exception:
            pass

    # 启动异步进度读取器：Timeout 只 continue，绝不能退出（模型加载常 >0.5s）
    # 工作台日志即进度条：足量推送进度到 emit_log（节流防刷屏，但不抽稀到失真）
    async def _progress_reader():
        last_log_msg = ''
        last_log_time = 0.0
        last_log_pct = -1
        try:
            while True:
                try:
                    item = await asyncio.wait_for(progress_queue.get(), timeout=1.0)
                except asyncio.TimeoutError:
                    # 模型加载/静默阶段：保持等待，不退出
                    continue
                if item is None:
                    break  # 哨兵：转录线程结束
                pct, msg = item
                if not (sio and job_id):
                    continue
                from socket_handlers import emit_progress, emit_log
                await emit_progress(sio, job_id, 'transcribe', pct, msg)

                now = time.monotonic()
                # 日志策略（日志=进度条）：
                # - 加载/完成阶段：每条都记
                # - 进行中：消息变化 且 (间隔≥1s 或 进度前进≥2%) 就记，保证速度/ETA 实时可见
                msg_changed = msg != last_log_msg
                pct_jump = abs(pct - last_log_pct) >= 2
                time_ok = (now - last_log_time) >= 1.0
                force = pct <= 10 or pct >= 99 or pct == 0
                if msg_changed and (force or time_ok or pct_jump):
                    await emit_log(sio, job_id, f'📊 {msg}')
                    last_log_msg = msg
                    last_log_time = now
                    last_log_pct = pct
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception('转录进度读取器异常')

    reader_task = asyncio.create_task(_progress_reader())

    execution_state = {}
    try:
        # 在线程池中运行同步转录
        result = await asyncio.to_thread(
            _transcribe_sync,
            audio_path=audio_path,
            model_size=model_size,
            platform=platform,
            speaker_diarization=speaker_diarization,
            language=language,
            progress_callback=progress_callback,
            cancel_check=cancel_check,
            device=device,
            engine=engine,
            execution_state=execution_state,
            bypass_cache=bypass_cache,
            asr_provider=asr_provider,
        )
    finally:
        # 通知 reader 排空后退出；超时则 cancel 兜底
        try:
            progress_queue.put_nowait(None)
        except Exception:
            pass
        try:
            await asyncio.wait_for(reader_task, timeout=5.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            reader_task.cancel()
            try:
                await reader_task
            except asyncio.CancelledError:
                pass

    if sio:
        from socket_handlers import emit_progress, emit_log
        await emit_progress(sio, job_id, 'transcribe', 100, '转录完成！')
        await emit_log(sio, job_id, f'✅ 转录完成: 共 {result[2]} 段')
        await emit_log(sio, job_id, f'📄 SRT: {Path(result[0]).name}')
        await emit_log(sio, job_id, f'📄 TXT: {Path(result[1]).name}')

    # 结果可解释性（2026-10-07）：实际引擎来自 execution_state（回退链落点），
    # 与请求引擎不同即发生了降级；缓存读取被 bypass 时标记 bypassed 而非 miss
    if info is not None:
        _actual = execution_state.get('engine', engine)
        info.update({
            'engine': _actual,
            'engine_label': engine_label(_actual),
            'requested_engine': engine,
            'requested_engine_label': engine_label(engine),
            'cache': 'bypassed' if bypass_cache else 'miss',
            'degraded': _actual != engine,
            'model_size': model_size if _actual == 'local' else None,
        })

    # ★ 转录成功结果入缓存池（2026-10-06）：键按音频内容哈希，下次同音频同引擎直接复用
    try:
        from services import ai_cache as _ai_cache
        actual_engine = execution_state.get('engine', engine)
        if cache_key and actual_engine == engine:
            # 配置可在模型管理页即时修改，模型也可能在首次推理时下载。
            # 完成时身份有变化就不写旧键，避免把新模型结果冒充旧配置缓存。
            current_key = await asyncio.to_thread(
                _transcription_cache_key, audio_path, engine, language, bool(speaker_diarization),
                model_size, platform, device,
            )
            if current_key == cache_key:
                await asyncio.to_thread(
                    _ai_cache.store_transcription,
                    audio_path, engine, language, bool(speaker_diarization),
                    result[0], result[1], result[2], cache_key=cache_key, actual_engine=actual_engine,
                )
            else:
                logger.warning('转录期间音频/模型配置发生变化，本次不写入旧身份缓存')
        elif actual_engine != engine:
            logger.info(f'转录使用降级引擎 {actual_engine}，不缓存为 {engine}，下次重试首选引擎')
    except Exception as e:  # 缓存是加速项，绝不影响转录结果
        logger.warning(f'转录结果入缓存失败（不影响主流程）: {e}')

    return result
