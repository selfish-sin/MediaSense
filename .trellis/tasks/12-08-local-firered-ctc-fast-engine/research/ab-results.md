# AED vs CTC 本机 A/B 实测（2026-12-08）

> 口径：同一段音频、同一台机器（RTX 3060 Laptop 6GB / 16 核 CPU / sherpa-onnx 1.13.8 / ORT CPU）、
> 同一生产管线（`ffmpeg 16k mono → silero VAD → 段间并行解码 6 workers × 3 threads → CT-Transformer 标点 → 句级 SRT/TXT`）。
> 音频取自两个模型包自带的相同 `test_wavs`，用 ffmpeg concat 拼接；临时目录随脚本结束清理，不落用户数据。

## 结果

| 素材 | 引擎 | 墙钟 | RTF | 段数 | 字数 |
|---|---|---:|---:|---:|---:|
| 5 段拼接 / 36.66s | FireRedASR2-AED int8 | 12.30s | 0.335 | 9 | 181 |
| 5 段拼接 / 36.66s | FireRedASR2-CTC int8 | 6.00s | 0.164 | 9 | 173 |
| `0.wav` ×6 / 60.32s | FireRedASR2-AED int8 | 11.86s | 0.197 | 18 | 294 |
| `0.wav` ×6 / 60.32s | FireRedASR2-CTC int8 | 6.88s | 0.114 | 18 | 258 |

- 本机全管线加速：**2.05x（36.7s）** 与 **1.72x（60.3s）**；纯解码段日志 6s → 3s（36.7s 素材）。
- 官方样例的 3x 没有在本机复现，**不要对外说 3 倍**；本机真实量级是 1.7–2.1 倍。
- 模型加载：AED 5.3s / CTC 2.4s；CTC 模型 740MB vs AED 1.18GB。

## 文本质量

36.7s 素材（difflib `autojunk=False`）：相似度 **0.904**。
60.3s 素材：相似度 **0.924**（AED 294 字 / CTC 258 字，匹配 255 字）。

CTC 典型差异是字符级误识，不是幻觉：

- `MONDAY` → `M`、`礼拜二` → `礼巴二/礼八二`、`THE DAY` → `THEDAY`、`一般现在时` → `一般，现在时`。
- 段数与 AED 完全一致（9/9、18/18），没有重复循环、没有 0 秒段、没有成段吞字。
- 相似度计算必须用 `SequenceMatcher(..., autojunk=False)`：默认 `autojunk=True` 会把重复文本里的高频字符当垃圾，
  把 0.924 误算成 0.188（本次实测踩过，勿据此判 CTC 不可用）。

## 结论

达到 PRD 保留门槛（本机 ≥1.5x、无循环幻觉、无明显吞字）。**保留 `firered_ctc` 为快速档**，
`firered` 继续作为质量档与默认本地引擎；CTC 不进云端自动回退链。
