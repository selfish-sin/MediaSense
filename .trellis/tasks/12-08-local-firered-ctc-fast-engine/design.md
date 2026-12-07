# 本地 ASR 新增 FireRedASR2-CTC 快速档 - Design

## 架构

沿用 `local_asr.LOCAL_ENGINES` 单一事实源：新增 `firered_ctc` 一条声明（parts = `model.int8.onnx` + `tokens.txt` + 复用现有标点/VAD），`archives` 指向 ModelScope 优先、GitHub 兜底的官方 tar。**生命周期（就绪/下载/删除/锁/详情）零改动**。

解码侧把现役 `transcribe_audio_firered` 中「VAD → 段间并行解码 → 标点 → 写盘」的公共骨架抽成一个内部函数，由 recognizer 工厂参数区分：

- AED 工厂：`OfflineRecognizer.from_fire_red_asr(encoder, decoder, tokens, ...)`
- CTC 工厂：`OfflineRecognizer.from_fire_red_asr_ctc(model, tokens, ...)`

两者都返回 `(srt_path, txt_path, seg_count)`；`transcribe_chunk_text`（云端分片补录）保持只走 AED，不扩大补录面。每个引擎保留自己的模块级锁，避免不同引擎并发时标点模型实例互相踩踏；用户显式选哪个引擎就只锁哪个。

## 契约

- 对外 HTTP 契约不变：`/api/asr/local/{engine}/status|download|remove` 已经按 `{engine}` 通用分发。
- job options 新增合法引擎值 `firered_ctc`；`ENGINE_VALUES`/`_ENGINE_LABELS` 与 `_FALLBACK_CHAINS` 单点补齐：`firered_ctc → local`，不进入 `cloud`/`cloud_free` 自动回退链（与 `firered` 现状一致）。
- ASR 缓存身份已经遍历 `LOCAL_ENGINES` 的 parts 签名，新引擎自动与原引擎隔离，无需额外代码。

## 数据模型

无数据库/Schema 变更。仅新增配置常量 `FIRERED_CTC_MODEL_DIR`（`config.py` 与 `config.example.py` 同步），目录与 `models/` 同级。

## 回滚形态

见 PRD：删除注册项 + 解码分支 + 配置常量 + 模型目录即可；不触碰 AED / 云端 / Whisper 任何路径。提交按逻辑单元拆分：注册表与解码、路由与测试、实测记录与文档同步。

## 协作模式

后端先行（核心价值是识别速度/质量，UI 只是自动消费 overview 列表）。前端无需改代码，但按项目规则在 7001 真实浏览器复验列表与状态展示，不把单测当真实验收。
