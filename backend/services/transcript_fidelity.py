"""转录校正保真校验（2026-11-18 深度质量升级 2.1）。

口径来自任务 0.1 的实测结论（`.codeartsdoer/specs/deep_quality_upgrade/probe-0.1-findings.md`）：

- **采用闸门** = 归一化改动量 ≤ 编辑预算、原标记一个都不丢、高风险改动为 0；
- 行数相等 / 标记多重集相等 / 行级可对齐率 **只作 issue 分类**，不参与采用判定：
  实测严格行等误拒 75%（合并行、拆行、只换行全被拒），且会放行 `30g→30mg`（误收 50%）；
- 无法比较（解析异常、空输出）一律按失败处理（fail-closed），不得当成「零改动」。

与 design.md 的偏差：`design.md:306-347` 要求「输入行数 == 输出行数」才算通过，
本模块按 0.1 的实测改为「结构变化只记 issue，内容与标记才是闸门」，理由见上面的报告。
"""
import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Dict, List, Optional

# ── 阈值（改动前先看 probe-0.1-findings.md：都是初始值，真实分布出来前不算已验证）──
# 为什么不用「相似度 ≥0.95」：17 个字的行改一个错字，相似度只有 0.94，会把正常校正整块拒掉
# （实测踩中）。改成「编辑预算 = max(2, 去标点原文 2%)」：短句有兜底，长文按比例放宽。
# 补标点不算改动（PUNCT_RE），否则一次「补全标点」就能把整块判成重写。
EDIT_RATIO = 0.02
MIN_EDIT_BUDGET = 2
# 极短块（<50 个有效字符）不做编辑量闸门：样本太小，比例没有统计意义
MIN_GATED_LENGTH = 50
ALIGN_THRESHOLD = 0.9

# 标记口径：与 ai_processor._count_markers 保持一致（tests/test_transcript_fidelity.py 有 parity 断言）
TS_RE = re.compile(r'\[\d{1,2}:\d{2}(?::\d{2})?\s*(?:-\s*\d{1,2}:\d{2}(?::\d{2})?)?\]')
SPEAKER_RE = re.compile(r'\[(?:说话人|Speaker)\s*\w+\]', re.IGNORECASE)

# 高风险：数字/剂量、否定词、引文内容
NUMBER_RE = re.compile(r'\d+(?:\.\d+)?\s*(?:mg|kg|ml|毫克|毫升|克|升|%|倍|g|L)?')
# 只收「无歧义」的否定短语：单字 未/无/非 会把「未来/非常/非…」全算成否定，误报率太高
NEGATION_WORDS = ('不能', '不要', '不是', '不该', '不会', '没有', '并非', '无法', '无须', '未必')
QUOTE_RE = re.compile(r'「([^」]+)」|“([^”]+)”|『([^』]+)』')

ADOPTED = 'adopted'
REVERTED = 'reverted'
# partial 由管线在「多块部分回退」时聚合产生，单个单元只有 adopted/reverted
PARTIAL = 'partial'


@dataclass
class FidelityIssue:
    kind: str
    detail: str
    marker: str = ''
    before: str = ''
    after: str = ''

    def to_dict(self) -> Dict[str, str]:
        data = {'kind': self.kind, 'detail': self.detail}
        for key in ('marker', 'before', 'after'):
            value = getattr(self, key)
            if value:
                data[key] = value
        return data


@dataclass
class FidelityReport:
    adoption_status: str
    similarity: float = 1.0
    edits: int = 0
    edit_budget: int = 0
    lines_before: int = 0
    lines_after: int = 0
    markers_before: int = 0
    markers_after: int = 0
    issues: List[FidelityIssue] = field(default_factory=list)

    @property
    def high_risk(self) -> List[FidelityIssue]:
        return [i for i in self.issues if i.kind == 'high_risk']

    def summary(self) -> Dict[str, object]:
        """落库/展示用的紧凑结构（不含原文，避免把转录塞进 quality_detail）。"""
        return {
            'adoption_status': self.adoption_status,
            'similarity': self.similarity,
            'edits': self.edits,
            'edit_budget': self.edit_budget,
            'lines_before': self.lines_before,
            'lines_after': self.lines_after,
            'markers_before': self.markers_before,
            'markers_after': self.markers_after,
            'issues': [i.to_dict() for i in self.issues],
        }


