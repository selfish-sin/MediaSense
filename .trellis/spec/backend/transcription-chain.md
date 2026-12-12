# 识别链全链路权威文档（转录/识别引擎体系）

> 2026-09-12 定稿。汇聚 09-11/09-12 三个任务的全部实测结论，是转录链路的单一事实源；
> 改动链路任何环节前先读本文，改完必须同步本文（spec 规则）。
> 2026-09-15 更新：云端 provider 配置改「DB（asr_providers 表）优先 + config.py 兜底」、
> 槽位化 provider 解析、默认引擎用户设置优先（只降不升）、ASR 配置管理 API（§8）与坑点 11-15；
> 本地档改**引擎注册表**（`LOCAL_ENGINES`，本地端点按 `{engine}` 通用化、管理页本地段改引擎列表
> 且收费标识单点在后端）；LLM 解码类本地引擎（Fun-ASR-Nano / Qwen3-ASR）实机横评后**放弃**（§5.1）。
> 2026-09-15 补（付费档污染清理，task `09-15-asr-paid-default-cleanup`）：
> **付费档（槽位 `cloud`=MiMo）只能由用户显式选择触发**——自动路径（抽查）只挑免费槽位、
> `_provider_cfg`/默认引擎/默认 provider 一律去付费化、前端引擎占位值与 `engineTouched` 语义收紧（§2、§7 坑点 16）。
> 实测证据：`archive/2026-09/09-11-asr-chain-quality-fix/compare*`、`archive/2026-09/09-12-cloud-latency-routing/`、`archive/2026-09/09-12-asr-vendor-compare/`。
> 2026-12-02 更新（task `12-02-asr-default-provider`）：默认引擎支持 `engine::provider` 把某家服务商设为长期默认
> （`asr_repo.default_engine_error` 单点校验、`recommended_engine` 失效只降不升）；阶跃 `stepfun`/`stepfun3`
> 按用户要求退役，`RETIRED_PROVIDERS` 扩为四项，管理页下拉改动态列已配置服务商。
> 2026-12-04 更新：云知声 `uasr` 改成 `unisound_async` 请求姿势——官方 `u2-asr` 不支持
> OpenAI chat 兼容音频体，必须走「上传文件 → 建异步任务 → 轮询结果」三步（`extra_json`
> 存官方建任务 JSON；生成字段 `file_id/model/format/sample_rate/channel` 永远覆盖粘贴值）。
> 2026-12-08 更新（task `12-08-local-firered-ctc-fast-engine`）：本地档在 `firered`（AED 质量档）
> 之外新增 `firered_ctc`（v2 CTC 快速档，仅显式选择）；两档共用 VAD/标点/写盘管线，
> 本机实测 1.7–2.1x 加速、文本相似度 0.90/0.92（§3.2、§5.3）。
> 2026-12-13 更新（task `12-13-teleai-largefile-asr-provider`）：新增 `teleai_async` 姿势接入天翼星辰
> `largeFileTrans`（算法 2202034，公网 file_link→提交→动态 resultUrl 拉模式轮询）。真实探活推翻文档两处：
> 提交只有 `requestId`/`resultUrl`（无 `task_id`）、回查只需 Bearer（带 `X-APP-ID` 反 401）。详见 §3.1。

## 0. 一图总览

```
输入四策略（main.process_job → _handle_*_input）
├─ 文本输入  → 无识别链，直接进 AI 阶段
├─ 字幕文件  → 直接当转录产物（无引擎）
├─ 本地媒体  → 转录引擎路由（§2）──────────────┐
└─ URL 输入  → 字幕优先（§1）→ 拿到字幕？ ──是──→ SRT/TXT
                                  └─否→ 转录引擎路由（§2）┘
                                                  │
        SRT + TXT + seg_count（全引擎同契约）←────┘
                    ↓
        下游：分段 → 摘要/翻译/标签/导出（不感知引擎差异）
```

## 1. 字幕优先（仅 URL 输入，downloader.py + main._handle_url_input）

**B站字幕链路 = 单一自研路径 + 单一校验出口（2026-09-21 收敛，勿再引入第三方库到关键路径）**：

```
extract_bilibili_subtitles
├─① 视频信息 _fetch_video_info_http  (wbi/view → view，纯 httpx，共用指纹+限流)
├─② 轨列表   _fetch_subtitles_via_player_v2 (legacy player/v2 → wbi player/v2 → 匿名兜底)
├─③ 选轨     _pick_zh_subtitle (CC优先 · 简体优先 · 剔除 ai_status!=2)
├─④ 取体     _acquire_bilibili_subtitle (下载→覆盖校验→换新链接重试→候选轨回退)
└─⑤ 兜底     _extract_bilibili_subtitles_ytdlp (仅①/②全灭时；**必须吃同一套校验**)
```

- **不使用 `bilibili-api-python`**：它此前被放在①②两个关键位置，**一缺失/一报错就整条链路
  降级到 yt-dlp**（历史：`except ImportError → yt-dlp` 两处悬崖）。其 `get_info()` 等价于
  `x/web-interface/wbi/view`，`get_subtitle()` 等价于 `player/wbi/v2`，均为自研实现已覆盖，
  故移除；`requirements.txt` 里该包已无代码引用（清理见 §7 坑点 19）。
  **禁止**再把"某可选依赖是否安装"作为链路可用性的前置条件。
- 412 风控加固：串行限流 ≥1s / wbi 刷新 / 完整 Chrome UA+buvid / 明确无字幕才跳 yt-dlp；
  **登录态被 412 时匿名兜底重试一次**（实测带 SESSDATA 可能比匿名更严）；
  **412 后主动冷却（进程级冷却窗，连续触发升级为长冷却），不再立刻换接口重试**（见下）。
- 字幕选择单点 `downloader._pick_zh_subtitle`：
  **中文 CC（zh-* 无 ai- 前缀，创作者人工上传永不旧）优先 → 中文 AI（ai-zh）→ 任意 AI
  （外文视频兜底）**，同类内**简体优先**（zh/zh-Hans/zh-CN 排在 zh-TW/zh-Hant 之前），
  绝不把 ai-en/ai-jp 误当中文；**生成中（`ai_status` != 2）的 AI 字幕直接剔除**
  （body 尚未产出，选中只会拿到空/半成品）。拿到字幕**不直接信**，过两道防错位校验：
  ①时长校验（字幕时间跨度 vs 视频时长，明显不符即拒；见下"请求侧取链加固"）；
  ②内容抽查（默认开，`subtitle_check=false` 关）：**只下载开头 90s 片段**
  （`download_video(max_seconds=90)` → `--download-sections`，实测加固姿势 3.3s/6.9MB；
  片段放 `job_dir/_subtitle_check/` 子目录防断点续传误当完整音频复用；片段下载失败自动
  回退整段且日志可见），转写后与字幕头相似度 <0.3 判错位 → 弃字幕转全量转录。
  抽查转写**云端优先（只走免费档）**——provider 走 `cloud_asr.preferred_provider()` 单点
  （**只返回 `cloud_free` 槽位的可用 provider**；免费档不可用返回 None → 直接本地），
  `extract_sample` + `transcribe_file(provider=...)`；失败回退本地 `transcribe_audio_sample`
  （**固定 CPU Whisper base**，采样语言跟随任务转录语言 + 简中提示词防幻觉）。
  **抽查绝不消耗付费额度**：provider 必须显式传（`transcribe_file` 的缺省值已是"免费优先/无免费则报错"，
  不再是 mimo 付费档）。
  片段**不作转录输入与素材**：校验失败时转录由 `_acquire_audio` 重新下载完整音频。
- **请求侧取链加固（2026-09-21，纯请求侧、不依赖音频/抽查）**：字幕"给错/给残"在拿到 body
  之前就可自愈，全部收敛在 `_acquire_bilibili_subtitle`（单一出口，勿在别处再实现一遍）：
  - **候选轨依次尝试**（`_pick_zh_subtitle` 排序后取前 4 条）：首选轨不可用不再直接放弃整条字幕；
  - **换新链接重试** `_refresh_subtitle_urls`：`subtitle_url` 带时效 `auth_key`，过期即 403，
    重试前必须重新请求接口换链接（旧链接只会一直失败），优先用尚未试过的链接；
  - **时间覆盖自校验** `_validate_subtitle_body(body, video_duration, is_ai)`：只用"视频时长 +
    字幕时间轴"两个接口数据判断，**不跑 ASR**。AI 字幕覆盖率下限 `0.75×时长`
    （`BILI_SUBTITLE_MIN_COVERAGE` 可调），CC 保持宽松 `0.5×时长-30s`（创作者可只传片段）；
    超出 `时长+120s` 判非本视频字幕；
  - **"假残缺"判定** `_is_subtitle_body_incomplete`：风控降级会返回"轨道在、body 只有零星几条"
    （同一视频稍后复查能拿到完整内容），命中即重试；密度判断（<1 条/30s）**只对 AI 字幕生效**
    （CC 可以很稀疏，不误杀）；
  - 全部候选与重试都拿不到完整内容时返回 `success=False`（`reason=subtitle_incomplete`）→
    调用方走转录，**宁缺勿错**。
  - **递增退避（2026-09-21 对齐批量实战）**：`_subtitle_retry_delay(attempt)` 纯函数——首次不等待，
    随后 `5s + 3s×(n-2)` 线性递增、单次封顶 30s、叠加 ±25% 抖动；默认
    `_BILI_SUBTITLE_MAX_ATTEMPTS=9`。**勿回退成固定短间隔**：风控是递增惩罚，
    固定间隔只会让惩罚越来越重（业界批量实测：递增退避后 128/128 全成功）。
    参数字段：`BILI_SUBTITLE_MAX_ATTEMPTS` / `BILI_SUBTITLE_RETRY_BASE` / `_RETRY_STEP` /
    `_RETRY_MAX` / `_RETRY_JITTER`；`_subtitle_retry_wait()` 单点可 patch。
  - **降级形态与时间双闸（2026-10-23，勿只留次数上限）**：
    - `_SUBTITLE_DEGRADED_MAX_STREAK`（默认 3）：连续 N 次 body 只有零星几条
      （≤ `_SUBTITLE_DEGRADED_MAX_COUNT`）即判该轨拿不到更多，换候选轨。真机日志
      `9d6c7f9e` 9 次全是"仅 1 条"，跑满 9 次白等 5min40s。
    - `_BILI_SUBTITLE_RETRY_BUDGET`（默认 90s）：单轨从首次尝试起 `time.monotonic()` 累计，
      达预算在下一轮开始前放弃。**412 冷却（20s/120s）不计入次数、只计入时间**——
      次数上限管不住冷却带来的分钟级等待，也管不住并发槽被单任务长期占用。
  - **412 风控冷却（2026-09-21）**：412 不再"立刻换接口再敲一次"，而是记账并进入**进程级共享
    冷却窗**——`note_bili_risk_control()`（在 `_fetch_subtitles_via_player_v2._try` 内，
    HTTP 412 与 body `code=-412` 两种形态都记账）→ 连续 412 达 `BILI_RISK_STREAK_THRESHOLD`
    （默认 5）升级为长冷却（默认 120s，否则 20s）；`_throttle_bili_api` 前置
    `_wait_bili_risk_cooldown()`，所有 B站请求共享该窗口（批量任务因此整体减速而非齐射）。
    任一接口 `code==0` → `note_bili_api_success()` 清零 streak。冷却状态经 `bili_risk_snapshot()`
    透出给用户（"非故障，正在减速重试"）。
