# 本地 ASR 新增 FireRedASR2-CTC 快速档 - PRD

## 需求

在不替换现役 FireRedASR2-AED（质量档）的前提下，给本地 ASR 增加一个速度优先引擎 `firered_ctc`，基于 sherpa-onnx 官方转换的 `sherpa-onnx-fire-red-asr2-ctc-zh_en-int8-2026-02-25`。用户可在模型管理页显式选择并下载，识别结果走与现役引擎完全相同的 SRT/TXT 契约。

## 具体例子

- 在「模型管理 → ASR 模型 → 本地引擎」列表里看到两条 FireRed：`firered`（质量档）与 `firered_ctc`（快速档），后者标注「快，精度略低」。
- 提交任务时 `engine=firered_ctc`：模型缺失才触发下载；结果 SRT/TXT 的时间轴、标点与缓存身份与现役引擎一致，但缓存不会与 `firered` 串味。
- 普通用户不选 `firered_ctc` 时，行为、默认引擎、回退链完全不变。

## 验收标准

- [ ] `LOCAL_ENGINES` 同时包含 `firered` 与 `firered_ctc`；新引擎的就绪判定、文件明细、后台下载/取消/删除、忙碌判断由通用生命周期按 key 生效。
- [ ] 新引擎用 `OfflineRecognizer.from_fire_red_asr_ctc`，复用现有 VAD / CT-Transformer 标点 / 句级写盘管线，不引入 torch，也不引入 LLM 自回归解码。
- [ ] `config.py` 与 `config.example.py` 均新增 `FIRERED_CTC_MODEL_DIR`，指向 `models/firered_asr2_ctc/sherpa-onnx-fire-red-asr2-ctc-zh_en-int8-2026-02-25`。
- [ ] `transcriber.py` 的引擎标签、白名单、回退链与缓存身份支持 `firered_ctc`；`firered` 仍是默认本地质量档，`local` Whisper 仍是链尾兜底。
- [ ] 定向 pytest 全绿；同一段本地音频上 AED vs CTC 实测 RTF / 字数 / 幻觉对比写入任务 research 记录。
- [ ] 真实浏览器（7001）确认模型管理页列出两个引擎，下载/状态/删除交互无 console error。
- [ ] 保留判据：本机 RTF 至少比 AED 快 1.5 倍，且无成段重复循环幻觉、无明显吞字；未达标则不接为可选引擎，只保留实测记录。

## 不做项

- 不把 CTC 设为默认引擎，不修改 AED 的任何识别参数。
- 不引入 Qwen3-ASR / Fun-ASR-Nano / Rumble 等 LLM 自回归本地引擎。
- 不升级 sherpa-onnx / onnxruntime，不尝试 CUDA 推理。
- 不改云端 provider、不改 Whisper 链路、不做数据库迁移、不 git push。

## 影响范围

- `backend/services/local_asr.py`（注册表 + 解码管线 + 分发）
- `backend/config.py`、`backend/config.example.py`（模型路径）
- `backend/services/transcriber.py`（引擎标签 / 白名单 / 回退链）
- `backend/tests/test_local_asr.py`（注册表与路由断言）
- `.trellis/spec/backend/transcription-chain.md`、`CONTEXT.md`（验收后同步）

## 风险与回滚

- 风险等级：M1（跨模块但注册表模式现成、无需切片编排）。
- 不可逆操作：无数据库/配置迁移；唯一新增磁盘占用为 CTC 模型约 740MB（gitignored `models/`）。
- 回滚方式：删除 `firered_ctc` 注册表条目、配置常量、解码分支与相关测试断言，删除 `models/firered_asr2_ctc/`；`firered` 路径与代码保持原样，回滚后行为与改动前一致。
