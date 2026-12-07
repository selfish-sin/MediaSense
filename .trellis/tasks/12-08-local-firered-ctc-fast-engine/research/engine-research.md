# FireRedASR2-CTC 快速档选型依据（2026-12-08，Exa 检索）

> 本文件是 Exa / 官方文档结论的落盘记录，避免结论只留在对话里。**官方样例速度不等于本机实测**。

## 选中的模型

- `sherpa-onnx-fire-red-asr2-ctc-zh_en-int8-2026-02-25.tar.bz2`：v2 CTC 分支，中英 + 20 多种方言；官方包约 740MB（`model.int8.onnx` + `tokens.txt`）。
- 来源：https://k2-fsa.github.io/sherpa/onnx/FireRedAsr/pretrained.html
- 该 CTC 模型是从 FireRedASR2-AED 同一权重转换出的 CTC 分支（attention decoder 被排除）；官方没有单独发布 CTC 的 CER 表。

## 速度量级（官方样例，非本机）

同一份 272.448s 长音频、3 线程：

| 模型 | 耗时 | RTF |
|---|---|---|
| FireRedASR2-CTC int8 | 15.693s | **0.058** |
| FireRedASR2-AED int8 | 49.470s | 0.182 |

约 3 倍。这是 sherpa 官方文档在其测试机上的数字；本项目验收门槛定为**本机同素材 ≥1.5 倍**且质量不崩，未达标就不接入。

## 质量边界

- FireRedASR2S 官方基准（普通话 4 项平均 CER）：AED **3.05**，LLM 2.89，Qwen3-ASR-1.7B 3.76，豆包 3.69，Fun-ASR 4.16；方言 19 项 AED 11.67 vs Qwen3 11.85。来源：https://github.com/FireRedTeam/FireRedASR2S
- 第三方使用报告（Nosub，2025-12-12）评价：FireRedASR2-CTC 版本「速度快、准确度低」，AED 版「速度慢、准确度高」。来源：https://nosub.net/posts/p/305
- 因此 CTC 只作为**快速档**，不替换 AED 质量档；实现后用同一段音频对比字数、术语和幻觉，而不是只看 RTF。

## 为什么不选其它候选

- Qwen3-ASR-0.6B int8（2026-03-25）：sherpa 官方 CPU 样例 RTF 约 0.077–0.15，但中文公开基准弱于 FireRed；项目 2026-09-15 已实测并放弃 LLM 自回归解码类本地引擎（RTF 0.5–1.0 + 重复循环幻觉）。见 `.trellis/spec/backend/transcription-chain.md` §5.1。
- Rumble-2-Flash int8（2026-12-04）：0.5B / Apache-2.0，控制 token 修复需 sherpa 2.0.3，本机是 1.13.8；升级依赖风险大，且仍是自回归路线。来源：https://github.com/k2-fsa/sherpa-onnx/pull/4395
- FireRedASR2-LLM / Qwen3-ASR-1.7B：精度上限更高，但本机 RTX 3060 Laptop 6GB 当前约 3GB 空闲，且 `onnxruntime 1.26.0` 只有 CPU provider，不适合。

## 本机前置条件（已核对）

- `sherpa_onnx.__version__ == 1.13.8`，`OfflineRecognizer` 同时提供 `from_fire_red_asr` 与 `from_fire_red_asr_ctc`。
- `onnxruntime 1.26.0` providers 仅 `CPUExecutionProvider`；GPU 加速本方案不涉及。
- ModelScope 下载源 HEAD 200：`https://modelscope.cn/models/csukuangfj/asr-models/resolve/master/sherpa-onnx-fire-red-asr2-ctc-zh_en-int8-2026-02-25.tar.bz2`