- **yt-dlp 兜底必须与主路径同标准（2026-09-21 补齐，此前是最大漏口）**：
  `_extract_bilibili_subtitles_ytdlp(url, output_dir, sio, job_id, video_duration=0.0)`
  此前**只判 `srt 大小≥50 字节`**，选轨靠 `max(mtime)`（多语言同时落盘时等于随机挑，可能挑到
  繁体/外语轨），且**完全绕开**主路径的覆盖校验——"覆盖不到视频一半的旧/残字幕"会被当成功结果
  直接送进分段/总结。现状：
  - 选轨用 `_rank_subtitle_file`（与 `_pick_zh_subtitle` 同一套规则：CC 优先 → 简中优先 → 新文件优先）；
  - 校验用 `_srt_to_entries` / `_parse_srt_time` 解析出 `[{from,to}]` 后喂给
    `_validate_subtitle_body` 与 `_is_subtitle_body_incomplete`（**与主路径同一套判据**）；
  - `video_duration` 由调用方传入（元数据已拿到时）；拿不到元数据（①全灭）时不传 → 只退化到
    非空判断，属已知边界。
  **教训**：同一不变量必须在所有出口生效。加校验时先列全"字幕从哪些出口产出"，再逐个对齐。
- **YouTube**：`extract_youtube_subtitles` 拿平台字幕，逻辑同上（无抽查）。
- **抖音（2026-10-05 接入，游客链路）**：`services/douyin.py` 单点——AI 字幕（cla_info.caption_infos→VTT→SRT，
  zh 优先选轨）游客态**实测常为空**，拿到时与B站同标准过 `verify_subtitle_against_audio` 内容抽查
  （90s 片段走 douyin 直链 ffmpeg 截取，不经 yt-dlp）；拿不到回退转录，宁缺勿错。音频获取走
  `_acquire_audio` 的 douyin 分支（play_addr 直链 httpx 流式下载 mp4，**yt-dlp 的 Douyin extractor
  需浏览器 cookie 且频繁 403，勿再尝试**）。签名 vendor 自 f2（`douyin_abogus.py`，SM3 用
  cryptography），坑点见 CONTEXT.md 当前状态区块。
- 其他平台：直接下载 → 引擎路由。
- **平台字幕缓存（2026-10-11，`ai_cache` 的 `op='subtitle'`）**：字幕**已验证正确**后注入缓存池，
  同一视频重新处理/重试时直接复用，免去重新探测与内容抽查——B站 412/残字幕等平台侧瞬态失败
  不再白白回退一次全量转录（历史痛点：同一播客 B站 交替"这次有字幕 / 这次没字幕"，没字幕那次白跑云端）。
  - 键 = `ai_cache.subtitle_key(规范化视频标识, 语言)` = `make_key('subtitle_v1', id, lang)`，
    **不含音频哈希**：平台字幕路径本就不下载音频，命中时连音频都不用下。
    规范化标识复用 `routers/jobs.py::normalize_url`（`bilibili:BV…` / `youtube:<id>` / `douyin:<id>`），
    B站 b23.tv 短链用 `main._extract_bvid()` 补正（解析结果同时回喂下方 B站分支，不二次 HEAD）。
  - 读写点：`main._handle_url_input` 在三个平台分支**之前**查一次；命中即把 SRT/TXT 写回 `job_dir`、
    `meta.subtitle_check='cached'`、跳过探测与抽查（**不复用 `meta.cache`**——那是 ASR 转录缓存语义）。
  - 写入时机（**未验证一律不写，宁缺勿错**）：B站/抖音 = 内容抽查 `passed`；YouTube = 抓取成功。
    抽查 `unavailable` / 未通过 / 抓取失败 → 不写。
  - 门控：`force_transcribe=true` 不读不写；`bypass_cache=true` 跳过读、成功仍写回；
    `AI_CACHE_ENABLED=0` 整体不介入（行为与改造前一致）。
  - 已知边界：抖音裸短链（`douyin:short:<code>`）与标准链接键不同会 miss（游客态字幕本就常空，影响小）；
    视频被换源后可能长期复用旧字幕，由工作台「忽略缓存」开关兜底。
- **音频获取单点**：`main._acquire_audio`（断点续传复用 → 按 options 下载），成功返回的
  媒体一律登记 `files['audio'/'video']`（素材登记不变量，勿在别处散落登记）。

## 2. 引擎路由（单点：transcriber._transcribe_sync，勿散落）

```
选项流：前端 settingsStore.advancedOptions.transcribe_engine
        （四态槽位 cloud/cloud_free/firered/local；云端可加 `::provider` 直选具体服务商）
  → submit 整包进 options
  → main.resolve_transcribe_engine（取槽位；缺省/非法值走推荐）
    + main.resolve_asr_provider（校验 `::provider`：槽位一致 + 已启用 + 端点密钥齐全）
  → transcriber.transcribe_audio（async 壳：进度队列桥接 + 线程池，无路由逻辑）
  → _transcribe_sync（回退链循环）→ _transcribe_by_engine(asr_provider=...)
```

**provider 配置来源（2026-09-15 起，勿回退成 config 硬编码）**：云端 provider 落
`asr_providers` 表（模型管理页「ASR 模型 → 云端 ASR」可增删改启停），运行时经
`cloud_asr._provider_cfg(key)` 读取——**DB 优先、config.py 兜底**（表为空/未初始化时行为与改造前
完全一致，可平滑回滚）。`engine` 字段是回退链**槽位**（cloud / cloud_free），一个槽位可挂多个
provider，运行时取「该槽位 enabled 且 sort_order 最小」者：单点函数
`cloud_asr.provider_for_engine(engine, language, override)` → `asr_repo.get_provider_for_engine`；
`override`（工作台直选的 `engine::provider`）经 `cloud_asr.resolve_provider_override` 校验通过时优先。
改 provider 配置**无需重启服务**。旧 config.py 里已填的 endpoint/model/api_key 在首次
`init_db()` 时一次性迁入 DB（播种仅发生在表为空时）。

**默认引擎推荐（免费优先）**：`GET /api/asr/status` 的 `recommended_engine`（`routers/asr.py`
单点）——用户在模型管理页显式设置的 `asr_default_engine` 优先（可用性约束下**只降不升**：
设了免费档而它不可用 → 落 local，绝不自动转付费）；未设置则免费档已配置 → `cloud_free`；
否则付费档 → `cloud`；都不可用 → `local`（firered 不参与**自动**推荐，避免默认触发 1.1GB
下载；用户显式设为默认则尊重其选择）。前端 `settingsStore` 只消费推荐值（用户手选不覆盖），
不再自行降级。
**付费档只能显式选择（2026-09-15 立，勿放宽）**：槽位 `cloud`（MiMo，¥0.5/h）**只能由用户在
工作台「转录引擎」里显式选择**触发。所有"缺省/兜底/自动"入口都必须是免费档：

| 入口 | 行为 |
|---|---|
| `options['transcribe_engine']` 缺省/非法 | `main.resolve_transcribe_engine()`（单点）→ `recommended_engine()`（免费优先） |
| `transcriber._transcribe_sync` / `transcribe_audio` 的 `engine` 缺省/未知值 | 落 `cloud_free` 链（`_fallback_chain` 未命中 → `cloud_free` 链，**永不回付费**） |
| `cloud_asr.transcribe_file` / `transcribe_audio_cloud` 的 `provider` 缺省 | `preferred_provider()`（**只挑免费槽位**）；无免费档 → 抛 `CloudASRConfigError`，不静默付费 |
| 前端工作台引擎占位值 | `cloud_free`（不是付费 `cloud`）；`engineTouched` 标记用户手选，之后不再被推荐值覆盖 |

历史教训：抽查此前漏传 `provider` → 落到 `transcribe_file` 旧默认 `'mimo'`（付费档），
**每个 B站 任务静默消耗一次付费额度**，且不落在 jobs.options 里（查库查不出来）。

**引擎显示名**：`transcriber.engine_label()`（唯一事实源；日志/UI/文案勿再复制映射表）。

**回退链（递归降级，每级失败原因经 progress_callback 可见）：**

| 用户选择 | 实际回退链 |
|---|---|
| cloud（默认） | 云端 MiMo（付费主力）→ 云端 XingChen（免费档）→ firered（仅模型就绪时）→ Whisper |
| cloud_free | 云端 XingChen Ultra（免费档，简单视频）→ firered → Whisper |
| firered | FireRedASR → Whisper |
| local | Whisper（无回退） |

- **云端内部先重试再降级（2026-11-03）**：`cloud`/`cloud_free` 这一级失败**不等于**立刻降级，
  它内部还有「段级重试」——同一 provider 冷却后整段再来一轮（默认 1 次），仍失败才进补录/回退。
  详见 §3.1 的「段级重试」。这条是为了修「云端一次抖动就整条转本地 Whisper」的旧行为。

- **成本不变量**：付费档失败只往更便宜的方向降（MiMo→免费 XingChen→本地）；反向不成立——
  用户选免费档失败绝不转付费引擎（`test_cloud_free_never_falls_back_to_paid` 锁定）。

- 取消（`TranscriptionCancelledError`）在任何一环直接上抛，不回退。
- 链尾 Whisper 失败无路可退，上抛给 job。
- **firered 作兜底绝不触发模型下载**（下载只发生在用户显式选 firered 且模型缺失）。
- `local` 永远=Whisper，语义不可改（历史 job options 已存该值）。
- 引擎标签显示：`_ENGINE_LABELS`（云端 MiMo/云端 XingChen（免费）/本地 FireRedASR/本地 Whisper）。

## 3. 各引擎内部

### 3.1 云端双 provider（cloud_asr.py，2026-09-12 起共存）

