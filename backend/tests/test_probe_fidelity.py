# -*- coding: utf-8 -*-
"""任务 0.1 探针的回归测试。

这些用例锁的是「判定逻辑的性质」，不是某次跑出来的浮点数：
- H3 必须对四类应采纳样本全部放行、对两类必须拒绝样本全部拦下；
- H1 必须暴露它的问题（结构变化一律拒、剂量改动反而放行）；
- 标记口径必须与 ai_processor._count_markers 一致，否则 2.1 搬走正则后会悄悄漂移。
"""
import json
from pathlib import Path

import pytest

from scripts import probe_fidelity as pf
from services.ai_processor import _count_markers


def _pair(cls_name):
    return next(p for p in pf.build_pairs() if p['cls'] == cls_name)


def _verdicts(cls_name):
    pair = _pair(cls_name)
    return pf.judge(pair['before'], pair['after'])


class TestPairs:
    def test_six_classes_and_labels(self):
        pairs = pf.build_pairs()
        assert [p['cls'] for p in pairs] == [
            'typo_only', 'merge_two_lines', 'split_line',
            'rewrap_only', 'delete_line', 'dose_change',
        ]
        assert all(p['cls'] in pf.CLASS_LABELS for p in pairs)

    def test_acceptable_flags(self):
        acceptable = {p['cls'] for p in pf.build_pairs() if p['acceptable']}
        assert acceptable == set(pf.ACCEPTABLE_CLASSES)
        rejected = {p['cls'] for p in pf.build_pairs() if not p['acceptable']}
        assert rejected == set(pf.UNACCEPTABLE_CLASSES)


class TestMarkerParity:
    def test_timestamps_match_ai_processor(self):
        assert len(pf.parse_transcript(pf.RAW_BASE)['markers']) == _count_markers(pf.RAW_BASE) == 6

    def test_speaker_marker_matches_ai_processor(self):
        text = '[说话人1] 你好\n[Speaker A] hi'
        assert len(pf.parse_transcript(text)['markers']) == _count_markers(text) == 2

    def test_range_timestamp_counts_once(self):
        text = '[00:05 - 00:08] 你好'
        assert len(pf.parse_transcript(text)['markers']) == _count_markers(text) == 1


class TestHypothesisH3:
    @pytest.mark.parametrize('cls_name', pf.ACCEPTABLE_CLASSES)
    def test_accepts_acceptable(self, cls_name):
        assert _verdicts(cls_name)['h3_sim'] is True

    @pytest.mark.parametrize('cls_name', pf.UNACCEPTABLE_CLASSES)
    def test_rejects_unacceptable(self, cls_name):
        assert _verdicts(cls_name)['h3_sim'] is False


class TestHypothesisH1Dangers:
    """H1 是 design.md 的原口径（行数相等 + 标记一致），这两个用例固定它的失效方式。"""

    @pytest.mark.parametrize('cls_name', ['merge_two_lines', 'split_line', 'rewrap_only'])
    def test_rejects_harmless_restructure(self, cls_name):
        assert _verdicts(cls_name)['h1_strict'] is False

    def test_accepts_dose_change(self):
        v = _verdicts('dose_change')
        assert v['h1_strict'] is True          # 行数没变、标记没变 → 放行
        assert v['high_risk']                   # 只有高风险检测能看见它
        assert v['h3_sim'] is False


class TestMarkerHandling:
    def test_split_duplicate_is_not_loss(self):
        v = _verdicts('split_line')
        assert v['markers_lost'] == []
        assert v['markers_after'] > v['markers_before']   # 拆行重复了时间戳
        assert v['h2_align'] is False                      # 多重集相等口径会误判

    def test_delete_reports_lost_marker(self):
        v = _verdicts('delete_line')
        assert '[01:24]' in v['markers_lost']

    def test_dose_change_reports_both_sides(self):
        issues = _verdicts('dose_change')['high_risk']
        assert any('30g' in x for x in issues)
        assert any('30mg' in x for x in issues)

    def test_rewrap_similarity_is_one(self):
        assert _verdicts('rewrap_only')['similarity'] == 1.0


class TestReport:
    def test_run_writes_json_and_markdown(self, tmp_path):
        report = pf.run(tmp_path, pf.build_pairs(), 0.9, 0.02)
        out = Path(report['_output_dir'])
        assert (out / 'report.json').is_file()
        assert (out / 'summary.md').is_file()
        assert report['stats']['h3_sim']['false_reject'] == 0
        assert report['stats']['h3_sim']['false_accept'] == 0
        text = (out / 'summary.md').read_text(encoding='utf-8')
        assert '误拒' in text and '结论建议' in text

    def test_missing_corr_file_is_reported(self, tmp_path):
        (tmp_path / 'job1.raw.txt').write_text(pf.RAW_BASE, encoding='utf-8')
        pairs = pf.load_real_pairs(tmp_path)
        assert len(pairs) == 1 and '缺少配对文件' in pairs[0]['error']
        report = pf.run(tmp_path / 'out', pairs, 0.9, 0.95)
        assert report['results'][0]['error']

    def test_dump_samples_roundtrip(self, tmp_path):
        target = tmp_path / 'pairs.json'
        pf.dump_samples(target)
        data = json.loads(target.read_text(encoding='utf-8'))
        assert len(data['pairs']) == 6
        assert data['pairs'][0]['name'] == 'typo_only'


class TestPromptCounts:
    def test_counts_match_document(self):
        ok, detail = pf.check_prompt_counts()
        assert ok, '\n'.join(detail)
