"""
YouTube Tool V2 - Pydantic 数据模型
所有API的输入输出自动校验
"""
from pydantic import BaseModel, Field
from typing import Optional, List, Dict, Any
from enum import Enum


# ============ 任务状态枚举 ============
class JobStatus(str, Enum):
    pending = "pending"
    downloading = "downloading"
    transcribing = "transcribing"
    preview = "preview"
    summarizing = "summarizing"
    completed = "completed"
    failed = "failed"
    cancelled = "cancelled"


# ============ 输入类型枚举 ============
class InputType(str, Enum):
    url = "url"
    file = "file"
    text = "text"
    batch = "batch"


# ============ 任务相关模型 ============
class JobCreate(BaseModel):
    """提交处理任务请求体"""
    input_type: InputType = Field(..., description="输入类型")
    input_url: Optional[str] = Field(None, description="视频URL")
    input_text: Optional[str] = Field(None, description="纯文本内容")
    input_file_path: Optional[str] = Field(None, description="上传文件路径")
    batch_urls: Optional[List[str]] = Field(None, description="批量URL列表")
    model: Optional[str] = Field(None, description="AI模型key（缺省时用默认模型）")
    summary_type: Optional[str] = Field("summary", description="总结类型（旧）")
    dimensions: Optional[Dict[str, str]] = Field(None, description="模块化提示词7维选择（新，优先于summary_type）")
    options: Optional[Dict[str, Any]] = Field({}, description="高级选项")
    do_summary: bool = Field(True, description="是否AI总结")
    preview_before_summary: bool = Field(False, description="转录后先预览")
    force_new: bool = Field(False, description="强制创建新任务，跳过URL去重")


class JobResponse(BaseModel):
    """任务详情响应"""
    id: str
    title: Optional[str] = None
    platform: Optional[str] = None
    status: JobStatus = JobStatus.pending
    model: Optional[str] = None
    summary_type: Optional[str] = None
    dimensions: Optional[Dict[str, str]] = None
    options: Optional[Dict[str, Any]] = {}
    result_text: Optional[str] = None
    files: Optional[Dict[str, str]] = {}
    tags: Optional[List[str]] = []
    token_usage: Optional[Dict[str, int]] = {}
    progress_msg: Optional[str] = None
    preview_text: Optional[str] = None
    error: Optional[str] = None
    # ★ 这两个字段落库时是 JSON，但 pydantic 默认丢弃未声明字段。
    #   不声明的话结果页的「校正统计」告警/改动明细和「AI 调用链」会永远空白。
    correction_stats: Optional[Dict[str, Any]] = None
    ai_call_chain: Optional[List[Dict[str, Any]]] = None
    # ★ 转录来源元数据（2026-10-07 结果可解释性）：字幕/识别来源、实际引擎、
    #   缓存复用、降级标记。历史任务为 null，前端不渲染来源说明。
    transcript_meta: Optional[Dict[str, Any]] = None
    # ★ 质量状态（2026-11-18 / 5.1）：落库值 + 读时聚合结果。
    #   quality_state 是权威展示值（旧任务返回 unrecorded，不冒充 complete）。
    quality_status: Optional[str] = None
    quality_detail: Optional[Dict[str, Any]] = None
    unit_manifest: Optional[Dict[str, Any]] = None
    quality_state: Optional[str] = None
    quality_gaps: Optional[List[Dict[str, Any]]] = []
    quality_primary_action: Optional[str] = None
    quality_primary_action_label: Optional[str] = None
    quality_summary: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class JobListResponse(BaseModel):
    """任务列表响应"""
    jobs: List[JobResponse]
    total: int


class JobSubmitResponse(BaseModel):
    """任务提交响应"""
    job_id: str
    status: JobStatus = JobStatus.pending
    message: str = "任务已提交"
    existing_job: bool = False  # 是否为已有任务（URL去重命中）
    existing_status: Optional[str] = None  # 已有任务状态
    existing_title: Optional[str] = None  # 已有任务标题