公共管线：ffmpeg silencedetect（-35dB，静音≥0.5s，静音间隔<8s 不切，无静音 30s 强制等分）
→ 并发 `_effective_concurrency(provider)`（provider.concurrency → env → **槽位默认：收费 4 / 免费 8**，
钳制 1~16）→ 单片 `transcribe_file(path, provider=...)`（provider 级 timeout/重试次数，
401/402/403/404 为 ConfigError 立即抛——402 是计费类错误（余额不足），重试永远不可能成功；
400 归重试——可能是单片内容问题，耗尽后跳过交本地补录）
→ 写盘前 `split_sentences`+`distribute_times` 句级化（纯本地后处理：句末标点切句、
短句累积≥4 字、超 40 字强制断、字数比例分配时长）。
- **分片粒度 2026-10-21 调整**：下限 3s→8s。静音探测修好之后，3s 下限会把正常换气切成
  3~5s 碎片，请求数暴涨反而更容易撞限流。47min 实测：185 片(3s) → 149 片(8s)，片均 19.5s。
- **provider 级限流（2026-10-21）**：同一 provider 的所有分片共享一个 `_ProviderThrottle`
  （`_throttle(provider)` 单例）——令牌桶 `rate_limit_qps`（0=不限速）+ 429 全局冷却
  `cooldown_seconds`（默认 20s）+ **跨任务在飞总闸 `max_in_flight`（取自有效并发）**。
  **重试同样要取令牌**；退避带 ±25% 抖动并优先读 `Retry-After`。
  这是为了压住"16 片同一秒一起重试"的同步风暴（实测 568/715 次请求全撞 429）。
  ★ 只限单任务线程池没用：两个云端任务各 4 路 = 8 路在飞，所以闸门必须在 provider 单例上。
- **段级重试（2026-11-03，`transcribe_audio_cloud` 的轮次循环）**：单片 3 次重试之外，
  还有一层「同一 provider 整段再来一轮」，这是「云端失败别直接转本地」的落点。
  - **重试区间判定 `_should_retry_round`（纯函数）**：必须同时满足①还有重试额度
    （`ASR_CLOUD_ROUNDS` 默认 1，即初次之外再试 1 轮）；②失败片数 ≥ 总片数 ×
    `ASR_CLOUD_ROUND_MIN_FAIL_RATIO`（默认 0.5，零星失败交补录更快）；
    ③失败类型**全部**属于 provider 级瞬时故障（network / rate_limit / server / aborted）。
    **混入 `empty`（200 空文本）或 `bad_audio`（400）就不重试**——那是内容/模型输出问题，
    换个时间点重跑还是同样结果。
  - **冷却 + 探活**：重跑前先等 `ASR_CLOUD_ROUND_COOLDOWN`（默认 8s）让瞬时故障窗口过去，
    再用**最短的一片**单次试探（`_probe_one`，`max_retries=1`）。探活失败 → 不铺开第二轮，
    直接交补录；成功 → 收下这片并只重跑其余失败片（已成功的片不重跑）。
  - **熔断 `abort_event`（提速关键）**：同一轮里连续 `max(ASR_CLOUD_BREAK_STREAK, 并发数)`
    片失败且**一片未成功** → 判定 provider 级故障，置位本轮闸门；排队片被 worker 取出后
    在 `transcribe_file` 入口立即以 `kind='aborted'` 退出，**不发任何网络请求**。
    ⚠ 熔断时**不能**调 `executor.shutdown(cancel_futures=True)`：在 `as_completed` 迭代中
    取消队列里的 future 会让主线程永远等下去（2026-11-03 实测挂死），置位闸门是零等待的
    等价手段。超时型故障（每片 180s × 3 次）下这一步能从数小时压到几十秒。
  - **必须转本地（不重试）的条件**：①`CloudASRConfigError`（401/402/403/404，配置/计费类，
    重试永不可能成功）立即上抛；②用户取消立即上抛；③段级重试额度用尽仍全灭；
    ④部分失败永远不转本地（只补录）。
- 失败语义：单片失败 → **先段级重试**（见上）→ 仍失败再 **分片级本地补录**（§4）；
  所有轮次都失败且补录无收获 → 抛 `CloudASRUnavailableError`（带 `kind`）走回退链。
- 结束打**延迟画像日志**（带 provider 标签，min/中位/p90/max）——诊断"云端变慢"先看这行。
  429/冷却状态可经 `/api/asr/overview` 的 `effective` + `throttle` 字段实时查看。

| provider | 引擎值 | API 姿势 | 计费 | 实测 |
|---|---|---|---|---|
| mimo（默认） | cloud | chat/completions + base64 input_audio（**禁带 text**） | ¥0.5/h | 10min 素材 9.4s，术语最准 |
| xingchen | cloud_free | OpenAI multipart /audio/transcriptions（同旧 SenseVoice 接口） | **限时免费** | 单片 1.7~4.7s 稳定无抖动，原生标点 |
| groq（2026-11-15） | cloud_free | OpenAI multipart | **免费**：2000 次/天、2h 音频/小时、8h/天、单文件 ≤25MB | 实测 30s 音频 2~3.4s；中文差（重复循环、核磁→贺赐/核词），只作英文首选 |
| cloudflare（2026-11-15） | cloud_free | `cloudflare`：JSON + base64（模型名拼在端点路径） | **免费**：1 万 neurons/天 ≈ 3.5h | 未实测（缺 Key）；whisper-large-v3-turbo |
| stepfun（2026-11-17） | cloud | OpenAI multipart（**`response_format` 必填**，且不接受 `language`） | ¥0.15~0.45/h（stepaudio-2.5-asr） | 真机 60s：2.0s / 314 字，标点与术语明显好于 XingChen |
| stepfun3（2026-11-17） | cloud | `stepfun_sse`：JSON + base64 → SSE 事件流 | **限免至 2026-11-23 11:59**，之后 ¥7.50/h（stepaudio-3-asr-max） | 真机 60s：1.7s / 317 字，术语用字最准（彩超大夫 / 采两张图），保留口语不重写 |
| uasr（云知声，2026-12-04） | cloud | `unisound_async`：`POST files/upload`（`purpose=a2t_async_input`）→ `POST audio/asr/tasks` → `GET audio/asr/tasks/{id}` 轮询 `Success` | 按量计费 | 本机真调用 2s MP3：三步全 200；空音频无识别文本属正常 |
| teleai（天翼星辰，2026-12-13） | cloud（显式选择） | `teleai_async`：本地分片复制到 `serve_dir/<uuid>.mp3` → 公网 `file_link` 提交 `largeFileTrans` → 用响应 `resultUrl` 拉模式轮询 → 拼 `result.sentences[].texts` | 用户套餐（25h/5QPS） | 真实探活：官方示例音频返回「北京的天气。」；文档两处错误见下 |

- 旧 SenseVoiceSmall 已退役（同基建单片 46~83s 排队抖动，服务端问题无参数解）。
- **gitee（模力方舟）已退役并清库（2026-11-17）**：该账号所有 ASR 模型返回 400「无可用代金券」，
  免费额度未生效；`asr_repo.RETIRED_PROVIDERS` + `purge_retired_providers()`（init_db 调用）
  连行一起删掉，否则它会一直出现在管理页里被误选。
- provider 配置键：mimo=`ASR_CLOUD_*`；xingchen=`ASR_FREE_*`；groq/cloudflare =
  `ASR_GROQ_*` / `ASR_CF_*`；阶跃 = `ASR_STEPFUN_*` / `ASR_STEPFUN3_*`（config.example.py 有模板；
  现仅作 DB 缺行时的兜底与首次播种初始值）。**加一家免费服务商只改 `_FREE_PROVIDER_SPECS`
  + `BUILTIN_PROVIDERS` 两个声明表。**
- **新 provider 的 sort_order 必须排在现网默认 xingchen（20）之后**（现为 30/40/50）：
  槽位只跑「enabled 且 sort_order 最小」者，未填 Key 的新行若排第一，`recommended_engine()`
  会因 `cloud_asr_configured` 为假而把免费档判成不可用 → 整体降级本地。
- **升级路径**：`asr_repo.ensure_builtin_providers()` 在每次 `init_db()` 按 key 补齐**缺失**的
  内置 provider（幂等、绝不覆盖已有行）——`seed_builtin_providers()` 只在表空时播种，
  老库否则永远看不到新增服务商。
- **免费档限流初值**：播种时按各家公开配额预置（groq `rate_limit_qps=0.3`/`concurrency=2`，
  cloudflare `concurrency=4`）——槽位默认 8 路并发会把免费额度一次打爆。
- **语种提示 `language`（2026-11-15）**：`transcribe_file(..., language='zh')` 经 cfg 副本
  下传到请求体（multipart 的 `language` 表单字段 / cloudflare 的 JSON 字段）。云端分片只有
  8~30s，不带语言时 Whisper 系会在短片段上误判语种（中文听成粤语/日语、繁简混出）。
  只对 multipart / cloudflare 生效——chat 姿势的 mimo 网关对额外字段敏感，不传。
- **显式英文自动切 Groq（2026-11-15，用户要求）**：`_LANG_PREFERRED_PROVIDERS = {'en': ('groq',)}`，
  `provider_for_engine(engine, language)` / `preferred_provider(language)` 只在 `cloud_free` 槽位按
  语种改道，且被点名的 provider 必须**启用 + 已配置**，否则回退 sort_order（缺 Key 不能让整链没 provider）。
  依据：中文口语/专业词 Whisper 系显著更差（核磁→贺赐/核词、彩超→菜炒/采钞，还出现整句重复循环），
  英文/多语种反过来。实测 `language=None|zh → xingchen`、`en|en-US → groq`。
- **XingChenGSR-V1.0 不接（2026-11-15 实测）**：GSR 是「生成式」识别，会改写并**编造内容**——
  同一段 60s 录音：ASR-V3.2-Ultra 逐字 277 字（保留口误重复），GSR 只有 215 字且凭空多出
  「因为我带了核磁共振设备来」（原文根本没这句），并把「核磁」统一改写为「核磁共振」。
  结论：逐字转写只用 **XingChenASR-V3.2-Ultra**；GSR 仅适合"要可读稿、能接受改写"的场景。
- 400 归重试不判配置错：可能是单片内容问题，重试耗尽 → 跳过 → 本地补录，不能拖垮整体。
  **例外（2026-11-15）**：400 且响应体命中额度/计费关键词（代金券/余额/欠费/quota/credit…）
  → 立即抛 ConfigError 不重试。真实案例：模力方舟无免费额度时返回
  `{"error":{"code":"400","message":"无可用代金券…"}}`，否则每片白跑 2 轮退避 + 补录。
