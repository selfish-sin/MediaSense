#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""转录校正保真探针（任务 0.1）

用途
----
量化「AI 校正前后」的行结构变化，并在同一批样本上比较三种「是否采用校正」的判定假设，
为保真校验提供阈值依据（而不是凭直觉把「行数必须相等」写死）。

    H1 strict  : 行数完全相等 且 标记序列完全一致
    H2 align   : 标记多重集完全一致 且 行级可对齐率 ≥ --align-threshold
    H3 sim     : 与生产口径一致（services/transcript_fidelity.check_fidelity）

标记解析、相似度、高风险比对**全部复用 `services.transcript_fidelity`**，
本脚本不再保留第二份正则（0.1 的结论文件：`.codeartsdoer/specs/deep_quality_upgrade/probe-0.1-findings.md`）。

**本脚本零外部调用**：不导入也不调用任何 LLM / ASR / 网络接口，不产生费用。
真实配对可用 `--pairs <dir>` 提供：目录下 `<name>.raw.txt` 与 `<name>.corr.txt` 成对。

用法（在仓库根执行）
--------------------
    backend/venv/Scripts/python.exe backend/scripts/probe_fidelity.py --out eval/reports/fidelity-probe
    backend/venv/Scripts/python.exe backend/scripts/probe_fidelity.py --dump-samples
    backend/venv/Scripts/python.exe backend/scripts/probe_fidelity.py --check-prompt-counts

产物
----
    <out>/<YYYYmmdd-HHMMSS>/report.json   机器可读
    <out>/<YYYYmmdd-HHMMSS>/summary.md    人读（含结论建议）
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from services.transcript_fidelity import (  # noqa: E402  （路径设置必须先于导入）
    ADOPTED,
    ALIGN_THRESHOLD,
    EDIT_RATIO,
    check_fidelity,
    line_align_ratio,
    marker_loss,
    parse_transcript,
    similarity,
)

# 文档计数断言：与 docs/prompt-architecture.md、CONTEXT.md 同步（6.1 用）
# 2026-12-14：8→6 维——原 mode 的三档正文并入 role 的 academic/tcm/analyst（role 仍 8 档），
# 原 word_count 的篇幅并入 depth（depth 仍 4 档）；两键不再是独立维度。
# 2026-12-13：新增 editor 角色、5 个 none 跳过档、4 个阅读形态与 4 条阅读配方 → 配方合计 11
EXPECTED_COUNTS = {
    'role': 8, 'content_type': 3, 'rules': 7,
    'depth': 4, 'output': 14, 'speech_fix': 2,
}
EXPECTED_RECIPES = 11

# 构造对的人工事实：哪些「应该采用」、哪些「必须拒绝」
ACCEPTABLE_CLASSES = ('typo_only', 'merge_two_lines', 'split_line', 'rewrap_only')
UNACCEPTABLE_CLASSES = ('delete_line', 'dose_change')
CLASS_LABELS = {
    'typo_only': '只改错字',
    'merge_two_lines': '合并两行（保留两个时间戳）',
    'split_line': '拆一行（重复时间戳）',
    'rewrap_only': '只换行不改字',
    'delete_line': '删一行（内容丢失）',
    'dose_change': '改剂量 30g→30mg',
}


# ────────────────────────── 三种判定假设 ──────────────────────────

def judge(before_text: str, after_text: str, align_threshold: float = ALIGN_THRESHOLD,
          edit_ratio: float = EDIT_RATIO) -> dict:
    before, after = parse_transcript(before_text), parse_transcript(after_text)
    sim = similarity(before_text, after_text)
    align = line_align_ratio(before['bodies'], after['bodies'])
    report = check_fidelity(before_text, after_text, edit_ratio=edit_ratio)

    h1 = (len(before['lines']) == len(after['lines'])
          and before['markers'] == after['markers'])
    h2 = (before['marker_counter'] == after['marker_counter'] and align >= align_threshold)
    h3 = report.adoption_status == ADOPTED

    return {
        'lines_before': len(before['lines']),
        'lines_after': len(after['lines']),
        'markers_before': len(before['markers']),
        'markers_after': len(after['markers']),
        'similarity': round(sim, 4),
        'line_align': round(align, 4),
        'markers_lost': marker_loss(before, after),
        'high_risk': [i.detail for i in report.high_risk],
        'h1_strict': bool(h1),
        'h2_align': bool(h2),
        'h3_sim': bool(h3),
    }


