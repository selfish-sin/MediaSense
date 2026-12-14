"""任务前质量与成本预检（2026-11-18 深度质量升级 3.1）。

硬约束：
- **零外部调用**：只读本地维度表、覆盖层与配置，不发任何模型/网络请求；
- **成本未知就写未知**，禁止显示 0 元或「不超限」；
- 预检自身异常必须报错，不得返回「通过」；
- 冲突只登记**实测存在**的两条（见 REGISTERED_CONFLICTS），不臆造。

三档：block（不能提交）/ warn（需确认）/ info（可确认的降级说明）。
"""
import logging
from typing import Any, Dict, List, Optional

from services.prompt_builder import (
    PROMPT_DIMENSIONS,
    _get_module_template,
    _load_module_overrides,
    normalize_dimensions,
)

logger = logging.getLogger(__name__)

BLOCK = 'block'
WARN = 'warn'
INFO = 'info'

# 已登记跨维度冲突（每条都必须在真实提示词里能指到双方原文）
REGISTERED_CONFLICTS: List[Dict[str, Any]] = [
    {
        'code': 'tcm_vs_standard',
        # 2026-12-14：mode 并入 role，原 mode=tcm 现在是 role=tcm
        'when': {'role': ['tcm'], 'rules': ['standard']},
        'level': WARN,
        'message': '中医人设的「允许补全出处/引入学科通识」与 standard 立场「不添加未提及的信息」互相矛盾',
        'sides': [
            {'dimension': 'role', 'module': 'tcm', 'hint': '认知框架第 6 条：补全出处与原句、引入学科通识'},
            {'dimension': 'rules', 'module': 'standard', 'hint': '第 1 条：不添加视频中未提及的信息'},
        ],
        'action': '把分析立场改为 deep（推荐），或换用不补注的角色',
    },
    {
        'code': 'descriptive_vs_chapter_eval',
        'when': {'rules': ['descriptive', 'recorder'],
                 'output': ['chapters', 'study_chapters', 'tcm_chapters', 'briefing_report']},
        'level': INFO,
        'message': '「只描述不评述」立场与分章形态的全篇评价栏目存在张力，公共纪律已按形态让位',
        'sides': [
            {'dimension': 'rules', 'module': 'descriptive', 'hint': '只描述不评述'},
            {'dimension': 'output', 'module': 'chapters', 'hint': '全篇综合/评价栏目'},
        ],
        'action': '无需处理：公共块已裁决由分章形态保留评价栏目',
    },
]

# 篇幅并入 depth 后，有效篇幅档直接由 depth 决定（2026-12-14）
_AUTO_BY_DEPTH = {'quick': 'brief', 'standard': 'normal', 'deep': 'full', 'none': 'none'}

# 「full 档 + 素材过短」的注水预警阈值（与 full 档自身「素材不足 8000 字」一致）
INFLATION_CHARS = 8000
# 分批阈值（ai_processor 的 max_chars）：超过它才需要担心合批
BATCH_CHARS = 80000

# 这几个维度的正文不能为空（其余维度允许空模板，如 mode=general「通用（空）」）
_REQUIRED_NONEMPTY = ('rules', 'depth', 'output')


def _item(level: str, code: str, message: str, **extra) -> Dict[str, Any]:
    data = {'level': level, 'code': code, 'message': message}
    data.update({k: v for k, v in extra.items() if v is not None})
    return data


def effective_word_count(dimensions: Dict[str, str]) -> str:
    """有效篇幅档：depth 为准；历史任务残留的 word_count 键静默忽略。"""
    dims = normalize_dimensions(dimensions)
    depth = str(dims.get('depth') or 'standard')
    return _AUTO_BY_DEPTH.get(depth, 'normal')