- **响应解析按请求姿势分支**：`_extract_asr_text(api, payload)`——`multipart` 取 `{'text': ...}`，
  `chat` 取 `choices[0].message.content`（空数组/None 必须防越界），`unisound_async` 取三步链路
  合成的 `{'text': ...}`（多片结果按 `results[].text` 顺序拼接）。**不要改回按 provider 名分支**，
  否则自定义 provider 会解析错响应取到空文本。
- **云知声 `unisound_async`（2026-12-04）**：端点填**服务根地址** `https://maas-api.unisound.com/v1`
  （程序自己拼 `files/upload` 与 `audio/asr/tasks`，填完整 tasks URL 会再拼出死路径）；鉴权
  `Authorization: Bearer <key>`。`extra_json` 是建任务请求体片段（`enable_itn`/`hotwords`/`context`/
  说话人等），粘贴示例里的 `file_id/model/format/sample_rate/channel` 必须被本次上传与配置覆盖，
  非法 JSON 在任何网络请求之前抛 `CloudASRConfigError`。轮询 `Waiting/Processing` 每秒一次，
  时间预算就是单片 `timeout`；`Success` 合成 200、`Failed` 合成 500 交现有重试/降级管线处理。
- **天翼星辰 `teleai_async`（2026-12-13）**：端点填文档给出的完整提交地址 `https://api-maas.teleai.com.cn/aipaas/voice/v1/tts/largeFileTrans`
  鉴权 `Authorization: Bearer <key>`（提交端点即文档原值，实测可用）。
  该接口**只收公网可下载的文件 URL、无上传接口**——`extra_json` 必填 `file_link_base`（公网基址）
  + `serve_dir`（本机被该基址托管的目录，如本机 `http.server` + cloudflared 隧道）；程序把分片复制成
  `serve_dir/<uuid>.mp3` 提交其公网 URL，`finally` 删副本。可选透传 `hotwords/enable_itn/enable_s2t/enable_sd/...`，
  生成字段 `req_id/file_link/enable_callback/return_mode` 强制覆盖粘贴值。
  **两处反文档坑（真实探活，勿按文档改回去）**：①提交响应**没有** `task_id`，只有 `requestId`（=req_id）
  与 `resultUrl`；`resultUrl` 在另一域名 `openapi.teleagi.cn`，**必须动态取**，不能硬编码文档的
  `/aipaas/lm/v1/asyncResult/query`（旧网关）；②回查**只带 Bearer**，文档要求的 `X-APP-ID`+签名带上反而 401。
  成功体 `result.sentences[].texts` 拼成文本；`code` 可能是字符串（提交 `"10000"`）或 int（回查 `10000`），
  `_teleai_code()` 统一。`992008`（结果未生成/过期）、`10801`（处理中）按未就绪轮询到 `timeout`。
  provider 走管理页新建（不自动播种），Key 由用户在管理页填，不入库到仓库。
  **多账号轮询（2026-12-13）**：`api_key` 可按逗号/分号/换行/空白分隔填多个 key，
  `_teleai_pick_key()` 用进程级计数器 + 锁按**任务**轮询取一个（单 key 行为不变），
  同一任务提交与回查共用该 key；不做逐 key 分桶、不做失效切换（保持简单）。两个 5 QPS 账号
  则把管理页 `rate_limit_qps` 填 10（provider 级令牌桶统一控总速率，轮询使两 key 均摊）。

### 3.2 本地引擎注册表 + FireRedASR（AED/CTC，local_asr.py，sherpa-onnx int8/CPU，不依赖 torch）

**注册表是本地引擎的单一事实源**（`local_asr.LOCAL_ENGINES`）：每个引擎一条声明
（key / 显示名 / 语言 / 说明 / 文件明细 `parts` / 可删路径 `removable` / 下载包 `archives` /
体积提示 / `fee`），**就绪判定、文件明细、磁盘占用、后台下载（含取消与进度）、删除、
引擎级互斥锁全部按 key 自动生效**——加引擎只改注册表 + 写一个 `transcribe_audio_<key>()`，
通用 API 与管理页零改动。当前注册 **`firered`（AED 质量档）** 与 **`firered_ctc`（v2 CTC 快速档）**
（Whisper 不在此表：它是独立模型族，四档明细见 §3.3，链尾语义不可改）。

- 生命周期：`engine_ready/engine_status/list_engines_status/engine_busy` +
  `start_engine_download/cancel_model_download/remove_engine`；`_ensure_engine_ready(key)`
  在用户显式选择该引擎且模型缺失时按需下载（**兜底链绝不触发下载**）。
- 分发入口 `transcribe_audio_local(engine, ...)`：transcriber 只调这一个；未知 key 抛 KeyError。
- 两档共用 `_transcribe_firered_common()` 管线（VAD → 段间并行解码 → `_clean_asr_text` →
  CT-Transformer 标点 → 句级写盘），只差 recognizer 工厂与引擎锁：AED 用
  `from_fire_red_asr(encoder, decoder, tokens)`，CTC 用 `from_fire_red_asr_ctc(model, tokens)`。
  `transcribe_chunk_text()`（云端分片补录）**仍只走 AED**，不扩大补录面。
- **CTC 的 `removable` 只含自己的模型目录**：标点/VAD 与 AED 共用，删快速档不能连坐质量档；
  反过来删 AED 后 CTC 会显示缺件，点下载可补齐（共享件不重复下载）。
- 实测横评（2026-09-15，见 §5 与 task `09-15-local-asr-engine-registry` 报告）：通义
  **Fun-ASR-Nano**（800M）与 **Qwen3-ASR**（ONNX）两条 LLM 解码路线**已放弃**——
  同一段 90s 中文素材上 RTF 0.5~1.0（FireRed 0.27，慢 2~4 倍）且出现成段重复循环幻觉、
  中英混出、原生标点不稳；调短 VAD 段上限、显式 `language=zh` 均未消除，故**不再引入
  LLM 自回归解码类本地引擎**。本地档 = FireRed AED（质量）+ FireRed CTC（快速）+ Whisper（兜底）。

FireRedASR2-AED 内部管线：文件级校验（三件套+标点+VAD）→ 缺失则按需下载（GitHub release，
`follow_redirects=True`，tar `filter='data'`；手动放置 `models/` 兜底）→ **引擎级锁串行**
（峰值 1.7GB×并发 2 会翻倍）→ ffmpeg 16k 单声道 wav → silero VAD 分段（**必须 512/块喂
accept_waveform**，整段喂只报尾部；段首尾 +0.15s padding 防吞字）→ **段间并行解码**
（threads=3 + 6 workers，RTF 0.40→0.21，env `FIRERED_NUM_THREADS`/`FIRERED_DECODE_WORKERS`；
线程数抬高反而劣化）→ 标点模型恢复（主线程串行 0.01s/段）→ 复用云端口径句级化写盘。
- 进度：0~8 模型下载 / 8~9 加载+VAD / 10~99 识别 / 99~100 完成。
- 仅中/英；language 非 zh/en 仅记录。不支持说话人分离。
- **silero VAD 不认 `max_speech_duration`（2026-11-15 实测纠正）**：设 5s 仍切出 21.4s 段、
  设 20s 切出 32.4s 段。连续语音（念稿/讲课无停顿）会切出几十秒级长段 → ①撑爆 30s 环形缓冲，
  日志每 30s 一条 `circular-buffer Overflow ... capacity 480000`（C++ 自动扩容+整段拷贝，
  「No data loss」但纯开销）②单次 decode 变长。处置：缓冲改 `_VAD_BUFFER_SECONDS=120`，
  段长上限由 `_split_long_ranges()` 自己切——在目标切点 ±0.4s 内按 20ms 帧 RMS 选谷下刀，
  全程等响度时退回目标点；**无重叠**（重叠会让段首尾重复同一两个字）。
- **`<sil>` 类特殊 token 必须清**：真实录音段首实际输出 `< sil >。`（tokens.txt 里是 `<sil>`，
  BPE 解码拆成 `<` `sil` `>`，正则要容忍内部空白）。清理点 `_clean_asr_text()` **在标点之前**，
  且清完只剩标点时返回空串——否则下游 `split_sentences` 会写出一条只有「。」的字幕。
  白名单外尖括号（数学/代码口述）不得误删。
- 模型路径常量在 `config.example.py`（真机放 gitignored `config.py`），目录与 Whisper 同级 `models/`。

### 3.3 本地 Whisper（transcriber.py，末位兜底，永远保留）

`_resolve_device`（auto 探测 CUDA 缺 DLL 回退 CPU / 显式 cuda / 显式 cpu）→ ≤20min 单次
`_transcribe_sync_single`；>20min `_transcribe_chunked` 300s/片（模型 LRU 缓存上限 2，
`(path,device,compute_type)` 键）。CUDA 推理期缺 DLL 自动降级 CPU 重跑（faster-whisper
惰性编码，物化 `list(segs)` 必须留在 try 内）。tiny+B站自动升 base。

**分片检查点（2026-10-07 断点恢复）**：每片识别完成立即写
`{stem}_chunkNNN.transcript.json`（offset+segments dict），原片 WAV 才删；
失败/取消后重试逐片复用（进度条显示「♻ 复用已完成分片」），只重跑缺失片。
校验：offset 与本次切分差 >0.5s 或 JSON 残缺按未命中；`bypass_cache=true` 不读
（忽略缓存=全新识别语义优先）但照常写；合并 SRT/TXT 落盘后清理全部检查点
（按文件名前缀过滤，glob 会把标题里的 `[` 当字符类）。
`_split_audio_chunks` 复用上次遗留的有效 WAV 免重切——**必须 ffprobe 校验时长
与预期片长一致（±2s）才复用**（崩溃写一半的截断 WAV 同样 size>0，复用会让该片
推理必炸）。`bypass_cache` 参数沿
`transcribe_audio → _transcribe_sync → _transcribe_by_engine → _transcribe_chunked`
串接。segments 统一为 `{'start','end','text'}` dict（检查点可序列化 + 两路径同形态）。
**配套（main._acquire_audio）**：断点续传扫描跳过 `*_chunkNNN.wav`——遗留分片
mtime 比原始音频新，误捡 = 只转录 5 分钟且检查点恢复链失效。

### 3.4 备选未接入（已实测打通，报告见 09-12-asr-vendor-compare）

- **百炼 qwen-audio-3.0-asr-flash**：DashScope 原生协议
  `POST .../api/v1/services/aigc/multimodal-generation/generation` + 头 `X-DashScope-SSE: disable`，
  `parameters.format` 必填；`output.sentence` 带**词级时间戳**（未来真·句级时间轴升级路径）；
  c8 即 429 限流必须退避重试；¥0.79/h；10min 素材 33s。接入需新增 provider（api='dashscope'）。
