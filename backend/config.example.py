"""
YouTube Tool V2 - 配置文件
所有路径、模型、代理、默认值集中管理，不再硬编码
"""
import os
from pathlib import Path

# ============ 项目路径 ============
BASE_DIR = Path(__file__).parent
_TEST_DATA_DIR = os.getenv("YT_TEST_DATA_DIR")
DATA_DIR = Path(_TEST_DATA_DIR).expanduser() if _TEST_DATA_DIR else BASE_DIR / "data"
STATIC_DIR = BASE_DIR / "static"
DOWNLOAD_DIR = DATA_DIR / "downloads"
DB_PATH = DATA_DIR / "youtube_tool.db"

# Storage cleanup defaults. Media pruning is never enabled by configuration alone.
CLEANUP_STAGED_TTL_HOURS = int(os.getenv('YT_CLEANUP_STAGED_TTL_HOURS', '72'))
CLEANUP_ORPHAN_TTL_DAYS = int(os.getenv('YT_CLEANUP_ORPHAN_TTL_DAYS', '14'))
CLEANUP_EXPORT_TTL_DAYS = int(os.getenv('YT_CLEANUP_EXPORT_TTL_DAYS', '7'))
CLEANUP_MEDIA_TTL_DAYS = int(os.getenv('YT_CLEANUP_MEDIA_TTL_DAYS', '7'))
CLEANUP_QUARANTINE_TTL_DAYS = int(os.getenv('YT_CLEANUP_QUARANTINE_TTL_DAYS', '30'))
CLEANUP_MAX_ITEMS = int(os.getenv('YT_CLEANUP_MAX_ITEMS', '1000'))
CLEANUP_MAX_BYTES = int(os.getenv('YT_CLEANUP_MAX_BYTES', str(20 * 1024**3)))

# ============ 任务运行日志（2026-10-29，历史详情页回看） ============
# 每任务保留条数上限；超出后由 db/job_log_repo.prune() 删最旧
JOB_LOG_KEEP = int(os.getenv('YT_JOB_LOG_KEEP', '1000'))
# 单条日志最大字符数（超长异常串会截断）
JOB_LOG_LINE_MAX_CHARS = int(os.getenv('YT_JOB_LOG_LINE_MAX_CHARS', '2000'))

# ============ 批量导出（2026-10-29） ============
# 含音频/视频时一次打包的媒体总量上限（MB），超过需前端二次确认
BATCH_EXPORT_MEDIA_LIMIT_MB = int(os.getenv('YT_BATCH_EXPORT_MEDIA_LIMIT_MB', '2048'))

# ============ AI/转录结果缓存池（2026-10-06，读写单点 services/ai_cache.py） ============
# 相同输入直接复用上次成功结果，不重跑计费调用：
# - AI 文本（总结/校正/打标签/思维导图）：同模型+同提示词+同内容 → 命中；
# - 转录（ASR）：同音频文件+同引擎+同语言 → 命中（同一视频反复提交/失败重试时省 1~2 分钟+免费档额度）。
# 显式重跑（重新总结/重新生成导图/重新打标签）由调用方传 bypass_cache 绕过，保持"重新"语义。
AI_CACHE_ENABLED = os.getenv('YT_AI_CACHE_ENABLED', '1') == '1'
AI_CACHE_MAX_ENTRIES = int(os.getenv('YT_AI_CACHE_MAX_ENTRIES', '500'))

# 确保目录存在
DATA_DIR.mkdir(exist_ok=True)
DOWNLOAD_DIR.mkdir(exist_ok=True)

# ============ Whisper 模型路径（与 config.py 一致：backend 上一级的 models 目录） ============
WHISPER_BASE = BASE_DIR.parent / "models"
LOCAL_MODEL_DIRS = {
    "tiny":   WHISPER_BASE / "whisper_tiny",
    "base":   WHISPER_BASE / "whisper_base",
    "small":  WHISPER_BASE / "whisper_small",
    "medium": WHISPER_BASE / "whisper_medium",
}
DEFAULT_WHISPER_MODEL = "base"