def _check_dimensions(dimensions: Dict[str, str],
                      overrides: Dict[str, Dict[str, str]]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for dim_key, module_key in (dimensions or {}).items():
        if dim_key not in PROMPT_DIMENSIONS:
            items.append(_item(
                WARN, 'unknown_dimension',
                f'维度 {dim_key} 不存在，会被静默忽略（选择可能没生效）',
                location=dim_key))
            continue
        valid = {m['key'] for m in PROMPT_DIMENSIONS[dim_key]['modules']}
        custom = set((overrides or {}).get(dim_key, {}))
        if module_key not in valid and module_key not in custom:
            items.append(_item(
                BLOCK, 'invalid_module',
                f'{dim_key}={module_key} 不存在，提交后会回退到默认档位',
                location=f'{dim_key}.{module_key}',
                action='重新选择该维度，或先在模板中心创建该模块'))
            continue
        if module_key in custom and _get_module_template(dim_key, module_key, overrides) == '':
            items.append(_item(
                BLOCK, 'empty_override',
                f'{dim_key}.{module_key} 的覆盖正文为空，该段纪律会整段消失',
                location=f'{dim_key}.{module_key}',
                action='在模板中心补写正文，或恢复该模块默认值'))
    # 必用维度的正文为空要拦（代码被改坏时比静默退化好）；
    # content_type=general 这类「本来就是空模板」的档位不算缺口。
    for dim_key in _REQUIRED_NONEMPTY:
        module_key = dimensions.get(dim_key)
        # 2026-12-13：`none` 是显式「不注入」档位，不算正文缺口
        if not module_key or module_key == 'none':
            continue
        tpl = _get_module_template(dim_key, module_key, overrides)
        if not tpl.strip():
            items.append(_item(
                BLOCK, 'empty_template',
                f'{dim_key}.{module_key} 正文为空，拼装后的提示词会缺这一节',
                location=f'{dim_key}.{module_key}',
                action='恢复该模块的代码默认值或补写覆盖正文'))
    return items


def _check_conflicts(dimensions: Dict[str, str]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for rule in REGISTERED_CONFLICTS:
        matched = True
        for dim_key, expected in rule['when'].items():
            allowed = expected if isinstance(expected, list) else [expected]
            if str(dimensions.get(dim_key) or '') not in allowed:
                matched = False
                break
        if not matched:
            continue
        sides_text = '；'.join(
            f"{s['dimension']}={s['module']}（{s['hint']}）" for s in rule['sides'])
        items.append(_item(
            rule['level'], rule['code'], rule['message'],
            location=sides_text, action=rule.get('action'), sides=rule['sides']))
    return items


def _check_length(dimensions: Dict[str, str],
                  text_chars: Optional[int]) -> List[Dict[str, Any]]:
    if text_chars is None:
        return [_item(INFO, 'length_unknown',
                      '未提供素材字数：篇幅是否匹配无法预估（不显示为 0 元/不超限）')]
    items: List[Dict[str, Any]] = []
    wc = effective_word_count(dimensions)
    if wc == 'full' and text_chars < INFLATION_CHARS:
        items.append(_item(
            WARN, 'inflation_risk',
            f'素材约 {text_chars} 字，篇幅档为详尽（不少于 12000 字），存在注水风险',
            location=f'depth={dimensions.get("depth", "standard")}→{wc}',
            action='建议改用 normal（3000–5000 字）或 brief（≤500 字）'))
    if text_chars > BATCH_CHARS:
        items.append(_item(
            INFO, 'batch_expected',
            f'素材约 {text_chars} 字，超过单批上限 {BATCH_CHARS} 字，将按批生成',
            location='ai_processor._WC_MAP / max_chars',
            action='长文请确认输出形态是否需要跨批全篇结论（本期按形态分别处理）'))
    return items


def _check_cost(model: str) -> List[Dict[str, Any]]:
    if not model:
        return []
    # 价格表未接入：如实标未知，不编 0 元
    return [_item(INFO, 'cost_unknown', '本机未接入价格表，本次调用费用未知',
                  location=model, action='按实际账单核对，不要依赖 0 元提示')]


def run_precheck(dimensions: Dict[str, str], *, text_chars: Optional[int] = None,
                 model: str = '') -> Dict[str, Any]:
    """返回 {ok, severity, items, conflicts, word_count, external_calls:0}。

    异常直接抛给调用方（路由层转 500），不返回「通过」。
    """
    # 历史 8 维键（mode/word_count/tone/language）静默归一，不产生 unknown_dimension 告警
    dims = normalize_dimensions(dimensions)
    overrides = _load_module_overrides()

    items = _check_dimensions(dims, overrides)
    items += _check_conflicts(dims)
    items += _check_length(dims, text_chars)
    items += _check_cost(model)

    levels = {i['level'] for i in items}
    severity = BLOCK if BLOCK in levels else (WARN if WARN in levels else ('info' if INFO in levels else 'ok'))
    return {
        'ok': BLOCK not in levels,
        'severity': severity,
        'items': items,
        'conflicts': [i for i in items if 'sides' in i],
        'word_count_effective': effective_word_count(dims),
        'external_calls': 0,
    }
