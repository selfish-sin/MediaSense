# 追问长视频材料取料 - PRD

## 需求
2026-10-14 用户追问「追问到底喂了什么材料、背景材料是什么」，排查发现：追问对转录原文只做
`_truncate(原文, 12000, tail=4000)`——**头尾之外整段丢弃**。一小时视频转录约 10 万字，
实际只喂进去约 16%，而系统提示仍让模型「结合下方背景资料」作答。

**危害比「没有材料」更大**：模型不会说「我没看到」，会顺着残缺的头尾编，
于是幻觉看起来有据可查，用户无从判断该换模型还是该换问题。

## 验收标准
- [x] 短材料（≤ 预算）全量给模型，`mode=full`，前端不弹任何节选提示
- [x] 长材料保留**头尾骨架**（开场铺垫 + 收尾结论）
- [x] 中段按**本轮提问的相关性**打分取 top_k 块，命中内容真的进到提示词
- [x] 片段按**原文顺序**拼回（乱序会让模型误读叙事顺序）
- [x] 被省略的部分用 `…（此处省略约 N 字）…` 显式标记（模型据此知道是节选）
- [x] 一个词都没命中时退化为**等距均匀取样**，不留空白、不退化成「只喂前 1/3」
- [x] 总结改为**头尾取料**（原先只截头，长总结的结论段整段丢失）
- [x] 取料在 `ask` 定稿之后执行（重生成中间轮用**那一轮的原提问**选片段）
- [x] 材料被取样时经 SSE `context` 的 `material_transcript` 如实告知
- [x] 前端用**另一句话**告知节选（与对话精简不混说）
- [x] 预算/块长/命中数全部 env 可调，函数调用时才读常量

## 不做项
- **不动提示词正文**：9 维模板、strict/broad/off 三档的材料约束口径均未改
  （三档本质是联网检索偏向，strict 禁用自身知识属设计意图，本次不碰）
- 不引入外部检索/embedding 依赖（中文分词靠字符 bigram + 词频加权，够用且零依赖）
- 不改联网检索链、兜底环、导出等其它链路

## 影响范围
`backend/services/ctx_select.py`（新增）、`backend/routers/chat.py`（取料时机 + context 事件）、
`frontend/src/utils/chatExport.js`（文案）、`frontend/src/components/ChatPanel.vue`（字段透传）、
`backend/tests/test_chat_context.py`（新增 23 例）、`frontend/src/__tests__/chatExport.test.js`（+5 例）。

## 修复前对照（必做项，已完成）
`test_middle_segment_reaches_prompt` 在 **HEAD 版 `chat.py`** 上运行 → **失败**，报错里提示词内容只剩：

```
'…# 背景资料…视频转录原文（节选）：\n[49:58] 第2998段…\n[49:59] 第2999段…'
```

即只有尾 4000 字，中段确实消失 → 证明该用例能证伪实现（非回归用例在同一次运行中全绿）。

## 实现期抓到的真 bug
`split_chunks` 里 `window.rfind('\n')` 返回的是**窗口内偏移**，而 `cut` 漏加了 `start`，
切片起点会倒退到 `start` 之前 → `while` 原地打转直到 `MemoryError`。
回归用例 `test_terminates_on_text_without_newline` 专门盯这个（无换行长文本场景）。

**通用教训**：凡是把 `find/rfind` 的结果当绝对下标用，先确认它的基准是全文还是当前窗口。

## 配置（env，默认值偏宽，用户明确表示成本可接受）
| 变量 | 默认 | 含义 |
|---|---|---|
| `CHAT_TRANSCRIPT_HEAD_CHARS` | 12000 | 头部骨架 |
| `CHAT_TRANSCRIPT_TAIL_CHARS` | 4000 | 尾部骨架 |
| `CHAT_TRANSCRIPT_BUDGET` | 48000 | 转录总预算（约 3 万 token） |
| `CHAT_TRANSCRIPT_CHUNK_CHARS` | 1200 | 分块粒度 |
| `CHAT_TRANSCRIPT_TOP_K` | 24 | 中段最多取几块 |
| `CHAT_RESULT_HEAD_CHARS` | 16000 | 总结头 |
| `CHAT_RESULT_TAIL_CHARS` | 4000 | 总结尾 |

## 验证
- pytest：`test_chat_context.py` 23 例；连同 `test_routers.py`/`test_chat_fallback.py` 共 207 例
- vitest：`chatExport.test.js` 21 例
- ruff：`All checks passed!`
- `verify.py all`：ALL CHECKS PASSED