# ============ 本地 FireRedASR2-AED（sherpa-onnx int8，CPU，不依赖 torch） ============
# 模型目录与 Whisper 同级（项目同级 models/，gitignored）；缺失时首次使用自动下载，
# 也支持手动从 GitHub release 下载后按目录名放置。参数与下载地址见 services/local_asr.py。
FIRERED_MODEL_DIR = WHISPER_BASE / "firered_asr2_aed" / "sherpa-onnx-fire-red-asr2-zh_en-int8-2026-02-26"
FIRERED_CTC_MODEL_DIR = WHISPER_BASE / "firered_asr2_ctc" / "sherpa-onnx-fire-red-asr2-ctc-zh_en-int8-2026-02-25"
FIRERED_PUNCT_MODEL_DIR = WHISPER_BASE / "punct" / "sherpa-onnx-punct-ct-transformer-zh-en-vocab272727-2024-04-12"
FIRERED_VAD_MODEL_PATH = WHISPER_BASE / "vad" / "silero_vad.onnx"

# ============ 云端 ASR（小米 MiMo-v2.5-ASR，主力转录引擎；SenseVoice 已退役） ============
# 密钥只写在 config.py（gitignored），绝不入库/不入文档。
# MiMo 走 chat/completions 音频多模态姿势（请求禁带 text 部分），参数见 services/cloud_asr.py：
#   ASR_CLOUD_CONCURRENCY：并发路数（默认 8，上限 16）
#   ASR_CLOUD_TIMEOUT：单次调用超时秒数（默认 180）
# 获取密钥：https://platform.xiaomimimo.com/ （¥0.5/小时，按音频时长计费）
ASR_CLOUD_ENABLED = True
ASR_CLOUD_ENDPOINT = "https://api.xiaomimimo.com/v1/chat/completions"
ASR_CLOUD_API_KEY = ""  # 填你的小米 MiMo API Key
ASR_CLOUD_MODEL = "mimo-v2.5-asr"
ASR_CLOUD_CONCURRENCY = 8

# ---- 免费档云端 ASR（engine=cloud_free，简单视频用；XingChen Ultra 限时免费） ----
ASR_FREE_ENABLED = True
ASR_FREE_ENDPOINT = "https://api.siliconflow.cn/v1/audio/transcriptions"
ASR_FREE_API_KEY = ""  # 填你的 SiliconFlow API Key（https://cloud.siliconflow.cn/account/ak）
ASR_FREE_MODEL = "XingChenAGI/XingChenASR-V3.2-Ultra"

# ---- 其它免费在线 ASR（2026-11-15 新增，均为 cloud_free 槽位的备选；填 Key 即用） ----
# 槽位机制：同一槽位只有 sort_order 最小的一个在跑，想切换就在「模型管理 → ASR 模型」改优先级/停用。
# 这里的值只在 DB 缺该 provider 行时兜底（管理页保存后会以 DB 为准）。

# Groq：whisper-large-v3-turbo（免费档 2000 次/天、8 小时音频/天、单文件 ≤25MB）
# 密钥：https://console.groq.com/keys
ASR_GROQ_ENABLED = True
ASR_GROQ_ENDPOINT = "https://api.groq.com/openai/v1/audio/transcriptions"
ASR_GROQ_API_KEY = ""
ASR_GROQ_MODEL = "whisper-large-v3-turbo"   # 想要更高准确率可改 whisper-large-v3（同额度）

# 阶跃星辰 StepAudio 2.5：0.15~0.45 元/小时（按量付费，走 OpenAI multipart，
# 注意 response_format=json 是必填项）。密钥：https://platform.stepfun.com（API Keys）
ASR_STEPFUN_ENABLED = True
ASR_STEPFUN_ENDPOINT = "https://api.stepfun.com/v1/audio/transcriptions"
ASR_STEPFUN_API_KEY = ""
ASR_STEPFUN_MODEL = "stepaudio-2.5-asr"