- XingChen 系其他模型（V3.2 普通版/Diarize 说话人分离版）同为 SiliconFlow multipart 接口，
  接入只需改 `ASR_FREE_MODEL` 或加 provider 配置，零代码。
- **阶跃星辰（2026-11-17 已接入，取代上面「未接入」的旧结论）**：两点实测纠正——
  ① `stepaudio-3-asr-max` **不在** `/v1/audio/transcriptions` 的模型列表里（那儿只列
  `stepaudio-2.5-asr` / `step-asr`），3 Max 只能走 `/v1/audio/asr/sse`（JSON+base64，事件流，
  `transcript.text.done.text` 取全文，无则拼 `delta`）；② 限免窗口官方已延长到
  **2026-11-23 11:59:59**（不是 11-17），到期后 3 Max ¥7.50/h、2.5-asr ¥0.15~0.45/h。
  transcriptions 端点的 `response_format` 是必填项，且参数表里没有 `language`——用
  `_PROVIDER_EXTRA_FORM` / `_PROVIDER_NO_LANGUAGE` 两张表按 provider 控制，别全局加字段。

## 4. 分片级备用引擎补录（cloud_asr._rescue_failed_chunks，09-12 升级）

云端单片失败不再留空洞：失败片**在分片文件清理前**递归补录——
XingChen（`transcribe_file(provider='xingchen')`，**免费云端先行**：主 provider 被 429 限流时
换一家成功率最高；主 provider 就是 xingchen 时跳过此级，不拿同一家限流接口重试）
→ firered（`transcribe_chunk_text`，模型就绪才参与，不触发下载）→ Whisper base
（`transcribe_audio_sample` 固定 CPU，中文带简中提示词，与字幕抽查同路径）→ 都失败才留空
（日志可见）。**补录已并发化（2026-10-21，上限 4）**：原串行 for 循环补 100 片要 3~5 分钟；
并发完成顺序不影响输出——仍按原分片索引（音频时间序）组装。
补录文本按原时间轴并入结果并句级化；全失败但补录有收获则不再抛 Unavailable。
完成文案透出实际用到的引擎，如 `N 片由备用引擎（XingChen（免费））补录`；
部分失败告警**只列真正未恢复的区间**（09-12 前误列全部失败段，已修）。

## 5. 引擎横评结论（同素材 BV1bH4y1r75q 前 10 分钟，88 片 c8）

| | mimo-v2.5-asr | qwen-asr-flash | SenseVoice | FireRedASR |
|---|---|---|---|---|
| 总耗时 | **9.4s** | 33.0s | 848.4s | 168.8s |
| 幻觉 | 0 | 0 | **8 处假名** | 0 |
| 术语（内关/太冲/扎） | **全对** | 全对 | 全错 | 错一 |
| 单价 | **¥0.5/h** | ¥0.79/h | ~免费 | ¥0 |

**SenseVoice 已退役**（慢 90 倍+唯一幻觉）；mimo 为付费主力，XingChen Ultra（限时免费）为免费档；
FireRedASR 免费离线保留。XingChen 未参与 10min 全量横评（单片实测 1.7s 稳定、TTS 样本质量与 mimo 同档）。

### 5.1 本地 LLM 解码类引擎：实测后放弃（2026-09-15）

曾评估并接入两条 sherpa-onnx LLM 路线（同素材：齐泽克中配 90s 16k 单声道，CPU）：

| | 段数 | 转换耗时/RTF | 文本字数 | 质量 |
|---|---|---|---|---|
| FireRedASR2-AED int8 | 18 | **18s / 0.27** | 686 | 标点自然、无幻觉 |
| Fun-ASR-Nano-2512 int8（800M） | 68~130 | 36~82s / 0.5~1.0 | 3265~6444 | **成段重复循环幻觉**（"those are the ones that are…"）、中英混出、人名听成英文串 |

- 已试无效的修法：VAD 段上限 20s→12s（更碎片化、反而更慢）、显式 `language=zh`、
  `max_total_len/max_new_tokens` 放大、tokenizer 传目录（这条是**真 bug**，修了才跑起来）。
- **结论：本地档不再引入 LLM 自回归解码引擎**（CPU 上既慢又不可靠）；模型目录与相关代码已删除，
  只保留注册表基础设施（加引擎仍是"一条声明 + 一个解码函数"）。若将来换 GPU 重试，
  先按本表口径复测再决定。

### 5.2 中医术语素材横评（2026-09-15，免费档 vs 本地；付费档欠费未参与）

素材：BV1Av4y1A796 p41《中药学·柴胡》前 90s（术语密集）；基准 = B站字幕头 231 字。

| 引擎 | 耗时 | 字数 | 相似度 | 术语表现 |
|---|---|---|---|---|
| 云端 XingChen（免费，现默认） | **10.3s** | 203 | 0.837 | 辛凉解表药/伞形科 对；「狭叶柴胡」→夏叶柴胡（同音错） |
| 本地 FireRedASR2-AED | 44.2s | **255** | **0.932** | 术语几乎全对、文本最完整（比 B站字幕还准：字幕把「饮片」写成「影片」） |
| Whisper base（本地，链尾兜底默认档） | 20.0s | 223 | 0.713 | 柴胡→柴糊、辛凉解表药→新两节表药、伞形科→散心克植物 |
| Whisper medium（本地，已下载未默认使用） | 37.4s | 241 | 0.866 | 伞形科→陕西科植物、辛凉→心良节 |

结论：**质量最高的是本地 FireRed（免费离线，慢 4 倍）**，免费云端 XingChen 是速度/性价比最优；
Whisper **base 是链路里最弱一环**（`asr_whisper_model` 未设置时即是它）——术语密集素材不建议走 base。
付费 MiMo 未参与（账户欠费 402，不可用），故此表不构成"要不要充值"的证据。

### 5.3 FireRed AED vs CTC 本机实测（2026-12-08）

同素材、同管线（RTX 3060 Laptop 6GB / 16 核 CPU / sherpa-onnx 1.13.8 / ORT CPU），音频取模型包自带
`test_wavs` 拼接，临时目录用完即删。完整数据见 task `12-08-local-firered-ctc-fast-engine` 的
`research/ab-results.md`。

| 素材 | 引擎 | 墙钟 | RTF | 段数 | 字数 |
|---|---|---:|---:|---:|---:|
| 36.66s | AED | 12.30s | 0.335 | 9 | 181 |
| 36.66s | CTC | 6.00s | 0.164 | 9 | 173 |
| 60.32s | AED | 11.86s | 0.197 | 18 | 294 |
| 60.32s | CTC | 6.88s | 0.114 | 18 | 258 |

- 本机全管线加速 **2.05x / 1.72x**（不是官方样例的 3x，勿对外说 3 倍）；模型加载 AED 5.3s / CTC 2.4s。
- 文本相似度 0.904 / 0.924（`SequenceMatcher` 必须 `autojunk=False`，重复素材默认会把高频字当垃圾，
  把 0.924 误算成 0.188）；差异是字符级误识（`MONDAY→M`、`礼拜二→礼八二`、`THE DAY→THEDAY`），
  段数一致、无循环幻觉、无 0 秒段、无明显吞字。
- 取舍：CTC 只做**显式选择的快速档**，AED 仍是质量档与默认本地引擎，CTC 不进云端自动回退链。

## 6. 参数与环境变量速查

| 变量/常量 | 默认 | 说明 |
|---|---|---|
| `asr_providers.concurrency`（DB） | NULL | 每 provider 并发；NULL/0 → env → 槽位默认（收费 4 / 免费 8），钳制 1~16 |
| `asr_providers.timeout`（DB） | NULL | 每 provider 单次超时；NULL → env → 180s |
| `asr_providers.rate_limit_qps`（DB） | NULL | 令牌桶 QPS（所有分片共享）；NULL/0 = 不限速，只受并发数约束 |
| `asr_providers.cooldown_seconds`（DB） | NULL | 收到 429 后全局暂停秒数；NULL = 20s |
| `asr_providers.max_retries`（DB） | NULL | 单片重试次数；NULL = 3 |
| `ASR_CLOUD_ROUNDS`（env） | 1 | 段级重试轮数（初次之外）；0 = 关闭，行为回到 2026-11-03 前（全灭直接转本地） |
| `ASR_CLOUD_ROUND_COOLDOWN`（env） | 8s | 段级重试前的冷却窗（等瞬时故障过去） |
| `ASR_CLOUD_ROUND_MIN_FAIL_RATIO`（env） | 0.5 | 失败片占比达该值才值得整段重试，零星失败直接交补录 |
| `ASR_CLOUD_BREAK_STREAK`（env） | 4（实际取 max(该值, 并发数)） | 同轮连续失败多少片即熔断，撤下剩余排队片 |
| `ASR_CHUNK_EXPORT_WORKERS`（env） | 4 | **分片导出 + 时长探测的并发**（2026-11-03）；1 = 旧的逐片串行。实测 25min/80 片：串行 9.0s → 4 路 2.8s（3.2×），导出后仍返回逐片实测时长 |
| `ASR_CLOUD_CONCURRENCY`（env） | 无 | 显式运维覆盖，优先于槽位默认；config.py 里的全局值只对无槽位调用生效 |
| `ASR_CLOUD_TIMEOUT`（env） | 180s | 兜底超时 |
| `FIRERED_NUM_THREADS` / `FIRERED_DECODE_WORKERS` | 3 / 6 | 本地识别线程/并行度（扫参甜点勿动） |
| `BILI_API_MIN_INTERVAL` | 1s | B站接口限流间隔 |
| `BILI_RISK_COOLDOWN` | 20s | 单次 412 后的冷却窗 |
| `BILI_RISK_LONG_COOLDOWN` | 120s | 连续 412 达阈值后的长冷却窗 |
| `BILI_RISK_STREAK_THRESHOLD` | 5 | 连续 412 几次后升级为长冷却 |
| `BILI_SUBTITLE_MAX_ATTEMPTS` | 9 | 单轨字幕重试次数上限（受下方预算与连续降级提前收敛） |
| `BILI_SUBTITLE_URL_RETRY` | 2 | **轨在但 `subtitle_url` 为空**时的重取次数（2026-11-01；见坑点 7.7） |
| `BILI_SUBTITLE_URL_RETRY_DELAY` | 2s | 上述重取前的最小间隔（真正的等待由 412 冷却负责） |
| `BILI_BUVID_FINGER_API` | 1 | 是否向官方 `finger/spi` 申领真 buvid3/b4；0 = 直接用随机指纹（测试期 conftest 关） |
| `BATCH_CONCURRENCY` | 2（1~4） | 批量 URL 编排内并发；**1 = 旧的严格串行**（`routers/jobs_batch._batch_concurrency`） |
| `AI_BATCH_CONCURRENCY` | 2（1~4） | 分批总结/分块校正的 AI 并发；**1 = 旧的串行**（`ai_processor.ai_batch_concurrency`） |
| `BILI_SUBTITLE_RETRY_BUDGET` | 90s | 单轨重试累计耗时上限（时间闸；412 冷却等待计入） |
| `BILI_SUBTITLE_DEGRADED_MAX_STREAK` | 3 | 连续几次"仅零星几条"即弃轨换候选 |
| `BILI_SUBTITLE_RETRY_BASE` | 5s | 递增退避首步（attempt=2 的基准） |
| `BILI_SUBTITLE_RETRY_STEP` | 3s | 每多一次尝试的递增步长 |
| `BILI_SUBTITLE_RETRY_MAX` | 30s | 单次退避封顶 |
| `BILI_SUBTITLE_RETRY_JITTER` | 0.25 | 退避抖动比例（±25%） |
| `subtitle_check`（options） | true | B站字幕内容抽查开关 |
| `force_transcribe`（options） | false | 跳过B站字幕直接转录 |
| `download_video(max_seconds)` | 无 | 只取开头 N 秒片段（抽查用 90s；失败自动回退完整下载） |
| `transcribe_language`（options） | 'zh' | 云端忽略但影响本地兜底与字幕抽查 |
| `asr_default_engine`（app_settings） | 空 | 用户设置的默认转录引擎（空=按免费优先自动推荐）；可写 `engine::provider` 指定某家服务商长期为默认。写入时校验 provider 存在/槽位一致/启用/端点密钥齐全；读取只校验形状（失效仍保留，由 `recommended_engine()` 显示降级）。可用性不足时只降不升，绝不换同槽位别家 |
| `transcribe_engine`（options） | 无 | 任务级引擎；**缺省/非法值 → 推荐引擎（免费优先），绝不落付费档**（`main.resolve_transcribe_engine` 单点）。可带 `::provider` 直选服务商（`main.resolve_asr_provider` 校验，槽位不符/未配置则回落槽位首选） |
| `provider`（云端调用） | 无 | **缺省 → 只挑免费槽位**；无免费档即抛 ConfigError（付费档必须显式传入） |
| `asr_whisper_model`（app_settings） | base | 默认 Whisper 档位（模型管理页可改；未设置回退 config.DEFAULT_WHISPER_MODEL） |
| `asr_whisper_device`（app_settings） | auto | 转录设备（auto/cuda/cpu；任务 options 仍可逐任务覆盖） |

