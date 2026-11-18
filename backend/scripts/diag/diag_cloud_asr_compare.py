"""云端 ASR provider 横评：同一段音频上**逐个直调**（绕过回退链，避免降级污染对比）。

为什么要绕回退链：`transcriber.transcribe_audio` 失败会依次降级到下一个档位，
横评时无法判断文本到底出自哪个 provider。这里直接调 `cloud_asr.transcribe_audio_cloud`。

用法（在 backend 目录）：
  venv\\Scripts\\python.exe scripts\\diag\\diag_cloud_asr_compare.py ^
      <音频> [provider1,provider2,...] [lang]

  provider 取值 = asr_providers 的 key：mimo（付费 ¥0.5/小时）/ xingchen（免费）/
  groq / gitee / cloudflare（免费档，需先在管理页填 Key）。
  默认 xingchen,mimo —— **付费档只在明确要横评时才传**。
  输出：../eval/reports/cloud-compare-<ts>/<provider>.txt（纯文本，去掉时间码）
"""
from __future__ import annotations

import re
import sys
import time
from pathlib import Path

# Windows 控制台默认 GBK，provider 名称里的 ¥ / 中文会直接抛 UnicodeEncodeError 中断横评
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')

BACKEND_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BACKEND_DIR))

from services import cloud_asr  # noqa: E402

REPO = BACKEND_DIR.parent
_TS = re.compile(r'^\s*\[\d{1,2}:\d{2}(?::\d{2})?\s*-\s*\d{1,2}:\d{2}(?::\d{2})?\]\s*')


def strip_ts(text: str) -> str:
    return '\n'.join(
        ln.strip() for ln in (_TS.sub('', line) for line in text.splitlines()) if ln.strip())


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    audio = Path(sys.argv[1])
    providers = (sys.argv[2] if len(sys.argv) > 2 else 'xingchen,mimo').split(',')
    language = sys.argv[3] if len(sys.argv) > 3 else 'zh'
    if not audio.exists():
        raise SystemExit(f'音频不存在: {audio}')

    out_dir = REPO / 'eval' / 'reports' / f'cloud-compare-{time.strftime("%Y%m%d-%H%M%S")}'
    out_dir.mkdir(parents=True, exist_ok=True)

    rows = []
    for provider in providers:
        provider = provider.strip()
        if not provider:
            continue
        cfg = cloud_asr._provider_cfg(provider)
        print(f"\n=== {provider} / {cfg.get('name')} / model={cfg.get('model')} "
              f"api={cfg.get('api')} 已配置={cloud_asr.cloud_asr_configured(provider)} ===")
        t0 = time.time()
        try:
            _srt, txt_path, seg = cloud_asr.transcribe_audio_cloud(
                str(audio), language=language, provider=provider)
        except Exception as e:                                    # noqa: BLE001
            print(f'  失败: {type(e).__name__}: {e}')
            rows.append((provider, None, f'{type(e).__name__}: {e}', 0, 0))
            continue
        elapsed = time.time() - t0
        body = strip_ts(Path(txt_path).read_text(encoding='utf-8', errors='replace'))
        (out_dir / f'{provider}.txt').write_text(body, encoding='utf-8')
        rows.append((provider, round(elapsed, 1), body, seg, len(body)))
        print(f'  {elapsed:.1f}s | {seg} 段 | {len(body)} 字')

    print('\n=== 汇总 ===')
    for provider, elapsed, body, seg, chars in rows:
        if isinstance(body, str) and elapsed:
            print(f'{provider:11s} {elapsed:>7.1f}s  {seg:>4} 段  {chars:>5} 字')
        else:
            print(f'{provider:11s} 失败 {body[:120]}')
    print(f'\n全文目录: {out_dir}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
