# -*- coding: utf-8 -*-
"""2.1 保真校验器回归：锁定 0.1 得出的 H3 口径（结构只记 issue，内容与标记才是闸门）。"""
import json


from services import transcript_fidelity as tf
from services.ai_processor import _count_markers

RAW = """[00:00] 今天讲三个概念，先说「礼」。
[00:12] 它不是礼貎的意思，是制度。
[00:35] 第二个是「仁」，核心是爱人。
[00:51] 古方里甘草用 30g，要注意。
[01:10] 第三点，不能把它当成规范伦理。
[01:24] 最后留一句：学而时习之。"""


def report(original, corrected, **kwargs):
    return tf.check_fidelity(original, corrected, **kwargs)


class TestMarkerParity:
    def test_matches_ai_processor(self):
        assert tf.count_markers(RAW) == _count_markers(RAW) == 6

    def test_range_timestamp_counts_once(self):
        text = '[00:05 - 00:08] 你好'
        assert tf.count_markers(text) == _count_markers(text) == 1

    def test_speaker_marker(self):
        text = '[说话人1] 你好 [Speaker A] hi'
        assert tf.count_markers(text) == _count_markers(text) == 2


class TestStructuralChangesAreAdopted:
    def test_typo_only(self):
        result = report(RAW, RAW.replace('礼貎', '礼貌'))
        assert result.adoption_status == tf.ADOPTED
        assert result.issues == []

    def test_merged_lines_keep_both_markers(self):
        lines = RAW.splitlines()
        merged = '\n'.join(lines[:3] + [lines[3] + lines[4], lines[5]])
        result = report(RAW, merged)
        assert result.adoption_status == tf.ADOPTED
        assert [i.kind for i in result.issues] == ['restructure']

    def test_split_line_duplicates_timestamp(self):
        lines = RAW.splitlines()
        split = '\n'.join(lines[:3] + ['[00:51] 古方里甘草用 30g，', '[00:51] 要注意。'] + lines[4:])
        result = report(RAW, split)
        assert result.adoption_status == tf.ADOPTED
        kinds = [i.kind for i in result.issues]
        assert 'marker_duplicated' in kinds

    def test_rewrap_only(self):
        lines = RAW.splitlines()
        rewrapped = '\n'.join(lines[:1] + [lines[1] + lines[2]] + lines[3:])
        result = report(RAW, rewrapped)
        assert result.adoption_status == tf.ADOPTED
        assert result.similarity == 1.0


class TestMustRevert:
    def test_deleted_line_loses_marker(self):
        result = report(RAW, '\n'.join(RAW.splitlines()[:5]))
        assert result.adoption_status == tf.REVERTED
        lost = [i for i in result.issues if i.kind == 'marker_lost']
        assert lost and '[01:24]' in lost[0].detail

    def test_dose_change_is_high_risk(self):
        result = report(RAW, RAW.replace('30g', '30mg'))
        assert result.adoption_status == tf.REVERTED
        details = ' '.join(i.detail for i in result.high_risk)
        assert '30g' in details and '30mg' in details

    def test_negation_added(self):
        result = report(RAW, RAW.replace('核心是爱人', '核心不是爱人'))
        assert result.adoption_status == tf.REVERTED
        assert any('否定词' in i.detail for i in result.high_risk)

    def test_fabricated_quote(self):
        result = report(RAW, RAW + '\n[01:30] 他说「学而不思则罔」。')
        assert result.adoption_status == tf.REVERTED

    def test_added_quotes_around_existing_text_is_ok(self):
        corrected = RAW.replace('最后留一句：', '最后留一句「学而时习之」：').replace('学而时习之。', '')
        result = report(RAW, corrected)
        assert not any('引文' in i.detail for i in result.issues)

    def test_completely_different_text(self):
        result = report(RAW, '[00:00] 完全无关的一段内容。')
        assert result.adoption_status == tf.REVERTED
        assert any(i.kind == 'too_many_edits' for i in result.issues)


class TestFailClosed:
    def test_empty_output(self):
        result = report(RAW, '   ')
        assert result.adoption_status == tf.REVERTED
        assert result.issues[0].kind == 'empty_output'

    def test_empty_both_sides(self):
        result = report('', '')
        assert result.adoption_status == tf.REVERTED

    def test_parse_exception_is_reverted(self, monkeypatch):
        def boom(_text):
            raise ValueError('解析炸了')
        monkeypatch.setattr(tf, 'parse_transcript', boom)
        result = report(RAW, RAW)
        assert result.adoption_status == tf.REVERTED
        assert result.issues[0].kind == 'parse_error'


class TestEditBudget:
    def test_short_line_one_edit_is_adopted(self):
        """0.1 踩过的坑：17 字改 1 字相似度只有 0.94，不能按相似度卡。"""
        original = '[00:00] 它不是礼貎的意思。'
        corrected = '[00:00] 它不是礼貌的意思。'
        assert tf.similarity(original, corrected) < 0.95
        assert report(original, corrected).adoption_status == tf.ADOPTED

    def test_heavy_rewrite_is_reverted(self):
        corrected = (RAW
                     .replace('今天讲三个概念，先说「礼」。', '本讲围绕礼这一核心展开。')
                     .replace('第二个是「仁」，核心是爱人。', '再说仁，其要旨是关爱他人。'))
        result = report(RAW, corrected)
        assert result.adoption_status == tf.REVERTED
        assert result.edits > result.edit_budget

    def test_budget_can_be_relaxed(self):
        corrected = (RAW
                     .replace('今天讲三个概念，先说「礼」。', '本讲围绕礼这一核心展开。')
                     .replace('第二个是「仁」，核心是爱人。', '再说仁，其要旨是关爱他人。'))
        result = report(RAW, corrected, min_edits=999)
        assert result.adoption_status == tf.ADOPTED

    def test_edit_budget_floor(self):
        assert tf.edit_budget(10) == tf.MIN_EDIT_BUDGET
        assert tf.edit_budget(1000) == 20

    def test_threshold_source_documented(self):
        assert 'probe-0.1' in tf.threshold_source()


class TestSummaryShape:
    def test_summary_is_json_serializable_and_has_no_body(self):
        result = report(RAW, RAW.replace('30g', '30mg'))
        payload = result.summary()
        text = json.dumps(payload, ensure_ascii=False)
        assert payload['adoption_status'] == tf.REVERTED
        assert '今天讲三个概念' not in text      # 不把转录正文塞进 quality_detail
        assert payload['issues']