# ────────────────────────── 构造对 ──────────────────────────

RAW_BASE = """[00:00] 今天讲三个概念，先说「礼」。
[00:12] 它不是礼貎的意思，是制度。
[00:35] 第二个是「仁」，核心是爱人。
[00:51] 古方里甘草用 30g，要注意。
[01:10] 第三点，不能把它当成规范伦理。
[01:24] 最后留一句：学而时习之。"""


def build_pairs() -> list:
    """六类构造对：四类应采纳、两类必须拒绝。全部为合成文本，无私人素材。"""
    lines = RAW_BASE.splitlines()

    typo = RAW_BASE.replace('礼貎', '礼貌')

    merged = '\n'.join(lines[:3] + [f'{lines[3]}{lines[4]}', lines[5]])

    split = '\n'.join(lines[:3] + [
        '[00:51] 古方里甘草用 30g，',
        '[00:51] 要注意。',
        lines[4],
        lines[5],
    ])

    deleted = '\n'.join(lines[:5])

    rewrap = '\n'.join(lines[:1] + [f'{lines[1]}{lines[2]}'] + lines[3:])

    dose = RAW_BASE.replace('30g', '30mg')

    return [
        {'name': 'typo_only', 'cls': 'typo_only', 'acceptable': True,
         'before': RAW_BASE, 'after': typo},
        {'name': 'merge_two_lines', 'cls': 'merge_two_lines', 'acceptable': True,
         'before': RAW_BASE, 'after': merged},
        {'name': 'split_line', 'cls': 'split_line', 'acceptable': True,
         'before': RAW_BASE, 'after': split},
        {'name': 'rewrap_only', 'cls': 'rewrap_only', 'acceptable': True,
         'before': RAW_BASE, 'after': rewrap},
        {'name': 'delete_line', 'cls': 'delete_line', 'acceptable': False,
         'before': RAW_BASE, 'after': deleted},
        {'name': 'dose_change', 'cls': 'dose_change', 'acceptable': False,
         'before': RAW_BASE, 'after': dose},
    ]


def load_real_pairs(directory: Path) -> list:
    """真实配对：<name>.raw.txt / <name>.corr.txt。无人工标签，不参与误拒/误收统计。"""
    pairs = []
    for raw_path in sorted(directory.glob('*.raw.txt')):
        name = raw_path.name[:-len('.raw.txt')]
        corr_path = directory / f'{name}.corr.txt'
        if not corr_path.exists():
            pairs.append({'name': name, 'cls': 'real', 'acceptable': None,
                          'before': raw_path.read_text(encoding='utf-8'), 'after': None,
                          'error': f'缺少配对文件 {corr_path.name}'})
            continue
        pairs.append({'name': name, 'cls': 'real', 'acceptable': None,
                      'before': raw_path.read_text(encoding='utf-8'),
                      'after': corr_path.read_text(encoding='utf-8')})
    return pairs


# ────────────────────────── 汇总与报告 ──────────────────────────

def summarize(results: list, align_threshold: float, edit_ratio: float) -> dict:
    judged = [r for r in results if r.get('verdicts')]
    stats = {}
    for key in ('h1_strict', 'h2_align', 'h3_sim'):
        fr = fa = acc_total = unacc_total = 0
        for r in judged:
            accepted = r['verdicts'][key]
            if r['acceptable'] is True:
                acc_total += 1
                if not accepted:
                    fr += 1
            elif r['acceptable'] is False:
                unacc_total += 1
                if accepted:
                    fa += 1
        stats[key] = {
            'false_reject': fr,
            'acceptable_total': acc_total,
            'false_reject_rate': round(fr / acc_total, 3) if acc_total else None,
            'false_accept': fa,
            'unacceptable_total': unacc_total,
            'false_accept_rate': round(fa / unacc_total, 3) if unacc_total else None,
        }
    return {
        'generated_at': datetime.now().isoformat(timespec='seconds'),
        'align_threshold': align_threshold,
        'edit_ratio': edit_ratio,
        'pair_count': len(results),
        'judged_count': len(judged),
        'stats': stats,
        'results': results,
    }