## 7. 坑点汇总（有解法的才记，全链路适用）

### 7.0 不可信媒体的原子落盘与有效性闸门（2026-10-13 修复，勿回退）

抖音直链下载曾**直接往最终 `{base}.mp4` 写**，中途断流后磁盘上留下一个几 MB 的
**截断 mp4**。而 `main.py::_acquire_audio` 的断点续传扫描只按「后缀在白名单 +
`size > 1000`」挑文件，`.mp4` 正在白名单里且截断文件 mtime 最新 → 被当「已有完整
音频」跳过下载 → 送进云端 ASR → **静默产出截断的转录并标记 completed**，用户全程
无感知。（yt-dlp 路径不受影响：它写 `*.part`，后缀不匹配扫描表。）

双重修复：

1. **治本**：`services/douyin.py` 的 `_stream_download_sync` / `_download_via_ffmpeg_sync`
   先写 `{base}.mp4.part`，完整下载并关闭后再 `Path.replace()` **原子改名**，
   失败路径用 `try/finally` 删掉 `.part`。目录里永远不会留下半截 `.mp4`。
2. **兜底**：`main.py::_acquire_audio` 对**选中的那一个**续传候选做
   `services.transcriber.media_duration_seconds()` 的 ffprobe 时长校验（每次重试只
   多一次 ~100ms，不在逐候选循环里做）；解析不出时长就换下一个候选，全都不可用则
   退回重新下载——**重新下载永远比拿截断素材凑出假结果安全**。mp4 的 moov 默认在
   文件尾，截断后 ffprobe 取不到时长，正好被拦下。**前提**：先判
   `_ffprobe_available()`，环境没有 ffprobe 时降级为「跳过校验」而不是「判定损坏」，
   否则每次重试都会把所有正常文件误判成截断、白白重下一遍。

### 7.1 打包版（frozen）yt-dlp 必须自己消费 timeout（2026-10-13 修复）

`_run_ytdlp` 在 `getattr(sys, 'frozen', False)` 为真时走 `_yt_dlp.main(full_args)`
分支，**该分支完全不消费 `timeout` 参数**（只有非 frozen 的
`subprocess.run(..., timeout=timeout)` 消费它）。项目以 MediaSense.spec 打包发行，
实际用户跑的就是 frozen 分支。

后果：三个调用点的「下载超时(600s)」「字幕抓取超时(120s)」提示永远不会出现；
yt-dlp 遇 412 重试循环 / 网络半开连接 / ffmpeg 卡住即长期不返回，任务**一直占着
并发信号量**（`MAX_CONCURRENT_JOBS=2`，挂两个就整站排队卡死），用户只能重启进程。

修法：frozen 分支把 `_yt_dlp.main()` 放进独立线程 `join(timeout)`，超时抛
`subprocess.TimeoutExpired`——调用点已有的 `except subprocess.TimeoutExpired`
自动生效，**不需要改任何调用点**。

⚠️ 该分支还有个坑：它把 `sys.stdout` 换成写 `BytesIO` 的 `TextIOWrapper`，结束后
还原 `sys.stdout`。如果 wrapper 只是局部变量，**被回收时会连带关闭 BytesIO**，
后续 `getvalue()` 必然抛 `ValueError`（frozen 下读不到 yt-dlp 输出）——必须局部持有
引用并用 `detach()` 断开。

### 7.1.1 锁必须由 worker 自己持有，不能挂在调用方（2026-10-13 第二轮修复）

上一条把超时补上后暴露了下一个坑：原来的写法是

```python
with _YTDLP_STDIO_LOCK:          # ← 锁在**调用方**
    worker.start(); worker.join(timeout)
    if worker.is_alive(): raise TimeoutExpired   # ← raise 在 with 块内
```

`raise` 触发时锁**立即释放**，而 worker 还在 `_yt_dlp.main()` 里、**仍把 `sys.stdout`
指向自己的 wrapper**。于是下一次调用与僵尸交错：

1. 新调用捕获到的 `old_out` 是**僵尸的 wrapper**（不是真实 stdout）；
2. 僵尸中途结束，把 `sys.stdout` 顶回真实 stdout → 新调用的重定向被顶掉，
   它的输出缓冲**不完整**（部分内容漏进真实 stdout）；
3. 新调用结束时又把 `sys.stdout` 指回**已被 detach 的僵尸 wrapper**。

结果：进程内此后任何 `print()` 永久抛 `ValueError: underlying buffer has been
detached`。另有一个更轻的症状：超时到僵尸结束之间，全进程的控制台输出被写进僵尸的
缓冲器后随 `detach()` 丢弃，一条都不出现。

修法（**结构上消除交错，而不是靠时序凑安全**）：锁的 `with` 移进 worker 内部，覆盖
「接管 stdio → 调 main → 还原 → flush → detach → 读缓冲」全过程；调用方不再持锁，
只用 per-call `threading.Event`（在 worker 的**外层** finally 置位，即释放锁之后）判断
是否真正走完。未走完（仍在跑，或卡在等上一个僵尸的锁）就抛 `TimeoutExpired`
且**绝不碰 stdio**。

⚠️ 两条必须记住的推论：
- 僵尸永不可杀（Python 线程）→ 它会一直占锁，后续 yt-dlp 调用同样干净超时。这是
  **刻意接受**的：应用此时已不可用，明确报错要求重启远优于静默损坏整个进程。
  日志文案必须说清「无法强制中断，请重启应用」。
- 任何**改用 `with 锁:` 的新写法都会把锁还给调用方**，务必确认 `with` 在 worker 体内。

### 7.2 云端 ASR 的取消语义（2026-10-13 修复）

`cancel_check` 原先只在 `as_completed` 的迭代点检查，`finally` 里
`executor.shutdown(wait=False, cancel_futures=True)` 只能取消**未开始**的 future——
最多 8 个正在跑 `transcribe_file` 的线程不受影响（每次调用 180s 超时 × 3 次重试
≈ 9 分钟）。且用户取消走的是协作式标志（`request_cancel` 只置标志，从不
`task.cancel()`），所以任务已标 cancelled 而进程里仍在发**付费**云端请求；这些
future 的异常无人 `result()` → 日志出现 "Future exception was never retrieved"。

正确做法：`transcribe_file` 接收共享的协作式取消 `Event`，在「每次重试前」和
「退避 `Event.wait`」处检查并抛 `TranscriptionCancelledError`；`finally` 里先
`cancel_futures` 取消未开始任务、再置位 Event、再 `_drain_futures()`（有上限，
`ASR_CLOUD_DRAIN_SECONDS`）消费完每个 future 的异常，**之后才删分片**。

另：`export_chunks` 中途失败时，负责 `unlink` 全部分片的 `finally` 还没进入
（分片路径在 `transcribe_audio_cloud` 进入 try 之后才登记），约 20MB 分片会滞留
job_dir——而 job_dir 是可经 `/api/download/file` 对外服务的目录。分片路径必须在
**导出前**登记，清理放进覆盖导出阶段的 `try/finally`。

### 7.3 本地引擎的下载互斥与补录锁（2026-10-13 修复）

- `_download_lock` 只保护后台下载的状态字典，**转录路径完全不查「是否已在下载」**。
  用户点模型下载（后台线程）与一个 `firered` 任务启动同时发生时，两边都判定
  `engine_ready() == False`，同时向同一个 `FIRERED_MODEL_DIR.tar.bz2.part` 写入 →
  `tmp.replace(dest)` 得到**损坏的 tar** → 解包失败。修法：`_ensure_engine_ready`
  抢模块级 `_ensure_lock`（等锁期间查 `cancel_check` 可中断，拿到锁后重判
  `engine_ready`，避免重复下载）。
- 补录入口 `transcribe_chunk_text` 原先直接 `_create_recognizer`，既不加
  `_FIRERED_LOCK` 也不更新忙碌状态 → `engine_busy('firered')` 在补录期返回 False，
  `remove_engine` 会在补录进行中 `shutil.rmtree` 掉模型目录，UI「正在转录中，请等待」
  这层保护形同虚设。修法：补录入口也取同一把引擎锁。

### 7.4 既有条目

