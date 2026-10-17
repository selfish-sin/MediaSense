"""防回归：glob/rglob 的模式串不许由文件名或标题拼出来（2026-10-17 真机事故）。

事故：云端 ASR 用 ``glob(f'{prefix}_cloud_*.mp3')`` 反查分片，视频标题
「[拉康研讨班3]第一期13-15节…」里的 ``[ ]`` 被 glob 当成字符集 → 138 片全部
导出成功却命中 0 个，整条云端链路被判"分片为空"降级本地引擎。

规则：``Path.glob`` / ``Path.rglob`` 的第一个参数必须是**字面量**。
按名字找文件只有两条合法路径：``iterdir()`` + 字面量比较（``startswith``/``suffix``），
或者直接用写盘时已经掌握的显式路径（如 ``planned_paths``）。
"""
import ast
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
# 只扫生产代码：tests/scripts/venv/static 不参与
_SCAN_PATTERNS = ('*.py', 'services/**/*.py', 'routers/**/*.py', 'db/**/*.py')


def _iter_sources():
    seen = set()
    for pattern in _SCAN_PATTERNS:
        for path in BACKEND.glob(pattern):
            if path in seen:
                continue
            seen.add(path)
            yield path


def _dynamic_glob_calls(tree: ast.AST):
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute) or func.attr not in ('glob', 'rglob'):
            continue
        if not node.args:
            yield node.lineno, f'{func.attr}() 没传模式串'
            continue
        first = node.args[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            continue
        yield node.lineno, f'{func.attr}({ast.unparse(first)})'


def test_no_name_derived_glob_patterns():
    violations = []
    for path in _iter_sources():
        tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
        for lineno, detail in _dynamic_glob_calls(tree):
            violations.append(f'{path.relative_to(BACKEND)}:{lineno} {detail}')
    assert not violations, (
        '禁止用文件名/标题拼 glob 模式串（标题里的 [ ] * ? 会被当字符集，'
        '文件存在也会匹配不到）：\n  ' + '\n  '.join(violations)
    )