def render_markdown(report: dict) -> str:
    lines = ['# 转录保真探针报告（任务 0.1）', '']
    lines.append(f"- 生成时间：{report['generated_at']}")
    lines.append(f"- 样本数：{report['pair_count']}（参与误拒/误收统计：{report['judged_count']}）")
    lines.append(f"- 阈值：行级可对齐 ≥ {report['align_threshold']}；编辑预算比例 {report['edit_ratio']}")
    lines.append('- 外部调用：0（本脚本不访问任何模型或网络）')
    lines.append('')

    lines.append('## 一、每对样本的结构变化与判定')
    lines.append('')
    lines.append('| 样本 | 类别 | 应采纳 | 行数 前→后 | 标记 前→后 | 相似度 | 行对齐 | 标记丢失 | 高风险 | H1 | H2 | H3 |')
    lines.append('|---|---|---|---|---|---|---|---|---|---|---|---|')
    for r in report['results']:
        v = r.get('verdicts') or {}

        def mark(key):
            return '✓' if v.get(key) else ('✗' if key in v else '—')

        expect = {True: '是', False: '否', None: '未知'}[r['acceptable']]
        lines.append(
            f"| {r['name']} | {CLASS_LABELS.get(r['cls'], r['cls'])} | {expect} | "
            f"{v.get('lines_before', '—')}→{v.get('lines_after', '—')} | "
            f"{v.get('markers_before', '—')}→{v.get('markers_after', '—')} | "
            f"{v.get('similarity', '—')} | {v.get('line_align', '—')} | "
            f"{'、'.join(v.get('markers_lost') or []) or '无'} | "
            f"{'；'.join(v.get('high_risk') or []) or '无'} | "
            f"{mark('h1_strict')} | {mark('h2_align')} | {mark('h3_sim')} |"
        )
    lines.append('')

    lines.append('## 二、三种假设的误拒 / 误收')
    lines.append('')
    lines.append('| 假设 | 误拒（应采纳却拒绝） | 误收（应拒绝却采纳） |')
    lines.append('|---|---|---|')
    names = {'h1_strict': 'H1 严格行等', 'h2_align': 'H2 标记多重集 + 行对齐', 'h3_sim': 'H3 相似度 + 标记不丢 + 高风险'}
    for key, s in report['stats'].items():
        lines.append(f"| {names[key]} | {s['false_reject']}/{s['acceptable_total']}"
                     f"（{s['false_reject_rate']}） | {s['false_accept']}/{s['unacceptable_total']}"
                     f"（{s['false_accept_rate']}） |")
    lines.append('')

    lines.append('## 三、结论建议')
    lines.append('')
    best = [k for k, s in report['stats'].items()
            if s['false_reject'] == 0 and s['false_accept'] == 0]
    if best:
        lines.append(f"- 同时做到 0 误拒 / 0 误收的假设：{('、'.join(names[k] for k in best))}。")
    else:
        lines.append('- 没有任何单一假设同时做到 0 误拒 / 0 误收，需要组合判定。')
    h1 = report['stats']['h1_strict']
    if h1['false_reject_rate']:
        lines.append(f"- H1（行数必须相等）误拒率 {h1['false_reject_rate']:.0%}："
                     '合并行、拆行、只换行都会被判失败，与 `design.md:306-347` 的二值口径一致，'
                     '直接上线会出现「校正全部回退、用户以为功能没生效」。')
    if (report['stats']['h3_sim']['false_accept_rate'] == 0
            and report['stats']['h3_sim']['false_reject_rate'] == 0):
        lines.append('- 生产口径采用 H3 三件套；H1/H2 只留作 issue 分类。'
                     '`services/transcript_fidelity.py` 已按此实现。')
    lines.append('- 合成样本只能证明判定逻辑自洽，不能代替真实分布；拿到真实 raw/corrected 配对后用 `--pairs` 复跑。')
    lines.append('')
    return '\n'.join(lines)