# ============ AI模型配置模型 ============
class ModelConfigCreate(BaseModel):
    """添加/编辑模型请求体"""
    key: str = Field(..., description="模型唯一标识")
    name: str = Field(..., description="显示名称")
    engine: Optional[str] = Field("", description="引擎名（如 阿里云）；空=无引擎，直接显示名称")
    api_key: Optional[str] = Field(None, description="API密钥")
    endpoint: str = Field(..., description="API端点URL")
    model_id: Optional[str] = Field(None, description="API调用时的模型名")
    auth_type: str = Field("bearer", description="认证类型: bearer/direct/none")
    temperature: float = Field(0.3, description="温度参数")
    max_tokens: Optional[int] = Field(None, description="最大token数（留空=自动）")
    skip_ssl_verify: bool = Field(False, description="跳过SSL证书校验（自签名证书/IP直连的中转端点勾选）")


class ModelConfigResponse(BaseModel):
    """模型配置响应"""
    key: str
    name: str
    engine: str = ""
    endpoint: str
    model_id: Optional[str] = None
    auth_type: str = "bearer"
    temperature: float = 0.3
    max_tokens: int = 4096
    skip_ssl_verify: bool = False
    is_builtin: bool = False
    # api_key 不返回给前端（安全）


class ModelTestRequest(BaseModel):
    """模型测试请求"""
    key: str = Field(..., description="要测试的模型key")
    test_prompt: Optional[str] = Field("你好，请简短回复。", description="测试提示词")


class ModelTestResponse(BaseModel):
    """模型测试响应"""
    success: bool
    response: Optional[str] = None
    error: Optional[str] = None
    latency_ms: Optional[int] = None
    # 失败类别（network/auth/forbidden/model/rate_limit/quota/tls/server/no_key/unknown）：
    # 前端据此区分「网络不通 / 密钥无效 / 账号无权限 / 模型不存在 / 限流」并给出对应修法，
    # 避免所有失败都显示成同一句"连接失败"（2026-10-11）
    kind: Optional[str] = None
    # 可行动修法（一句话，直接来自服务端真实原因）
    hint: Optional[str] = None


# ============ 云端 ASR provider 配置（模型管理页「ASR 模型」域） ============
class AsrProviderUpsert(BaseModel):
    """新增/编辑云端 ASR provider 请求体"""
    key: str = Field("", description="唯一标识（仅新增时使用；编辑走路径参数，可留空）")
    name: str = Field(..., description="显示名称")
    engine: str = Field("cloud", description="引擎槽位: cloud（付费档）/ cloud_free（免费档）")
    api: str = Field("chat", description="请求姿势: chat / multipart / cloudflare / stepfun_sse / unisound_async（云知声异步转写）")
    endpoint: str = Field("", description="API 端点")
    api_key: Optional[str] = Field(None, description="API密钥（编辑时留空或含 **** = 不修改）")
    model: str = Field("", description="模型名")
    enabled: bool = Field(True, description="是否启用（停用后该 provider 不参与引擎路由）")
    concurrency: Optional[int] = Field(None, description="并发路数（留空/0=用槽位默认：付费 4 / 免费 8）")
    timeout: Optional[int] = Field(None, description="单次调用超时秒（留空/0=用全局默认）")
    rate_limit_qps: Optional[float] = Field(None, description="每秒最多发出的请求数（留空/0=不限速）")
    cooldown_seconds: Optional[int] = Field(None, description="收到 429 后全局暂停秒数（留空/0=默认 20）")
    max_retries: Optional[int] = Field(None, description="单片重试次数（留空/0=默认 3）")
    extra_json: str = Field("", description="额外请求体 JSON（unisound_async 用；file_id/model/format 自动生成）")
    sort_order: int = Field(100, description="槽位内优先级，小者先用")
    remark: str = Field("", description="备注（如密钥获取地址）")


class AsrSettingsUpdate(BaseModel):
    """转录默认设置（只提交要改的字段）"""
    default_engine: Optional[str] = Field(None, description="默认转录引擎: cloud/cloud_free/firered/local，或 engine::provider 指定具体服务商；空串=清除设置")
    whisper_model: Optional[str] = Field(None, description="默认 Whisper 档位: tiny/base/small/medium")
    whisper_device: Optional[str] = Field(None, description="转录设备: auto/cuda/cpu")