# 阶跃星辰 StepAudio 3 Max：¥7.50/小时，**2026-11-23 11:59 前限时免费**；
# 只能走 SSE 接口（不在 /v1/audio/transcriptions 的模型列表里）
ASR_STEPFUN3_ENABLED = True
ASR_STEPFUN3_ENDPOINT = "https://api.stepfun.com/v1/audio/asr/sse"
ASR_STEPFUN3_API_KEY = ""
ASR_STEPFUN3_MODEL = "stepaudio-3-asr-max"

# Cloudflare Workers AI：whisper-large-v3-turbo，每天 1 万 neurons（约 3.5 小时音频）
# 端点必须把 <account_id> 换成你自己的账号 ID，模型名拼在路径里（不是表单字段）
# 密钥：https://dash.cloudflare.com（Workers AI → API Token）
ASR_CF_ENABLED = True
ASR_CF_ENDPOINT = (
    "https://api.cloudflare.com/client/v4/accounts/<account_id>"
    "/ai/run/@cf/openai/whisper-large-v3-turbo"
)
ASR_CF_API_KEY = ""
ASR_CF_MODEL = "@cf/openai/whisper-large-v3-turbo"

# ============ 服务端口 ============
SERVER_PORT = 7001
SERVER_HOST = "0.0.0.0"

# ============ 任务并发上限 ============
# ★ 默认 2（实测稳态值）；设环境变量 MAX_CONCURRENT_JOBS=1 可改成严格串行。
MAX_CONCURRENT_JOBS = max(1, int(os.getenv('MAX_CONCURRENT_JOBS', '2')))

# ---- 批量 / AI 内部的并发（2026-11-01；都不在 config.py 里读，由各自模块按 env 解析）----
# BATCH_CONCURRENCY：批量 URL 编排内的并发（默认 2，钳制 1~4）。设 1 = 旧的严格串行行为。
#   B站风控压力由 downloader 的进程级共享冷却窗 + 匿名/yt-dlp 兜底吸收，不靠整批排队。
# AI_BATCH_CONCURRENCY：同一任务内「分批总结 / 分块校正」的 AI 并发（默认 2，钳制 1~4）。
#   设 1 = 旧的串行行为。上限 4，再高是 provider 限流（429）的净伤害。
# BILI_SUBTITLE_URL_RETRY：B站字幕轨存在但 subtitle_url 为空时的重取次数（默认 2）。
#   AI 字幕 URL 瞬时签发，重取一次常就能拿到；放弃等于白跑一次全量转录。
#
# LLM_INFLIGHT_PER_HOST / LLM_429_COOLDOWN（services/llm_throttle.py）：
#   同 host 在飞上限（默认 4，0=关）+ 429 后该 host 冷却秒数（默认 60，0=关）。
#   第三方中转的并发是**账号级**的（实测 stepfun 上限 5，却看到 current: 6），
#   上层并发叠起来很容易自己把配额打穿；撞过一次就短期降权，别每次先白撞一遍。

# ============ 联网搜索 Key（services/web_search 链路用，从环境变量读取，避免泄露到 Git） ============
# 链路：Ollama（免费主路径）→ Tavily → Firecrawl → DuckDuckGo（免 Key 兜底）。
# 前三级配了 Key 才参与；留空即跳过该级。智谱 Web Search 已于 2026-10-07 移除。
# ZHIPU_API_KEY 已无代码引用（智谱搜索 2026-10-07 弃用、播种脚本 seed_models.py 已删除），与联网搜索无关。
ZHIPU_API_KEY = os.getenv("ZHIPU_API_KEY", "")
# Ollama Web Search（免费）：https://ollama.com/settings/keys 申请
OLLAMA_SEARCH_API_KEY = os.getenv("OLLAMA_SEARCH_API_KEY", "")
# Tavily（免费 1000 credits/月）：https://app.tavily.com 申请
TAVILY_API_KEY = os.getenv("TAVILY_API_KEY", "")
# Firecrawl（免费 1000 credits/月，免 Key 实测不可用）：https://firecrawl.dev 申请
FIRECRAWL_API_KEY = os.getenv("FIRECRAWL_API_KEY", "")

