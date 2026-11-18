"""质量升级功能开关（唯一解析点）。

约定（`.codeartsdoer/specs/deep_quality_upgrade/tasks.md` 1.2）：
- 默认值只在这里写一次，别在各模块复制；
- 读取顺序：环境变量（同名）→ `config.py`（同名大写）→ 这里的默认值；
- 关闭即走既有路径，且必须字节级等价（测试有断言）。

`ENABLE_BATCH_WHOLE_ONCE` 默认 **False**：它依赖一段「多批时只写 ### 级正文」的新增注入块，
按执行约定第 6 条属于需用户逐字 diff 确认的变更；未确认前保持关闭，装配逻辑不会被启用。
"""
import os
from typing import Dict

DEFAULTS: Dict[str, bool] = {
    'ENABLE_PRECHECK': True,
    'ENABLE_FIDELITY_CHECK': True,
    'ENABLE_QUALITY_STATE': True,
    # 需要新增提示词注入块并经用户确认后才允许打开（见 tasks.md 4.1）
    'ENABLE_BATCH_WHOLE_ONCE': False,
    # 本期不实现分层全局合成；保留键位，避免与 design 的开关表产生「以为开了」的偏差
    'ENABLE_GLOBAL_SYNTHESIS': False,
}


def _as_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in ('1', 'true', 'yes', 'on')


def flag(name: str) -> bool:
    """读取开关当前值。未知名字按 False（不静默造出未登记的行为）。"""
    if name not in DEFAULTS:
        return False
    env = os.environ.get(name)
    if env is not None:
        return _as_bool(env)
    try:
        from services.config_service import get_config
        value = get_config(name, None)
    except Exception:  # 配置不可用不能把调用方打挂，但必须落到默认值而非 True
        value = None
    if value is None:
        return DEFAULTS[name]
    return _as_bool(value)


def snapshot() -> Dict[str, bool]:
    return {name: flag(name) for name in DEFAULTS}