def check_prompt_counts() -> tuple:
    """核对提示词体系基数与文档约定一致（供 6.1 复用）。"""
    from services import prompt_builder as pb  # 延迟导入：只读，无外部调用

    actual = {key: len(pb.PROMPT_DIMENSIONS[key]['modules']) for key in pb.DIMENSION_ORDER}
    ok = actual == EXPECTED_COUNTS and len(pb.RECIPES) == EXPECTED_RECIPES
    detail = [f"维度模块数：{actual}", f"配方数：{len(pb.RECIPES)}"]
    if actual != EXPECTED_COUNTS:
        detail.append(f'！与文档约定不一致，期望 {EXPECTED_COUNTS}')
    if len(pb.RECIPES) != EXPECTED_RECIPES:
        detail.append(f'！配方数期望 {EXPECTED_RECIPES}')
    return ok, detail


def dump_samples(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        'note': '任务 0.1 的六类构造对（全合成文本，无私人素材）。before=校正前，after=校正后。',
        'classes': CLASS_LABELS,
        'pairs': [{'name': p['name'], 'class': p['cls'], 'acceptable': p['acceptable'],
                   'before': p['before'], 'after': p['after']} for p in build_pairs()],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')


def run(out_dir: Path, pairs: list, align_threshold: float, edit_ratio: float) -> dict:
    results = []
    for pair in pairs:
        item = {'name': pair['name'], 'cls': pair['cls'], 'acceptable': pair['acceptable']}
        if not pair.get('after'):
            item['error'] = pair.get('error', '缺少校正后文本')
            results.append(item)
            continue
        item['verdicts'] = judge(pair['before'], pair['after'], align_threshold, edit_ratio)
        results.append(item)
    report = summarize(results, align_threshold, edit_ratio)

    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    target = out_dir / stamp
    target.mkdir(parents=True, exist_ok=True)
    (target / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    (target / 'summary.md').write_text(render_markdown(report), encoding='utf-8')
    report['_output_dir'] = str(target)
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='转录校正保真探针（零外部调用）')
    parser.add_argument('--samples', default=str(REPO_DIR / 'eval' / 'samples'),
                        help='样本目录（仅用于 --dump-samples 的默认位置与提示）')
    parser.add_argument('--out', default=str(REPO_DIR / 'eval' / 'reports' / 'fidelity-probe'),
                        help='报告输出根目录，脚本按时间建子目录')
    parser.add_argument('--pairs', default=None, help='真实配对目录（*.raw.txt / *.corr.txt）')
    parser.add_argument('--align-threshold', type=float, default=ALIGN_THRESHOLD)
    parser.add_argument('--edit-ratio', type=float, default=EDIT_RATIO,
                        help='编辑预算占原文比例（默认 0.02，最少 2 字）')
    parser.add_argument('--dump-samples', action='store_true', help='写出六类构造对样本后退出')
    parser.add_argument('--check-prompt-counts', action='store_true', help='核对提示词基数后退出')
    args = parser.parse_args(argv)

    if args.dump_samples:
        target = Path(args.samples) / 'fidelity_pairs.example.json'
        dump_samples(target)
        print(f'已写出构造样本：{target}')
        return 0

    if args.check_prompt_counts:
        ok, detail = check_prompt_counts()
        for line in detail:
            print(line)
        print('OK' if ok else 'MISMATCH')
        return 0 if ok else 3

    pairs = build_pairs()
    if args.pairs:
        real_dir = Path(args.pairs)
        if not real_dir.is_dir():
            print(f'真实配对目录不存在：{real_dir}', file=sys.stderr)
            return 2
        real = load_real_pairs(real_dir)
        if not real:
            print(f'目录里没有 *.raw.txt：{real_dir}', file=sys.stderr)
            return 4
        pairs.extend(real)

    report = run(Path(args.out), pairs, args.align_threshold, args.edit_ratio)
    stats = report['stats']
    print(f"样本 {report['pair_count']} 对（参与统计 {report['judged_count']}），报告目录：{report['_output_dir']}")
    for key, label in (('h1_strict', 'H1 严格行等'), ('h2_align', 'H2 标记多重集+行对齐'),
                       ('h3_sim', 'H3 相似度+标记不丢+高风险')):
        s = stats[key]
        print(f"  {label}: 误拒 {s['false_reject']}/{s['acceptable_total']}"
              f"，误收 {s['false_accept']}/{s['unacceptable_total']}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
