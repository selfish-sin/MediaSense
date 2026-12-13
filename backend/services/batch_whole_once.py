"""多批时「全篇栏目只生成一次」的装配与指令草案（2026-11-18 / 4.1）。

**开关默认关闭，且不会自动注入**：指令正文属于提示词资产（`CONTEXT.md:7`），
按执行约定第 6 条必须先给用户看逐字 diff、确认后才允许合入。
本模块只做两件可独立验证的事：

1. `build_directive(titles)` —— 待确认的「本批只写 ### 正文」注入块文案；
2. `assemble(parts, whole_text, titles)` —— 假设各批只写正文，按模板顺序装配。

装配复用 `ai_processor._assemble_batched`，避免再写一套分段规则。
"""
from typing import Dict, Iterable, List, Optional

from services.prompt_builder import PROMPT_DIMENSIONS, _get_module_template, _load_module_overrides
from services.quality_flags import flag

# 与分章形态互斥：分章已有自己的跨批装配路径（prompt_builder.OUTPUT_BATCH_SPEC）
CHAPTER_FORMS = ('chapters', 'study_chapters', 'tcm_chapters', 'briefing_report')


def collect_whole_titles(output_key: str,
                         overrides: Optional[Dict[str, Dict[str, str]]] = None) -> List[str]:
    """从所选输出形态的模板里解析 `## ` 级栏目（顺序即模板顺序）。

    不写死形态清单：模板改了栏目，这里自动跟着变；没有 `## ` 就返回空列表。
    """
    if not output_key:
        return []
    overrides = overrides if overrides is not None else _load_module_overrides()
    template = _get_module_template('output', output_key, overrides)
    titles: List[str] = []
    for line in template.splitlines():
        stripped = line.strip()
        if stripped.startswith('## ') and stripped[3:].strip():
            titles.append(f'## {stripped[3:].strip()}')
    return titles


def should_apply(output_key: str, batch_count: int, flag_enabled: Optional[bool] = None) -> bool:
    """是否需要走「全篇一次」路径：开关开 + 多批 + 有全篇栏目 + 非分章形态。"""
    if output_key in CHAPTER_FORMS:
        return False
    if batch_count <= 1:
        return False
    enabled = flag('ENABLE_BATCH_WHOLE_ONCE') if flag_enabled is None else flag_enabled
    if not enabled:
        return False
    return bool(collect_whole_titles(output_key))


def build_directive(titles: Iterable[str]) -> str:
    """待用户确认的分批注入块（未合入任何拼装路径前只是文本）。"""
    names = '、'.join(t.lstrip('# ') for t in titles) or '全篇栏目'
    return (
        '【分批输出约束】\n'
        '本次内容较长，已分多次处理，你只负责当前这一部分：\n'
        f'- 不要输出任何 `## ` 开头的全篇栏目；{names} 由汇总阶段统一生成。\n'
        '- 只输出 `### ` 小节正文，保持时间戳、说话人与原有顺序。\n'
        '- 不要把本部分写成独立总结，也不要重复其他部分已经写过的结论。'
    )


def assemble(parts: List[str], whole_text: str, titles: List[str]) -> str:
    """按模板顺序装配：首个栏目在前、章节正文居中、其余栏目随后。

    直接复用分章路径的装配函数，保证两条路径的排版规则一致。
    """
    from services.ai_processor import _assemble_batched
    return _assemble_batched('\n\n'.join(p for p in parts if p.strip()), whole_text, titles)


def is_registered_form(output_key: str) -> bool:
    return any(m['key'] == output_key for m in PROMPT_DIMENSIONS['output']['modules'])