1. silero VAD 必须 512/块分块喂，整段喂只报尾部一段；段首尾 +0.15s padding 防吞字。
2. `vad.window_size`/`front` 属性与方法易混；`VadModel.create(config)` 不能直接构造。
3. Windows `tempfile.mkstemp` 句柄先 close 再 unlink，否则 ffmpeg 写入冲突。
4. mimo ASR 请求禁带 text；qwen `parameters.format` 必填且 c8 即 429（需退避重试）。
5. firered 兜底不触发下载；测试注入分片失败必须禁用补录路径（否则真实加载 1.3GB 模型）。
6. Whisper 惰性编码：CUDA DLL 缺失在迭代期才炸，`list(segs)` 留 try 内。
7. 采样/补录用 Whisper 必须 language 跟随 + 简中提示词，否则中文幻觉英文（相似度恒 0）。
8. GitHub release 下载 `follow_redirects=True`，tar 解包 `filter='data'`；标点模型 tag 是
   `punctuation-models`（不是 punct-models）。
9. `local` 引擎值语义冻结；改回退链只动 `_FALLBACK_CHAINS` 单点。
10. **服务运行环境 ≠ backend/venv**：服务实际跑在 PATH 上的 python（D:\path\python.exe），
   「No module named sherpa_onnx」排查先看进程解释器（`Get-CimInstance Win32_Process`）再装包；
   新依赖进 requirements.txt 必须同步 start.bat 探测 import 列表，否则启动不自动补装。
11. **provider 配置只有一个读取点**：`cloud_asr._provider_cfg()`。任何模块都不要直接查
   `asr_providers` 表——否则 DB 优先/兜底语义会在多处漂移（漏了兜底就变成"表空即崩"）。
12. **带 provider 的测试用例必须隔离 DB 层**：`asr_providers` 在 `init_db()` 时会从本机 config.py
   播种，不隔离的话「monkeypatch config → 断言 config 分支」的用例会被真实 DB 值污染而假通过/假失败。
   既有做法：模块级 autouse fixture patch `db.asr_repo.get_provider` → None 且
   `get_provider_for_engine` → 固定槽位映射（见 `tests/test_cloud_asr.py` / `test_transcriber.py` /
   `test_routers.py::TestAsrStatusRouter`）。
13. **删除本地模型要挡两件事**：①下载进行中禁删（`_download_state.status == 'downloading'`）；
   ②FireRedASR 转录进行中禁删（`firered_busy()` = `_FIRERED_LOCK.locked()`）。Whisper 档位删除
   还必须清 `_model_cache`（不清则下次转录仍用内存旧实例，「删了还在跑」被误判为删除无效）。
14. **一次性云端调用（字幕抽查）必须显式带 provider**：`transcribe_file(path, provider=...)`，
   provider 由 `preferred_provider()` 选（**只挑免费槽位**，免费档不可用返回 None → 本地 Whisper）。
   函数缺省值已改为"免费优先/无免费则报错"，不再是 `'mimo'` 付费档——但调用方仍应显式传，
   否则语义依赖函数内部默认（见坑点 16）。
15. **测试必须隔离模型目录，且 `LOCAL_MODEL_DIRS` 只能就地改不能换对象**（2026-09-15 真实事故）：
   ①删除模型端点的用例若没隔离目录，会**真的删掉 `models/` 下的模型**（当时删掉了 FireRedASR
   三件套+标点+VAD ≈1.5GB，只表现为一条 "DID NOT RAISE"）；`tests/conftest.py` 的
   session 级 `_isolate_model_dirs` 把 FireRed 三个路径 + `LOCAL_MODEL_DIRS` 全部重定向到
   临时目录，并在会话开始自检「没有任何模型路径仍指向真实 `models/`」。
   ②`LOCAL_MODEL_DIRS` **必须 `clear()+update()` 就地改**：`routers/asr_admin.py` 在 import 时
   就绑定了同一个 dict 对象，替换成新对象会让路由仍按真实路径删（测试以为在删 tmp 路径）。
16. **默认值不许是付费档**（2026-09-15 付费额度泄漏）：漏传 `provider` / `transcribe_engine`
   落到函数默认值 `'mimo'` / `'cloud'`，就是"用户没选、系统却花钱"。规矩是——
   ①功能函数（`transcribe_file` / `transcribe_audio_cloud`）的 provider 缺省 = **免费优先**，
   无免费档就抛可行动错误；②引擎类缺省值（`main.resolve_transcribe_engine`、
   `transcriber._transcribe_sync`/`transcribe_audio`、`_fallback_chain` 未命中）**一律落免费档链**；
   ③前端占位值也必须是免费档，并用显式 `engineTouched` 标记区分"用户主动选了付费档"与"仍是占位"。
   回归锁：`tests/test_cloud_asr.py::TestNoPaidDefault`、`tests/test_main.py::TestResolveTranscribeEngine`、
   `tests/test_transcriber.py::TestEngineValuesAndChains::test_unknown_engine_falls_back_to_free_chain_not_paid`。
   17. **B站字幕只有 `x/player/v2`（含 wbi 变体）一条真源，别再找"第二数据源"**（2026-09-21 真网否证）：
    `x/player/wbi/playurl` 与 `x/player/playurl` 的 `data.subtitle` **恒为 `null`**
    （`fnval=4048` 与 `16` 都试过，`code=0` 且无字幕字段）——B站已不在播放地址接口返回字幕元数据；
    网页 `__initial_state__`/`__playinfo__` 里的字幕同样是 playurl 的回显，一并无效。
    所以"多源交叉取链"这条路不成立，字幕获取的对错只能靠**同一源内的新链接 + 时间覆盖自校验**兜。
    （诊断脚本 `backend/scripts/diag/diag_bilibili*.py` 已覆盖该结论；勿重复实验。）
   18. **AI 字幕"轨道在但 body 残"是 B站侧真实状态，不是接口调用姿势问题**（2026-09-21 实证）：
      `BV1DZeK64ETW`（单分P，`duration=9687s`，`videos=1`）的 `ai-zh` body 只有 **74 条 / 覆盖 137s**，
      多次刷新链接均为同一份 → 属于 B站生成不全，重试拿不到更全的内容，只能按 `subtitle_incomplete`
      交转录。判据别放松成"有 body 就用"（那会把前 2 分钟字幕配 2.7 小时视频 = 错字幕）。
      **补充实证（同日复测）**：约 1 小时后同一视频的 body 变成 **2757 条 / 覆盖 9680s**（完整）——
      即 `ai_status=2` 但 body 截断是**瞬态**，B站侧还在补写；所以"重试 + 宁缺勿错"是对的：
      当时拒掉不是误杀，稍后再取就完整了。
      顺带：`x/web-interface/view` 的 `duration` 与 `pages[i].duration` 对单分P一致；多分P 时
      `view.duration` 是**各分P之和**（实测 185 分P 的 `BV1Av4y1A796`：`view.duration=327831s`，
      P1 真实时长仅约 824s），而 `cid` 只对应第 1P——多P 视频取 `video_duration` 必须用
      `pages[page-1].duration`（`_resolve_video_target` 单点），否则分P字幕会被整篇误判为"覆盖不足"。
   19. **第三方库不放在关键路径上；同一不变量必须在所有出口生效**（2026-09-21 结构性教训）：
      `bilibili-api-python` 曾被放在"元数据+轨列表"两个关键位置，结果：①它缺失/报错就整条链路
      降级到最弱的 yt-dlp（两处 `except ImportError → yt-dlp` 悬崖）；②字幕有两个产出出口
      （自研 HTTP 路径 / yt-dlp 路径），新加的覆盖校验与选轨规则**只覆盖了前一个**，
      yt-dlp 出口仍按"文件≥50 字节"放行——加固实际只生效一半。
      规则：新增/修改字幕类不变量时，先穷举"字幕从哪些出口产出"（当前两处：
      `_acquire_bilibili_subtitle` 与 `_extract_bilibili_subtitles_ytdlp`），逐个对齐后再收工；
      加"可选依赖"前先问"它没装会怎样"，答案不能是"链路降级"。
      附带清理项（未做，涉及打包，需单独决策）：`requirements.txt` 的
      `bilibili-api-python>=17.4.0` 与 `start.bat` 第 22/26 行的 import 探测列表里，
      `bilibili_api` 已无代码引用，可移除以缩小安装包与启动探测面。
   20. **412 风控是"递增惩罚"，必须冷却而不是立刻重试**（2026-09-21 批量实测）：
      真实日志（批量任务 `8bb3004f`）显示每个视频的 `x/player/wbi/v2` 必现 412，且同一视频
      **2 秒内连撞两次**——原实现 412 后立即换接口重试，等于在惩罚窗口内反复敲门，越敲越严。
      旧退避是 `3s×(attempt-1)` 共 4 次（总窗口约 18s），比批量实战（递增到 41s、12 次）弱一个
      数量级。修复：①`_throttle_bili_api` 前置进程级冷却窗，412 记账后升级冷却（20s → 连续 5 次
      后 120s），所有 B站请求共享；②字幕重试改递增退避 + 抖动、上限 9 次。
      **判据边界**：拿不到完整字幕仍走 `subtitle_incomplete` 转转录（宁缺勿错），不因加长重试
      而放宽覆盖校验。

### 7.5 媒体名派生的模式串：glob/fnmatch 一律禁止（2026-10-17 修复）

真机事故：`cloud_asr.export_chunks` 用 `glob(f'{prefix}_cloud_*.mp3')` 反查分片，
视频标题「`[拉康研讨班3]第一期13-15节：超越心理学`」里的 `[ ]` 被 glob 当**字符集**，
138 片全部导出成功却命中 0 个 → 抛「分片导出失败」→ 整条云端链路降级本地 FireRed，
且残片永远清不掉（清理用同一个 glob）。日志只留一句 WARNING，极易误判成 ffmpeg 故障。

- **规矩**：文件系统反查只允许两种姿势——①直接用**写盘时已掌握的显式路径**
  （`planned_paths`）；②`iterdir()` + 字面量比较（`name.startswith(tag)` 且尾部
  `.isdigit()`，不能只 `startswith`，否则 `{prefix}_cloud_notes.mp3` 这类同前缀文件被误删）。
- **同类已合规点**：`transcriber` 分片检查点清理（§3.3 已改 iterdir 前缀过滤）、
  `naming.safe_basename`/`derived_sibling`（禁 `str.replace('.txt')`）、
  `job_repo` 的 LIKE 通配符转义。审计结论（2026-10-17）：生产代码已无 f-string/变量
  进 `glob`/`rglob`/`fnmatch`，也无动态拼 `re` 模式。