# ============ 代理配置 ============
# 联网检索的 DuckDuckGo 兜底会显式使用此代理（ddgs 不读 HTTP_PROXY 环境变量）；
# 留空时回退到系统 HTTPS_PROXY/HTTP_PROXY。
PROXY = ""  # 需要时设置，如 "http://127.0.0.1:7890"

# 走系统代理不稳定的域名 → 启动时合并进 NO_PROXY，直连访问（httpx 全客户端生效）。
# 适用场景：自建 new-api 中转，Clash 代理隧道对该域名 ConnectError、直连正常。
# 例：PROXY_BYPASS_HOSTS = ["relay.example.com"]
PROXY_BYPASS_HOSTS = []  # 需要时填写域名列表

# ============ AI 模型（在 /models 页面管理，API Key 存数据库） ============
# 留空：不在代码里写死模型名。实际取 app_settings.default_model（模型管理页「设为默认」），
# 未设置时取模型库里第一个可用模型，库为空才落到这里。
DEFAULT_MODEL = ""

# ============ 总结类型预设（15种，与功能手册完全对齐 + critique增强） ============
# key 必须与 prompts.py SUMMARY_PROMPTS 的 key 完全一致
# 名称/描述/适用场景/组织策略 均来自功能手册_完整版.md
SUMMARY_TYPES = {
    "summary":    {"name": "综合总结",   "desc": "通用深度总结",             "applicable": "通用",       "strategy": "argument_progression", "icon": "Document",        "category": "general"},
    "chapter":    {"name": "章节总结",   "desc": "逐章深度分析",             "applicable": "讲座/课程",  "strategy": "original_narrative",    "icon": "Notebook",      "category": "general"},
    "core":       {"name": "核心要点",   "desc": "快速抓论点",               "applicable": "快速浏览",   "strategy": "importance_descending",  "icon": "Aim",           "category": "general"},
    "notes":      {"name": "学习笔记",   "desc": "系统性学术笔记",           "applicable": "学习复习",   "strategy": "knowledge_hierarchy",   "icon": "NotebookPen",    "category": "general"},
    "mindmap":    {"name": "思维导图",   "desc": "可视化结构",               "applicable": "概念梳理",   "strategy": "concept_network",      "icon": "Share",          "category": "structured"},
    "qa":         {"name": "问答整理",   "desc": "提取问答对",               "applicable": "问答/访谈",  "strategy": "question_answer_pairing","icon": "ChatDotRound",  "category": "structured"},
    "timeline":   {"name": "时间线梳理", "desc": "历史事件/论证推进",         "applicable": "叙事/论证",  "strategy": "temporal_logic",        "icon": "Timer",          "category": "structured"},
    "debate":     {"name": "观点碰撞",   "desc": "多人争论/辩论",             "applicable": "辩论/讨论",  "strategy": "position_based",        "icon": "ScaleToOriginal","category": "structured"},
    "critique":   {"name": "批判分析",   "desc": "优缺点深度分析",            "applicable": "学术批判",   "strategy": "argument_progression",  "icon": "Warning",        "category": "deep"},
    "ramble":     {"name": "话题漫谈",   "desc": "闲聊/播客",                 "applicable": "播客/闲聊",  "strategy": "topic_flow",            "icon": "TrendCharts",   "category": "deep"},
    "tutorial":   {"name": "步骤提炼",   "desc": "教程/操作演示",             "applicable": "教程/演示",  "strategy": "step_sequence",         "icon": "Promotion",     "category": "deep"},
    "news":       {"name": "资讯整理",   "desc": "新闻/信息播报",             "applicable": "新闻/资讯",  "strategy": "five_w_one_h",          "icon": "Reading",       "category": "deep"},
    "quick":      {"name": "快速判断",   "desc": "30秒决定值不值得看",        "applicable": "快速筛选",  "strategy": "density_assessment",    "icon": "MagicStick",    "category": "quick"},
    "custom":     {"name": "自定义",     "desc": "完全自由编辑提示词",        "applicable": "任意",       "strategy": "",                      "icon": "EditPen",       "category": "general"},
}