# ────────────────────────── 解析 ──────────────────────────

def parse_transcript(text: str) -> dict:
    """拆行并抽取标记。返回 lines/bodies/markers/marker_counter。"""
    lines, bodies, markers = [], [], []
    for raw in (text or '').splitlines():
        line = raw.strip()
        if not line:
            continue
        found = []
        for kind, regex in (('ts', TS_RE), ('spk', SPEAKER_RE)):
            for match in regex.finditer(line):
                found.append((kind, match.group(0), match.start()))
        found.sort(key=lambda item: item[2])
        body = line
        for kind, token, _pos in found:
            markers.append((kind, token))
            body = body.replace(token, '', 1)
        lines.append(line)
        bodies.append(body.strip())
    return {
        'lines': lines,
        'bodies': bodies,
        'markers': markers,
        'marker_counter': _counter(markers),
    }


def _counter(items) -> Dict:
    result: Dict = {}
    for item in items:
        result[item] = result.get(item, 0) + 1
    return result


def strip_markers(text: str) -> str:
    return SPEAKER_RE.sub('', TS_RE.sub('', text or ''))


def normalize(text: str) -> str:
    """去标记 + 去全部空白：换行/缩进差异不该算成内容差异。"""
    return re.sub(r'\s+', '', strip_markers(text))


def count_markers(text: str) -> int:
    """与 ai_processor._count_markers 同口径的标记总数。"""
    return len(TS_RE.findall(text or '')) + len(SPEAKER_RE.findall(text or ''))


def similarity(before: str, after: str) -> float:
    left, right = normalize(before), normalize(after)
    if not left and not right:
        return 1.0
    return SequenceMatcher(None, left, right).ratio()


PUNCT_RE = re.compile(r'[^\w\u4e00-\u9fff]+')


def content_only(text: str) -> str:
    """去掉标记、空白与标点，只留可承载事实的字符（补标点不算改动）。"""
    return PUNCT_RE.sub('', strip_markers(text or ''))


def edit_count(before: str, after: str) -> int:
    """去标点后的改动字符量（替换/删除/插入的字符数之和）。"""
    left, right = content_only(before), content_only(after)
    matcher = SequenceMatcher(None, left, right, autojunk=False)
    total = 0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag != 'equal':
            total += max(i2 - i1, j2 - j1)
    return total


def edit_budget(length: int, edit_ratio: float = EDIT_RATIO,
                min_edits: int = MIN_EDIT_BUDGET) -> int:
    return max(min_edits, int(length * edit_ratio))


def line_align_ratio(before_bodies: List[str], after_bodies: List[str]) -> float:
    if not before_bodies and not after_bodies:
        return 1.0
    matcher = SequenceMatcher(None, before_bodies, after_bodies, autojunk=False)
    matched = sum(block.size for block in matcher.get_matching_blocks())
    return 2 * matched / (len(before_bodies) + len(after_bodies))


def marker_loss(before: dict, after: dict) -> List[str]:
    """原标记丢失清单（某个标记出现次数变少即算丢）。"""
    lost = []
    for marker, count in before['marker_counter'].items():
        if after['marker_counter'].get(marker, 0) < count:
            lost.append(marker[1])
    return lost


def _numbers(text: str) -> Dict[str, int]:
    body = strip_markers(text)
    return _counter(match.replace(' ', '').lower() for match in NUMBER_RE.findall(body))


def _quote_texts(text: str) -> List[str]:
    body = strip_markers(text)
    return [normalize(next(g for g in m.groups() if g)) for m in QUOTE_RE.finditer(body)]


