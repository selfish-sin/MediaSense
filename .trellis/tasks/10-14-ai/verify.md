# 追问AI调用健壮性 - Verify

## 验证命令与结果

| 检查 | 命令 | 结果 |
|---|---|---|
| 后端全量回归 | `cd backend && pytest -q` | **1324 passed**（新增 6 个：探测温度 2 + 追问兜底 4） |
| 前端构建 | `python verify.py frontend` | **ALL CHECKS PASSED**（告警均为 node_modules 既有） |
| 真实路径验收 | 7001 重启后真实追问（指定首选 `deepseek-v4-flash-st`） | 见下 |

## 真实路径验收（§10.1 GATE，核心路径从真实入口走通）

用**当天真实故障场景**验收，不是 mock：指定首选模型为必吃 400 的 kimi-k3。

```
POST /api/jobs/57f15b80/chat/sessions/cdcfa7fc-268/stream
{"content": "用一句话概括这个文本的核心论点，不超过 30 字。", "model": "deepseek-v4-flash-st"}

data: {"type": "fallback", "from": "deepseek-v4-flash-st", "to": "gpt-6-astra",
       "to_name": "gpt-6.1-sol", "index": 2, "total": 9,
       "reason": "HTTP 400: field Temperature invalid, only 1 is allowed for this model"}
data: {"type": "content", "delta": "..."}      ← 备用模型正常作答
data: {"type": "done", "token_usage": {...}}
```

即：当天让追问全线失败的同一个 400，现在自动换候选并成功返回，且换模型原因对用户可见。
验收产生的测试会话已删除，未污染用户数据。

## 定向测试覆盖（新增 `backend/tests/test_chat_fallback.py`）

| 用例 | 守护的行为 |
|---|---|
| `test_switches_to_next_candidate` | 首选 400 零正文 → 换候选成功；`fallback` 事件含真实原因；token 落到 done |
| `test_all_candidates_fail_reports_last_reason` | 全失败只报最后一个真实原因，且不写库 |
| `test_all_candidates_connect_error_keeps_legacy_contract` | 连接层全失败 → 仍落「(生成出错)」+ `done`（既有契约不退化） |
| `test_ring_disabled_keeps_single_attempt` | 环未启用 → 只试首选，行为与改动前一致 |
| `test_emitted_content_stops_fallback` | 已吐正文后失败 → 不换模型（防混血） |
| `test_emitted_thinking_also_stops_fallback` | 思考过程也算已吐字，同样不换 |

测试策略：只替换 `httpx` 客户端层，候选解析 / SSE 组装 / 换模型判定 / 落库全部走真实代码。

## 过程中修掉的两个自引入问题

1. 假客户端每个候选重建 → script 被重复消费，表现为"换了模型却还是同一个错误"（测试替身 bug，非产品代码）。
2. `sink` 存的原因已带「模型调用失败」前缀，外层又加一次 → 文案变成「模型调用失败 模型调用失败 …」；改为 sink 只存原始原因、外层统一加前缀。

## 遗留 / 不做

- 不自动改用户库里任何模型的 temperature 值（探测只是不再说谎，值仍由用户决定）。
- 联网检索全挂属 Clash 节点与订阅问题（环境侧），非代码缺陷，不在本次改动范围。
