# 设计：配方管理

## 1. 存储

沿用前端 localStorage，不动后端：

| 键 | 内容 |
|---|---|
| `yt_tool_user_recipes`（已有） | 自定义配方数组 |
| `yt_tool_builtin_recipe_overrides`（新） | `{ key: { name, desc, dimensions } }`，只存被改过的内置配方 |
| `yt_tool_deleted_recipes`（新） | `[key]`，被删除的配方（内置为主） |
| `yt_tool_recipe_order`（新） | `[key]`，工作台配方条顺序 |

读取容错：JSON 解析失败/类型不对 → 空对象/空数组，不阻断页面。

## 2. 合并

`settingsStore.recipes` 计算顺序：

1. `backendRecipes + userRecipes`，按 key 去重（保留现有语义）。
2. 过滤 `deletedRecipes`。
3. 内置配方若在 `builtinOverrides` 中，合并 name/desc/dimensions（内置 key 不变）。
4. 按 `recipeOrder` 排序；不在 order 中的按原顺序追加。

`matchRecipeKey` 继续用合并后的 dimensions，所以改内置配方后高亮仍准确。

## 3. Actions

- `saveRecipe(recipe)`：`usr_` → 更新/追加 userRecipes；内置 → 写入 overrides（就地，不新增）。
- `deleteRecipe(key)`：`usr_` → 从 userRecipes 删；内置 → 加 deletedRecipes。
- `resetBuiltinRecipes()`：清空 overrides + deletedRecipes，保留 order（恢复的内置回到原顺序位置）。
- `moveRecipe(key, delta)`：按当前 `recipes` 顺序交换相邻项，整体写入 recipeOrder。
- `sanitizeBuiltinOverrides(dims)`：模块 key 下线时从 override 的 dimensions 移除并写回（与 userRecipes 清理同口径）。

保留 `saveUserRecipe` / `deleteUserRecipe` 作为兼容别名，避免旧测试/调用断裂。

## 4. UI

`TemplatesView` 预设配方编辑器：

- 保存：已有 key 就地保存；新建才 `genRecipeKey`。
- 删除：任何配方都可删；内置删除文案提示可用「恢复内置」找回。
- 新增「上移 / 下移」按钮（无选中或到边界时禁用）。
- 新增「恢复内置」按钮（确认后调用 reset）。
- 提示文案改为：内置可直接改/删/排序；删除可在「恢复内置」找回。

`HomeView` / `DimensionSelector` 不改：它们渲染 `settings.recipes`，顺序与内容自动同步。

## 5. 测试

- `settingsStore.test.js` 新增：
  - 内置就地编辑：key 不变、数量不变、名称/维度生效。
  - 删除内置 + reset：列表恢复。
  - 排序：moveRecipe 后 recipes 顺序变化并写 localStorage。
  - 失效维度清理：override 中已下线 module key 被移除。
- 现有自定义配方测试保持通过。

## 6. 不做

- 不改后端 RECIPES / API / DB。
- 不做跨浏览器/跨设备同步；localStorage 与现有「我的配方」一致。
- 不做拖拽排序（上移/下移足够，低复杂度）。