# ============ 联网检索配置（联网搜索管理页） ============
class WebSearchProviderPatch(BaseModel):
    """单个搜索后端的局部更新（只提交要改的字段）"""
    enabled: Optional[bool] = Field(None, description="是否参与检索（停用后链路跳过该级）")
    api_key: Optional[str] = Field(
        None, description="API Key（留空**或含 ****** = 不修改，防脱敏串回写覆盖真密钥）")
    clear_key: bool = Field(False, description="true = 删除已存 Key，回落到环境变量 / config.py")
    timeout: Optional[float] = Field(
        None, description="该后端单次超时秒（3~120；留空不改）")


class WebSearchConfigUpdate(BaseModel):
    """联网检索配置更新（只提交要改的字段）"""
    providers: Dict[str, WebSearchProviderPatch] = Field(
        default_factory=dict, description="按后端名局部更新：ollama / tavily / firecrawl")
    total_budget: Optional[float] = Field(
        None, description="整条链总预算秒（0 = 关闭预算；否则 5~300）")
    ddgs_enabled: Optional[bool] = Field(None, description="免 Key 的 DuckDuckGo 兜底是否参与")


class WebSearchTestRequest(BaseModel):
    """联网检索自检请求"""
    query: str = Field(..., description="测试关键词")
    provider: Optional[str] = Field(
        None, description="只测某一个后端；留空 = 跑完整链路（ollama/tavily/firecrawl/ddgs）")


# ============ 总结相关模型 ============
class SummaryTypeResponse(BaseModel):
    """总结类型响应"""
    key: str
    name: str
    desc: str
    icon: Optional[str] = None
    category: str = "general"


class SummaryOptionsResponse(BaseModel):
    """总结选项响应"""
    options: Dict[str, Any]


class ScenarioResponse(BaseModel):
    """场景预设响应"""
    key: str
    name: str
    summary_type: str
    tone: str
    format: str
    purpose: str


# ============ 导出相关模型 ============
class ExportRequest(BaseModel):
    """导出请求"""
    job_id: str = Field(..., description="任务ID")
    format: str = Field(..., description="导出格式: docx/pdf/html/txt")
    include_title: bool = Field(True, description="是否包含标题")
    # ★ 2026-10-11：指定导出哪一个总结版本（不传=当前最新版）。
    #   历史详情页可以查看任意历史版本，此前导出永远取 jobs.result_text（最新版），
    #   用户在 v1 界面上点导出拿到的却是 v2 —— 导出的"全部文本"和眼前看到的不一致。
    version: Optional[int] = Field(None, description="总结版本号；缺省导出当前最新版")


class BatchExportRequest(BaseModel):
    """批量导出请求（2026-10-29 升级：内容可选 + 文件夹结构 ZIP）。

    contents 取值：result / transcript / clean / raw / subtitle / audio / video / meta。
    只传 job_ids 时保持旧语义（仅结果、md），但 ZIP 结构改为「每任务一个文件夹」。
    """
    job_ids: List[str] = Field(..., description="任务ID列表，缺内容的任务会跳过并在清单注明")
    contents: List[str] = Field(default_factory=lambda: ['result'],
                                description="导出内容：result/transcript/clean/raw/subtitle/audio/video/meta")
    format: str = Field('md', description="结果格式：md/docx/pdf/html/txt（仅 result 生效）")
    confirm_large: bool = Field(False, description="媒体总量超限时，用户二次确认后置 true")


class BatchExportPreviewRequest(BaseModel):
    """批量导出预估：体积、各类内容可用数量、跳过项、文件夹名样例。"""
    job_ids: List[str]
    contents: List[str] = Field(default_factory=lambda: ['result'])
    format: str = Field('md')


class ExportResponse(BaseModel):
    """导出响应"""
    file_path: str
    file_name: str
    format: str


# ============ Socket.IO 事件数据模型 ============
class ContinueSummaryData(BaseModel):
    """用户确认继续总结"""
    job_id: str
    edited_text: Optional[str] = None


class CancelPreviewData(BaseModel):
    """用户取消预览"""
    job_id: str


class CancelJobData(BaseModel):
    """用户取消任务"""
    job_id: str


class EditTranscriptData(BaseModel):
    """编辑转录文本"""
    job_id: str
    text: str


# ============ 通用响应 ============
class SuccessResponse(BaseModel):
    success: bool = True
    message: str = "操作成功"
    data: Optional[Dict[str, Any]] = None


class ErrorResponse(BaseModel):
    success: bool = False
    error: str
