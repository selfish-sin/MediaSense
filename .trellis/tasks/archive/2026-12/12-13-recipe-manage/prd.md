# 配方管理：内置可改、可删、可排序

## Goal

前端配方层：内置配方就地编辑（不另存新配方）、可删除、可上移下移排序；overlay 存 localStorage；模板中心提供恢复内置；配方条顺序同步。

## Requirements

- 用户在「模板管理 → 预设配方」选中内置配方后：
  - 改名/描述/8 维后点保存，**就地更新该内置配方**（key 不变），不再生成 `usr_` 新配方。
  - 可删除内置配方；删除后从工作台配方条消失。
  - 可上移/下移调整顺序；工作台配方条按该顺序显示。
- 普通自定义配方（`usr_`）保持现有行为：可编辑、可删除。
- 提供「恢复内置」：清除内置配方的改名/维度覆盖与删除标记，恢复代码默认；用户自定义配方不受影响。
- 持久化用 localStorage（与现有「我的配方」一致），不改后端 API/数据库。
- 删除/覆盖后若内置配方引用的模块 key 已下线，加载时清理失效维度，不静默改 key。
- 不新增后端依赖；不改 HomeView 的配方渲染逻辑（它读 `settings.recipes`，顺序自动生效）。

## Acceptance Criteria

- [ ] 编辑内置配方保存后，key 不变、列表数量不变，工作台按钮名称/维度更新。
- [ ] 删除内置配方后列表少一项；「恢复内置」后回到默认并保留原顺序位置（若之前排序过）。
- [ ] 上移/下移改变 `settings.recipes` 顺序，工作台配方条同步。
- [ ] 自定义配方的保存/删除不回归。
- [ ] localStorage 键：`yt_tool_builtin_recipe_overrides` / `yt_tool_deleted_recipes` / `yt_tool_recipe_order`；异常 JSON 降级为空。
- [ ] 前端单测覆盖：就地编辑、删除+恢复、排序、失效维度清理。
- [ ] `verify.py frontend` 全绿；7001 真实页面操作路径复验（编辑→工作台→排序→删除→恢复）。

## Notes

- Keep `prd.md` focused on requirements, constraints, and acceptance criteria.