def high_risk_diff(before: str, after: str) -> List[FidelityIssue]:
    """数字/剂量、否定词、引文内容的三类高风险差异。"""
    issues: List[FidelityIssue] = []

    nums_before, nums_after = _numbers(before), _numbers(after)
    for num, count in nums_before.items():
        if nums_after.get(num, 0) < count:
            issues.append(FidelityIssue('high_risk', f'数字/剂量消失：{num}', before=num))
    for num, count in nums_after.items():
        if nums_before.get(num, 0) < count:
            issues.append(FidelityIssue('high_risk', f'数字/剂量新增：{num}', after=num))

    body_before, body_after = strip_markers(before), strip_markers(after)
    neg_before = sum(body_before.count(w) for w in NEGATION_WORDS)
    neg_after = sum(body_after.count(w) for w in NEGATION_WORDS)
    if neg_before != neg_after:
        issues.append(FidelityIssue(
            'high_risk', f'否定词数量变化：{neg_before}→{neg_after}'))

    # 引文只看「被引内容」：模型补引号不算改动，凭空造引文才算
    original_norm = normalize(before)
    for quote in _quote_texts(after):
        if quote and quote not in original_norm:
            issues.append(FidelityIssue('high_risk', '出现原文没有的引文', after=quote[:60]))
    return issues


# ────────────────────────── 主判定 ──────────────────────────

def check_fidelity(original: str, corrected: str,
                   edit_ratio: float = EDIT_RATIO,
                   min_edits: int = MIN_EDIT_BUDGET) -> FidelityReport:
    """判定单个校正单元的采用/回退。无法比较一律 fail-closed（reverted）。"""
    if not (corrected or '').strip():
        return FidelityReport(REVERTED, issues=[
            FidelityIssue('empty_output', '校正结果为空，按失败处理并保留原文')])

    try:
        before, after = parse_transcript(original), parse_transcript(corrected)
    except Exception as exc:  # 解析异常不许静默当成零改动
        return FidelityReport(REVERTED, issues=[
            FidelityIssue('parse_error', f'无法解析校正结果：{exc}')])

    sim = similarity(original, corrected)
    edits = edit_count(original, corrected)
    gated_len = len(content_only(original))
    budget = edit_budget(gated_len, edit_ratio, min_edits)
    report = FidelityReport(
        ADOPTED,
        similarity=round(sim, 4),
        edits=edits,
        edit_budget=budget,
        lines_before=len(before['lines']),
        lines_after=len(after['lines']),
        markers_before=len(before['markers']),
        markers_after=len(after['markers']),
    )

    # 结构变化只记 issue，不阻断（0.1：严格行等误拒 75%）。
    # 行数没变时不报可对齐率：一行改字就会把比率压到 0.83，那是噪声不是信号。
    if report.lines_before != report.lines_after:
        align = line_align_ratio(before['bodies'], after['bodies'])
        report.issues.append(FidelityIssue(
            'restructure',
            f'行数变化 {report.lines_before}→{report.lines_after}，行级可对齐率 {align:.2f}'))
    if report.markers_after > report.markers_before:
        report.issues.append(FidelityIssue(
            'marker_duplicated', f'标记数增加 {report.markers_before}→{report.markers_after}（拆行重复）'))

    if gated_len >= MIN_GATED_LENGTH and edits > budget:
        report.issues.append(FidelityIssue(
            'too_many_edits',
            f'改动 {edits} 字超过预算 {budget}（相似度 {sim:.3f}），疑似重写而非校正'))
        report.adoption_status = REVERTED

    lost = marker_loss(before, after)
    if lost:
        report.issues.append(FidelityIssue(
            'marker_lost', f'丢失标记：{"、".join(lost)}', marker=lost[0]))
        report.adoption_status = REVERTED

    risks = high_risk_diff(original, corrected)
    if risks:
        report.issues.extend(risks)
        report.adoption_status = REVERTED

    return report


def is_adopted(original: str, corrected: str) -> bool:
    return check_fidelity(original, corrected).adoption_status == ADOPTED


def threshold_source() -> Optional[str]:
    """给日志/文档用的阈值来源说明（避免有人把 2% 当已验证值）。"""
    return 'probe-0.1-findings.md（编辑预算 2% / 最少 2 字；合成样本，真实分布待补）'
