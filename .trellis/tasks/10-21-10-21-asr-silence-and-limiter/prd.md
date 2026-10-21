# 云端 ASR 分片与限流治理

## 背景

用户担心"分片把话切一半"影响转录。排查后确认这不是理论风险，而是两个叠加的真实故障。

## 问题（均有实测证据）

1. **静音探测静默全灭**：`detect_silences` 用 `text=True`，中文 Windows 按 cp936 解 ffmpeg 的 UTF-8 stderr（含中文文件名）→ reader 线程 `UnicodeDecodeError` 被吞 → `stderr` 为空 → 0 段静音 → 全程 30s 强制等分硬切。
   - 同一 47min 音频：中文名 0 段静音 / ASCII 副本 169 段
   - 分片：95 片全硬切 vs 149 片（静音切 + 8s 下限）
   - medium 对照：60s 整段 308 字，切 30+30 后 306 字，切点处「就是」被吞
2. **429 风暴**：任务并发 2 × 分片并发 8 = 16 路叠打 MiMo；715 次请求 568 次 429（79%）；重试无抖动无全局协调，QPS 冲 21、限流窗口拖到 45s；60% 分片最终由免费档补录，耗时 14 分钟。

## 方案

- 5 处 ffmpeg/ffprobe 解析显式 `encoding='utf-8', errors='replace'`
- 长音频解析出 0 段静音打可行动 WARNING
- 分片下限 3s → 8s（env `ASR_CHUNK_MIN_SECONDS`）
- `asr_providers` 新增 `rate_limit_qps` / `cooldown_seconds` / `max_retries`（旧库 ALTER 自动补），已有 `concurrency` / `timeout` 接线
- `_ProviderThrottle` provider 单例：令牌桶 + 429 全局冷却 + ±25% 抖动 + `Retry-After` + 跨任务在飞总闸
- 并发改槽位默认（收费 4 / 免费 8），env 仍可覆盖
- 补录串行 → 并发 4，输出仍按原分片索引
- `/api/asr/overview` 返回 `effective` / `throttle` 画像；管理页新增「限流与重试」表单与「并发/限流」列

## 验证

- `test_cloud_asr.py` 108 全绿；后端全量 1440 全绿
- 真实 47min 音频：静音 0 → 169 段，分片 95 → 149 片，硬切占比 100% → 31%
- `/api/asr/overview` TestClient 200：mimo 生效并发 4 / xingchen 8
- eslint + vite build 通过

## 遗留

- 需重启 7001 生效
- 真实 429 场景未在线复现（用单元测试覆盖冷却与阻塞）