# 分类名映射（前端筛选用）
CATEGORY_NAMES = {
    "general":    "通用",
    "structured": "结构化",
    "deep":       "深度",
    "quick":      "快速",
}

# ============ 总结选项预设（与功能手册完全对齐） ============
SUMMARY_OPTIONS = {
    "word_count": {
        "name": "字数",
        "options": ["500", "3000", "5000", "10000", "20000", "自定义"],
        "default": "3000",
    },
    "tone": {
        "name": "语气",
        "options": ["学术严谨", "通俗科普", "口语化", "新闻客观", "正式商务", "自定义"],
        "default": "学术严谨",
    },
    "format": {
        "name": "格式",
        "options": ["Markdown", "纯文本", "结构化大纲", "要点列表", "自定义"],
        "default": "Markdown",
    },
    "purpose": {
        "name": "目的",
        "options": ["学习笔记", "素材收集", "快速浏览", "深度分析", "内容归纳", "自定义"],
        "default": "学习笔记",
    },
}

# ============ 场景预设（与功能手册6个按钮完全对齐） ============
SCENARIOS = {
    "video_edit":    {"name": "🎬 视频剪辑·做字幕", "word_count": "不限",    "tone": "口语化",  "format": "要点列表", "purpose": "素材收集", "summary_type": "core"},
    "study":         {"name": "📝 学习做笔记",      "word_count": "3000",    "tone": "学术严谨", "format": "Markdown", "purpose": "学习笔记", "summary_type": "notes"},
    "skim":          {"name": "👀 快速扫一眼",      "word_count": "1000",    "tone": "通俗科普", "format": "要点列表", "purpose": "快速浏览", "summary_type": "summary"},
    "deep_research": {"name": "🔬 深度研究分析",    "word_count": "不限",    "tone": "学术严谨", "format": "结构化大纲","purpose": "深度分析", "summary_type": "deep_research"},
    "podcast":       {"name": "🎤 播客/采访整理",    "word_count": "5000",    "tone": "口语化",  "format": "要点列表", "purpose": "素材收集", "summary_type": "qa"},
}

# ============ B站 cookies 文件 ============
BILIBILI_COOKIE_FILE = DATA_DIR / "bilibili_cookies.json"

# ============ 快捷标签（深度模式研究指令，与功能手册完全对齐） ============
QUICK_TAGS = {
    "argument_tracking":   {"name": "论证追踪",     "desc": "完整追踪每一步论证推进，不跳过"},
    "concept_analysis":    {"name": "概念辨析",     "desc": "精确辨析关键概念，不降维"},
    "examples_complete":   {"name": "例证不遗漏",   "desc": "所有案例/数据/故事逐条记录"},
    "timeline_tag":        {"name": "时间线",       "desc": "按时间/逻辑顺序梳理重要节点"},
    "data_verification":   {"name": "数据与实验核查","desc": "逐条核对数据、方法、误差范围"},
    "methodology_trace":   {"name": "方法论追踪",   "desc": "梳理研究方法选择及其局限"},
    "comparison_analysis": {"name": "对比分析",     "desc": "逐项列出比较维度和结论"},
    "practical_implications":{"name": "实践意涵",   "desc": "对实践/政策/工程的参考价值"},
    "theory_dialogue":     {"name": "理论对话",     "desc": "标注与哪些理论家形成对话"},
    "academic_history":    {"name": "学术史定位",   "desc": "在学科谱系中的位置"},
    "historical_context":  {"name": "历史背景",     "desc": "揭示产生的历史条件"},
    "thought_lineage":     {"name": "思想史谱系",   "desc": "与思想史传统的继承/批评/修正关系"},
    "critical_analysis":   {"name": "批判性审查",   "desc": "审视分析框架的意识形态预设"},
    "marxist_framework":   {"name": "马主义框架",   "desc": "用马主义框架分析（标注仅供参考）"},
}