- **结构防回归**：`tests/test_no_dynamic_glob.py` 用 AST 扫描后端生产代码，
  `glob/rglob` 首参必须是字面量——新增按名字找文件的代码会被这条用例直接拦下。

### 7.6 静音探测在中文路径下静默全灭 + 16 路并发 429 风暴（2026-10-21 修复，勿回退）

**现象**：47min 视频固定切成 95 片（=时长/30s），47min 里 169 段静音一段都没用上，
字幕在句子中间丢字（medium 对照实验：60s 整段 308 字，切 30+30 后 306 字，
切点「…但是现在的话**就是**医院里面…」的"就是"被吞）。同时两批长任务并行时
715 次请求里 568 次 429，60% 的分片最终由免费档补录。

**根因一（编码）**：`detect_silences` 用 `subprocess.run(..., text=True)`，Windows 中文
locale 是 **cp936**，ffmpeg 输出是 **UTF-8**，stderr 里带中文文件名 →
解码在 subprocess 的 reader 线程里抛 `UnicodeDecodeError`，异常**既不上抛也不进
`result.stderr`**，拿到空串 → `parse_silences('')` 返回 `[]` → 全程 30s 强制等分，
且没有 warning。实测同一文件：中文名 0 段静音 / 同名 ASCII 副本 169 段。

- **规矩**：所有解析 ffmpeg/ffprobe 输出的 `subprocess.run` 必须显式
  `encoding='utf-8', errors='replace'`（见 `detect_silences` / `export_chunks` /
  `local_asr._to_wav_16k_mono` / `transcriber._get_audio_duration_seconds` /
  `screenshot._duration` / `format_converter` / `asr_admin._probe_chunk`）。
  **口径要准**：实测只有 `-v info` 的 `detect_silences` 在成功路径必崩（stderr 含中文
  文件名）；`-v quiet`/`-v error` 的调用成功时 stderr 为空**不触发**，它们是失败路径与
  换 verbosity 后才踩的防御性修复——别把它们说成已经发生的 bug。
- **可见性**：长音频（>120s）解析出 0 段静音必须打 WARNING——静默退化比崩溃更难查。
- **回归**：`tests/test_cloud_asr.py::TestDetectSilences` 断言 encoding 参数与告警。

**根因二（限流）**：任务并发 2 × 分片并发 8 = 16 路同时打 MiMo；429 后每片各自按
1s/2s 指数退避且**无抖动、无全局协调**，16 片同一秒再齐射 → QPS 冲到 21 →
限流窗口从数十秒被拖成 45 秒。修法见 §3.1 的 provider 级令牌桶 + 全局冷却。

- 并发默认值按槽位区分（收费 4 / 免费 8），**不要再用一个全局 8**。
- 补录串行改并发（上限 4），输出仍按原分片索引排序。

### 7.7 轨在但 `subtitle_url` 为空 → 必须重取，不能一次放弃（2026-11-01 修复，勿回退）

**现象**：批量任务日志 `⚠ 字幕轨 ai-zh 无下载地址，换下一条候选轨` → `字幕提取失败`
→ 转全量转录。批量场景下每个视频因此白付一次完整 ASR（60 分钟音频 ≈ 2 分钟 + 云
ASR 费用），是「批量慢」的重要来源之一（批次 `7e9c5973` 九个视频 43 分钟）。

**真网定位（BV1z7aBzTEpi，同一时刻三种姿势对照）**：

| 请求 | 结果 |
|---|---|
| `x/web-interface/nav`（带 Cookie） | 200 `isLogin: true` → **Cookie 有效，不是登录失效** |
| `x/player/v2`（legacy，带 Cookie） | 200，`ai-zh` 轨**有合法 `subtitle_url`** |
| `x/player/wbi/v2`（带 Cookie） | **412 request was banned** |
| 匿名 `x/player/v2` | 200 但轨列表为空（AI 字幕必须登录） |

**根因**：`subtitle_url` 是**瞬时签发**的——列表接口有时只回轨元数据、url 为空串，
紧接着重发一次就能拿到。旧 `_acquire_bilibili_subtitle` 在 `if not urls: continue`
处一次就弃轨（对比：拿到 url 但 body 残缺反而有 9 次重试，语义完全反了）。

**修法**：空 url 时按 `_BILI_SUBTITLE_URL_RETRY`（默认 2）重取轨列表，间隔
`_BILI_SUBTITLE_URL_RETRY_DELAY`（2s，真正的等待仍由 412 冷却决定）；仍是空才弃轨，
且日志如实写明「重取 N 次仍无下载地址」。

**同批修掉的 cookie/指纹缺陷（都是「看起来像 Cookie 坏了」的来源）**：
1. `bilibili_cookies._parse_sessdata_expiry` 要求 `len(parts) == 2`，而真实 SESSDATA 是
   **3 段** `<token>,<expires>,<hash>` → 恒返回 `None`，**过期检测从上线起从未生效**。
   改为取末尾纯数字段（3 段时第 3 段是 hash，自然跳过）+ 秒/毫秒量级兼容。
2. `_bili_headers` 把 `refresh_token` 当 Cookie 发出去（登录态续期凭证，且非标准 cookie
   本身是异常指纹特征）；空值也一并跳过。
3. `_ensure_buvid` 用**随机 UUID + "infoc"** 冒充 buvid3/b4。改为优先请求
   `x/frontend/finger/spi` 取官方 `b_3`/`b_4` 并进程级缓存，接口不可用才回退随机
   （指纹要"尽量真"，但不能变成硬依赖）。测试期 `conftest` 把 `_BUVID_FINGER_API`
   置假——单测不该发真实网络请求。

**验证锚点**：`tests/test_downloader.py::TestAcquireBilibiliSubtitle::
test_retries_when_track_has_no_url` / `test_gives_up_after_url_retry_budget`、
`tests/test_bilibili_cookies.py::TestParseSessdataExpiry`、`TestBiliFingerprint::
test_refresh_token_never_sent_as_cookie`。

### 7.8 批量并发与「思考型模型没有正文 token」（2026-11-01）

- 批量 URL 由严格串行改 `BATCH_CONCURRENCY`（默认 2）。**412 冷却窗是进程级共享的**，
  所以并发不会放大风控惩罚，只会让整批一起减速——这是敢开并发的前提。
- 前端批量面板要显示「当前产出」时，**只订阅 `ai_token` 不够**：思考型模型（实测
  minimax）先吐几分钟 `reasoning_content`、正文一条不出，面板看起来像卡死。必须同时
  订阅 `ai_thinking`。
- `emit_ai_token(done=True)` 那次的 `token` 是**完整正文**（不是增量），前端必须替换
  而非追加，否则成品会变成「增量 + 全文」两份。

## 8. ASR 配置管理 API（模型管理页「ASR 模型」域，2026-09-15）

只读 `routers/asr.py`，写操作 `routers/asr_admin.py`（同挂 `/api/asr` 前缀，对外路径连续）：

| Method | Path | 说明 |
|---|---|---|
| GET | `/api/asr/status` | 工作台单点：`cloud_configured`/`free_configured`/`firered_ready`/`recommended_engine`/`default_engine`/`local_engines`（下拉用轻量清单：key+名+就绪，不遍历磁盘） |
| GET | `/api/asr/overview` | 管理页总览：providers（脱敏+`configured`/`runtime`/`fee`）+ **local.engines（本地引擎列表：名称/免费标识/语言/说明/体积/就绪/占用/文件明细/下载态）** + local.whisper 档位明细 + `sherpa_available` + settings |
| POST/PUT/DELETE | `/api/asr/providers[/{key}]` | provider CRUD（内置不可删可停用；密钥脱敏展示，编辑留空/含 `****` = 不修改；`api=unisound_async` 时带 `extra_json` 官方建任务 JSON 片段；`api=teleai_async` 时带 `extra_json` 的 `file_link_base` / `serve_dir` 公网托管配置） |
| POST | `/api/asr/providers/{key}/test` | 真实调用一次（2s 正弦探测音频，`_PROBE_SECONDS`）；HTTP 200 + `success` 字段承载成功/失败 |
| POST | `/api/asr/settings` | 默认引擎（空串=清除→自动推荐；`engine::provider`=指定某家服务商，须已启用且配置完整）/ Whisper 档位 / 转录设备 |
| GET/POST | `/api/asr/local/{engine}/download` | **按引擎 key 通用**：下载状态轻量轮询 / 启动后台下载（daemon 线程 + 内存态，重启回 idle 可重试）；未注册 key → 404 并列出可选值 |
| POST | `/api/asr/local/{engine}/cancel` · DELETE `/api/asr/local/{engine}` | 取消下载 / 删除该引擎模型文件（下载中与转录中一律 409） |
| DELETE | `/api/asr/local/whisper/{size}` | 删除某档 Whisper 模型目录 |

> 本地端点用 `{engine}` 通配（不再硬编码 `firered`）：旧路径 `/local/firered/*` 天然命中，
> 前端与外部脚本无需改动；**收费标识单点在后端**（provider `fee`=收费/免费、本地引擎恒定免费），
> 前端只显示不推断。

- 测试连接**不返回 HTTP 错误码承载业务失败**（与 AI 模型测试连接同契约），前端按 `success` 分支。
- 探测音频用 ffmpeg 生成正弦波：仓库不存媒体；无人声返回空文本属正常，`note` 字段会说明。
  走 `unisound_async` 时该 MP3 会真的上传并建异步任务（2026-12-04 实测三步全 200），
  空识别文本同样属正常；管理台「额外请求体」可粘贴官方示例，但生成字段强制覆盖。
- 管理页数据流：`stores/asrStore.js`（失败落 `error` 供失败态展示；写操作抛错由视图 ElMessage 提示）
  → `components/models/AsrPanel.vue`（云端/本地二级分段）→ `AsrCloudPanel` / `AsrLocalPanel`。


## 9. ASR 结果缓存身份（2026-10-07）

`transcribe_audio` 的 v2 缓存键纳入请求模型档位、语言/说话人、设备/平台、回退链 provider
白名单配置、**工作台指定的具体 provider（`asr_provider`，2026-11-17：换 provider 必须换身份，
否则会拿 Groq 的缓存冒充 XingChen 的结果）**与本地模型文件签名；旧四要素键不再读取。身份由 `_transcription_cache_key` 单点生成，
一次调用读写共用；配置不含 API Key。整体回退到其它引擎的结果可正常交付，但不存成首选缓存，
避免临时故障恢复后仍锁定 Whisper。`execution_state['engine']` 表示成功的整体引擎，
不表示云端逐片补录来源；三元返回值不变。完整签名、错误矩阵和回归要求见
[ai-call-cache.md](ai-call-cache.md)。写入前再次核对开始时身份，识别期间配置变化时只返回结果，不缓存。
