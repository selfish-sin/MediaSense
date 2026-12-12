<script setup>
/**
 * 云端 ASR 引擎管理（模型管理 → ASR 模型 → 云端 ASR）
 *
 * 视觉与交互沿用 AI 模型页既有约定：app-card / card-head-* / row-more-btn 全局类，
 * el-table + 「主操作 + 更多下拉」，窄窗口隐藏次要列（避免 Element Plus 裁切导致 fixed 列覆盖）。
 */
import { ref, reactive, computed, onMounted, onUnmounted, onActivated, onDeactivated } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { RefreshCcw, ArrowDown, Eye, EyeOff } from 'lucide-vue-next'
import { useAsrStore } from '../../stores/asrStore'
import { isDialogCancel } from '../../utils/errorNotice'
import { copyText } from '../../utils/clipboard'
import {
  UNISOUND_ENDPOINT, UNISOUND_MODEL, UNISOUND_OFFICIAL_JSON,
  parseUnisoundOfficialBody,
} from '../../utils/asrOfficialImport'

const asrStore = useAsrStore()

const dialogVisible = ref(false)
const dialogMode = ref('add')          // add / edit
const editingKey = ref('')
const showApiKey = ref(false)
const saving = ref(false)
const savingSettings = ref(false)
const testing = ref(false)
const testDialogVisible = ref(false)
const testResult = ref(null)
// 云知声官方 curl / JSON 原样粘贴入口（导入成功后清空，结果落到 form.extra_json）
const officialImportText = ref('')

// 默认引擎下拉：'' = 未手动指定（后端按可用性自动推荐，免费优先）
const engineChoice = ref('')

// 云端具体服务商动态来自后端 /api/asr/status（providers），只列启用且配置完整者；
// 「自动」仍由后端按槽位排序选，不在这里硬编码某一家
const cloudProviders = computed(() => (asrStore.providers || []).filter((p) => p.configured))
const localEngineOptions = computed(() =>
  (asrStore.local.engines || [])
    .slice()
    // Whisper 恒定排在链尾，与后端回退链语义一致
    .sort((a, b) => (a.key === 'local' ? 1 : 0) - (b.key === 'local' ? 1 : 0))
    .map((e) => ({ label: `${e.name}（${e.key}）${e.ready ? '' : ' · 未就绪'}`, value: e.key })))
const ENGINE_GROUPS = computed(() => {
  const group = (engine) => cloudProviders.value
    .filter((p) => p.engine === engine)
    .map((p) => ({ label: `${p.name}（${p.key}）`, value: `${engine}::${p.key}` }))
  return [
    { label: '自动', options: [{ label: '自动（免费优先）', value: '' }] },
    { label: '云端 · 免费', options: [
      { label: '自动（免费槽位首选）', value: 'cloud_free' }, ...group('cloud_free'),
    ] },
    { label: '云端 · 收费', options: [
      { label: '自动（收费槽位首选）', value: 'cloud' }, ...group('cloud'),
    ] },
    { label: '本地', options: localEngineOptions.value },
  ]
})

// 云端的两个槽位（费用标识由后端给：cloud=收费 / cloud_free=免费）
const ENGINE_SLOTS = [
  { label: '收费槽位（cloud）', value: 'cloud' },
  { label: '免费槽位（cloud_free）', value: 'cloud_free' },
]

const API_POSTURES = [
  { label: 'chat（chat/completions 音频多模态）', value: 'chat' },
  { label: 'multipart（/audio/transcriptions）', value: 'multipart' },
  { label: 'cloudflare（Workers AI：JSON + base64）', value: 'cloudflare' },
  { label: 'stepfun_sse（自建 SSE 事件流接口）', value: 'stepfun_sse' },
  { label: 'unisound_async（云知声 U2-ASR：上传→异步任务→轮询）', value: 'unisound_async' },
  { label: 'teleai_async（天翼星辰 largeFileTrans：公网 file_link→提交→回查）', value: 'teleai_async' },
]

// 快捷模板：只放"用现有两种请求姿势真的能跑通"的服务商，避免给用户假配置
const PROVIDER_PRESETS = [
  {
    label: '小米 MiMo（付费）', name: '小米 MiMo-ASR', engine: 'cloud', api: 'chat',
    endpoint: 'https://api.xiaomimimo.com/v1/chat/completions', model: 'mimo-v2.5-asr',
    remark: '¥0.5/小时，术语最准；密钥：https://platform.xiaomimimo.com/',
  },
  {
    label: '硅基流动 XingChen（免费）', name: '硅基流动 XingChen（免费）', engine: 'cloud_free', api: 'multipart',
    endpoint: 'https://api.siliconflow.cn/v1/audio/transcriptions',
    model: 'XingChenAGI/XingChenASR-V3.2-Ultra',
    remark: '限时免费，简单视频够用；密钥：https://cloud.siliconflow.cn/account/ak',
  },
  {
    label: 'OpenAI Whisper', name: 'OpenAI Whisper', engine: 'cloud', api: 'multipart',
    endpoint: 'https://api.openai.com/v1/audio/transcriptions', model: 'whisper-1',
    remark: '$0.006/分钟；密钥：https://platform.openai.com/api-keys',
  },
  {
    label: 'Groq Whisper（免费）', name: 'Groq Whisper（免费）', engine: 'cloud_free', api: 'multipart',
    endpoint: 'https://api.groq.com/openai/v1/audio/transcriptions',
    model: 'whisper-large-v3-turbo',
    remark: '免费 2000 次/天、8 小时音频/天，单文件 ≤25MB；密钥：https://console.groq.com/keys',
  },
  {
    label: '云知声 U2-ASR（异步转写）', name: '云知声 U2-ASR', engine: 'cloud', api: 'unisound_async',
    endpoint: UNISOUND_ENDPOINT, model: UNISOUND_MODEL,
    remark: '按量计费；端点填服务根地址 /v1（程序自动拼 files/upload 与 audio/asr/tasks）；密钥：https://maas.unisound.com/admin/project/api-key',
  },
  {
    label: '天翼星辰 largeFileTrans（异步转写）', name: '天翼星辰 ASR', engine: 'cloud', api: 'teleai_async',
    endpoint: 'https://api-maas.teleai.com.cn/aipaas/voice/v1/tts/largeFileTrans', model: '2202034',
    remark: '算法 2202034；只收公网 file_link，需在「额外请求体」填 file_link_base 与 serve_dir（本机 http.server + cloudflared 隧道）；回查地址由提交响应动态给出；5 QPS 填到下方 QPS 限流',
    extra_json: '{\n  "file_link_base": "https://你的公网基址",\n  "serve_dir": "D:/projects/youtube_tool_v2/backend/data/asr_public"\n}',
  },
]

const form = reactive({
  key: '',
  name: '',
  engine: 'cloud',
  api: 'chat',
  endpoint: '',
  api_key: '',
  model: '',
  enabled: true,
  sort_order: 100,
  remark: '',
  // unisound_async：可粘贴官方建任务 JSON（file_id/model/format 由程序生成并覆盖）
  extra_json: '',
  // 限流与重试（2026-10-21 可管理）：留空或 0 = 用槽位/全局默认
  concurrency: null,
  timeout: null,
  rate_limit_qps: null,
  cooldown_seconds: null,
  max_retries: null,
})

const engineStatusText = computed(() => {
  const value = asrStore.recommendedEngine || ''
  const i = value.indexOf('::')
  if (i >= 0) {
    const engine = value.slice(0, i)
    const key = value.slice(i + 2)
    const provider = (asrStore.providers || []).find((p) => p.key === key)
    return `${provider?.name || key}（${asrStore.ENGINE_LABELS[engine] || engine}）`
  }
  return asrStore.ENGINE_LABELS[value] || value || '未知'
})
// 显式选了默认但实际已降级（服务商停用/未配置/密钥失效）→ 必须可见，不能假装还在用
const defaultDegraded = computed(() => {
  const chosen = asrStore.settings.default_engine || ''
  return Boolean(chosen) && chosen !== asrStore.recommendedEngine
})

function applyPreset(p) {
  form.name = p.name
  form.engine = p.engine
  form.api = p.api
  form.endpoint = p.endpoint
  form.model = p.model
  form.remark = p.remark
  form.extra_json = p.extra_json || ''
  if (!form.key) form.key = deriveKey(p.model)
}

function copyOfficialJson() {
  return copyText(UNISOUND_OFFICIAL_JSON)
}

function importOfficialJson() {
  const result = parseUnisoundOfficialBody(officialImportText.value)
  if (!result.ok) {
    ElMessage.error(result.error)
    return
  }
  // 只认云知声这一份官方格式：姿势/端点/模型一次落对，用户不用再判断 chat 还是别的。
  form.api = 'unisound_async'
  form.engine = 'cloud'
  form.endpoint = UNISOUND_ENDPOINT
  form.model = UNISOUND_MODEL
  if (!form.name.trim()) form.name = '云知声 U2-ASR'
  if (!form.key.trim()) form.key = deriveKey(UNISOUND_MODEL)
  form.extra_json = result.json
  officialImportText.value = ''
  ElMessage.success('已导入官方请求体；file_id/model/format 等仍由程序生成')
}

function deriveKey(text) {
  return String(text || 'asr-engine')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 32) || 'asr-engine'
}

function openAddDialog() {
  dialogMode.value = 'add'
  editingKey.value = ''
  showApiKey.value = false
  Object.assign(form, {
    key: '', name: '', engine: 'cloud', api: 'chat', endpoint: '',
    api_key: '', model: '', enabled: true, sort_order: 100, remark: '', extra_json: '',
    concurrency: null, timeout: null, rate_limit_qps: null,
    cooldown_seconds: null, max_retries: null,
  })
  dialogVisible.value = true
}

function openEditDialog(row) {
  dialogMode.value = 'edit'
  editingKey.value = row.key
  showApiKey.value = false
  Object.assign(form, {
    key: row.key,
    name: row.name,
    engine: row.engine,
    api: row.api,
    endpoint: row.endpoint,
    api_key: '',   // ★ 不回填密钥：留空 = 不修改（防脱敏串回写覆盖真密钥）
    model: row.model || '',
    enabled: !!row.enabled,
    sort_order: row.sort_order ?? 100,
    remark: row.remark || '',
    extra_json: row.extra_json || '',
    // null 表示用默认；数字原样回填
    concurrency: row.concurrency ?? null,
    timeout: row.timeout ?? null,
    rate_limit_qps: row.rate_limit_qps ?? null,
    cooldown_seconds: row.cooldown_seconds ?? null,
    max_retries: row.max_retries ?? null,
  })
  if (row.key_broken) {
    ElMessage.warning(`「${row.name}」的密钥已失效（被脱敏串污染），请重新粘贴真实密钥后保存`)
  }
  dialogVisible.value = true
}

async function handleSubmit() {
  if (!form.name.trim()) { ElMessage.warning('请填写名称'); return }
  if (!form.endpoint.trim()) { ElMessage.warning('请填写端点地址'); return }
  saving.value = true
  try {
    if (dialogMode.value === 'add') {
      if (!form.key.trim()) { form.key = deriveKey(form.model || form.name) }
      await asrStore.addProvider({ ...form })
      ElMessage.success('云端 ASR 引擎已添加')
    } else {
      await asrStore.updateProvider(editingKey.value, { ...form })
      ElMessage.success('云端 ASR 引擎已更新')
    }
    dialogVisible.value = false
  } catch (err) {
    ElMessage.error(err.message)
  } finally {
    saving.value = false
  }
}

function rowToPayload(row, overrides = {}) {
  return {
    key: row.key,
    name: row.name,
    engine: row.engine,
    api: row.api,
    endpoint: row.endpoint,
    api_key: '',   // 留空 = 后端保留原密钥
    model: row.model || '',
    enabled: !!row.enabled,
    sort_order: row.sort_order ?? 100,
    remark: row.remark || '',
    extra_json: row.extra_json || '',
    // 限流/重试原样回传（null = 用默认）；否则开关启用状态时会把这些配置清空
    concurrency: row.concurrency ?? null,
    timeout: row.timeout ?? null,
    rate_limit_qps: row.rate_limit_qps ?? null,
    cooldown_seconds: row.cooldown_seconds ?? null,
    max_retries: row.max_retries ?? null,
    ...overrides,
  }
}

async function handleToggleEnabled(row, value) {
  try {
    await asrStore.updateProvider(row.key, rowToPayload(row, { enabled: value }))
    ElMessage.success(value ? `已启用「${row.name}」` : `已停用「${row.name}」`)
  } catch (err) {
    ElMessage.error(err.message)
    // 失败回滚开关显示（否则 UI 会与后端状态不一致，形成"假启用"）
    row.enabled = !value
  }
}

async function handleDelete(row) {
  try {
    await ElMessageBox.confirm(
      `确认删除云端 ASR 引擎「${row.name}」？删除后该槽位将改用下一个可用引擎。`,
      '提示', { type: 'warning' },
    )
    await asrStore.deleteProvider(row.key)
    ElMessage.success('已删除')
  } catch (err) {
    if (!isDialogCancel(err)) ElMessage.error(err?.message || err)
  }
}

function handleRowCommand(cmd, row) {
  if (cmd === 'test') { handleTest(row); return }
  if (cmd === 'delete') { handleDelete(row); return }
}

async function handleTest(row) {
  testing.value = true
  testResult.value = null
  testDialogVisible.value = true
  try {
    const res = await asrStore.testProvider(row.key)
    testResult.value = { ...res, name: row.name }
    if (res.success) {
      ElMessage.success(`「${row.name}」链路正常 (${res.latency_ms}ms)`)
    } else {
      ElMessage.error(`「${row.name}」测试失败`)
    }
  } catch (err) {
    testResult.value = { success: false, error: err.message, name: row.name }
    ElMessage.error(err.message)
  } finally {
    testing.value = false
  }
}

async function handleEngineChange(value) {
  savingSettings.value = true
  try {
    await asrStore.saveSettings({ default_engine: value })
    ElMessage.success(value ? '默认转录引擎已保存' : '已恢复自动推荐')
  } catch (err) {
    engineChoice.value = asrStore.settings.default_engine || ''
    ElMessage.error(err.message)
  } finally {
    savingSettings.value = false
  }
}

async function reload() {
  await asrStore.loadOverview()
  if (asrStore.error) ElMessage.error(`加载失败：${asrStore.error}`)
}

// 窄窗口（< 1240px）隐藏次要列：全列宽约 990px，低于该宽度时 Element Plus 会裁切
// 超出部分并让 fixed 操作列覆盖相邻列（视觉重叠）
const COMPACT_WIDTH = 1240
const isCompact = ref(window.innerWidth < COMPACT_WIDTH)
function updateCompact() {
  isCompact.value = window.innerWidth < COMPACT_WIDTH
}

onMounted(async () => {
  window.addEventListener('resize', updateCompact)
  await asrStore.loadOverview()
  engineChoice.value = asrStore.settings.default_engine || ''
})
// ★ 模型管理页被 keep-alive 缓存，切走不卸载 → resize 监听要跟着失活走，
//   否则每次窗口缩放都会对不可见的面板重算紧凑布局。
onActivated(() => window.addEventListener('resize', updateCompact))
onDeactivated(() => window.removeEventListener('resize', updateCompact))
onUnmounted(() => window.removeEventListener('resize', updateCompact))
</script>

<template>
  <div>
    <!-- 默认转录引擎（工作台默认值来源） -->
    <el-card class="app-card" shadow="never" style="margin-bottom: 16px;">
      <div class="card-head-row">
        <span class="wb-card-title">默认转录引擎</span>
        <span class="card-head-hint">工作台提交任务时的默认引擎；此处设置优先于"免费优先"自动推荐</span>
      </div>
      <div style="display: flex; align-items: center; gap: 12px; flex-wrap: wrap; margin-top: 12px;">
        <el-select
          v-model="engineChoice"
          style="width: 320px;"
          :loading="savingSettings"
          @change="handleEngineChange"
        >
          <el-option-group v-for="g in ENGINE_GROUPS" :key="g.label" :label="g.label">
            <el-option v-for="o in g.options" :key="o.value" :label="o.label" :value="o.value" />
          </el-option-group>
        </el-select>
        <el-tag type="info" effect="plain">当前生效：{{ engineStatusText }}</el-tag>
        <el-tag v-if="asrStore.settings.default_engine" type="success" effect="plain">已手动指定</el-tag>
        <el-tag v-if="defaultDegraded" type="warning" effect="plain">所选不可用，已降级</el-tag>
        <span v-else-if="!asrStore.settings.default_engine" class="card-head-hint">未手动指定，按可用性自动推荐</span>
      </div>
      <p class="adv-field-hint" style="margin-top: 8px;">
        「自动（免费优先）」= 不手动指定：免费云端可用就用免费云端，否则本地 Whisper，绝不自动用付费。
        指定某家后，失败按回退链降级（云端收费 → 云端免费 → 本地 FireRedASR → 本地 Whisper），成本只降不升。
      </p>
    </el-card>

    <!-- 云端引擎列表 -->
    <el-card class="app-card" shadow="never">
      <div class="card-head-row">
        <span class="wb-card-title">云端 ASR 引擎</span>
        <span class="card-head-hint">默认选「自动」时取该槽位优先级最小且已启用者；也可在上方直接指定某一家</span>
        <div class="card-head-actions">
          <el-button size="small" :icon="RefreshCcw" :loading="asrStore.loading" @click="reload">刷新</el-button>
          <el-button size="small" type="primary" @click="openAddDialog">添加引擎</el-button>
        </div>
      </div>

      <el-alert
        v-if="asrStore.error"
        type="error"
        show-icon
        :closable="false"
        style="margin-top: 12px;"
        :title="`加载失败：${asrStore.error}`"
      />
      <el-table
        v-else
        :data="asrStore.providers"
        v-loading="asrStore.loading"
        stripe
        style="width: 100%; margin-top: 12px;"
      >
        <el-table-column label="名称" min-width="180" show-overflow-tooltip>
          <template #default="{ row }">
            <div style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap;">
              <span>{{ row.name }}</span>
              <el-tag v-if="row.runtime" type="success" size="small" effect="plain">正在使用</el-tag>
              <el-tag v-if="row.is_builtin" type="info" size="small" effect="plain">内置</el-tag>
              <el-tag v-if="row.key_broken" type="danger" size="small" effect="plain">密钥无效</el-tag>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="槽位" min-width="110">
          <template #default="{ row }">
            <!-- 收费标识单点在后端（provider.fee）：前端只显示，不按 engine 名推断 -->
            <el-tag :type="row.fee === '免费' ? 'success' : 'warning'" size="small" effect="plain">
              {{ row.fee === '免费' ? '免费槽位' : '收费槽位' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="endpoint" label="端点" min-width="220" show-overflow-tooltip />
        <el-table-column v-if="!isCompact" prop="model" label="模型" min-width="150" show-overflow-tooltip />
        <el-table-column v-if="!isCompact" label="请求姿势" min-width="110">
          <template #default="{ row }">
            <span class="mono-tag">{{ row.api }}</span>
          </template>
        </el-table-column>
        <!-- 实际生效并发 + 限流画像（值来自后端 effective/throttle，不在前端推算默认） -->
        <el-table-column v-if="!isCompact" label="并发 / 限流" min-width="150">
          <template #default="{ row }">
            <span class="mono-tag">{{ row.effective?.concurrency ?? '-' }} 路</span>
            <el-tag
              v-if="(row.throttle?.cooldown_remaining || 0) > 0"
              type="warning" size="small" effect="plain" style="margin-left: 6px;"
            >
              冷却 {{ row.throttle.cooldown_remaining }}s
            </el-tag>
            <el-tag
              v-else-if="(row.throttle?.rate_limited || 0) > 0"
              type="danger" size="small" effect="plain" style="margin-left: 6px;"
            >
              429 × {{ row.throttle.rate_limited }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column v-if="!isCompact" label="密钥" min-width="100">
          <template #default="{ row }">
            <el-tag v-if="row.key_broken" type="danger" size="small" effect="plain">需重填</el-tag>
            <el-tag v-else-if="row.has_key" type="success" size="small" effect="plain">已配置</el-tag>
            <el-tag v-else type="danger" size="small" effect="plain">未配置</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="启用" width="80" align="center">
          <template #default="{ row }">
            <el-switch
              :model-value="row.enabled"
              size="small"
              @update:model-value="(v) => handleToggleEnabled(row, v)"
            />
          </template>
        </el-table-column>
        <!-- 操作列：编辑常显，「更多」下拉收纳测试连接/删除，避免窄窗口下覆盖相邻列 -->
        <el-table-column label="操作" min-width="130" fixed="right">
          <template #default="{ row }">
            <el-button size="small" link type="primary" @click="openEditDialog(row)">编辑</el-button>
            <el-dropdown class="row-more-dropdown" trigger="click" @command="(cmd) => handleRowCommand(cmd, row)">
              <el-button size="small" link class="row-more-btn">
                更多<el-icon class="row-more-arrow"><ArrowDown /></el-icon>
              </el-button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item command="test">测试连接</el-dropdown-item>
                  <el-dropdown-item divided command="delete" :disabled="row.is_builtin">删除</el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
          </template>
        </el-table-column>
        <template #empty>
          <el-empty description="还没有云端 ASR 引擎">
            <el-button type="primary" @click="openAddDialog">添加云端 ASR 引擎</el-button>
          </el-empty>
        </template>
      </el-table>
    </el-card>

    <!-- 添加/编辑引擎弹窗 -->
    <el-dialog
      v-model="dialogVisible"
      :title="dialogMode === 'add' ? '添加云端 ASR 引擎' : '编辑云端 ASR 引擎'"
      width="560px"
    >
      <el-form :model="form" label-width="92px">
        <el-form-item v-if="dialogMode === 'add'" label="快捷模板">
          <div style="display: flex; flex-wrap: wrap; gap: 6px;">
            <el-tag
              v-for="p in PROVIDER_PRESETS"
              :key="p.label"
              size="small"
              effect="plain"
              style="cursor: pointer;"
              @click="applyPreset(p)"
            >{{ p.label }}</el-tag>
          </div>
        </el-form-item>
        <el-form-item label="标识" required>
          <el-input v-model="form.key" :disabled="dialogMode === 'edit'" placeholder="唯一标识，如 my-relay（小写字母/数字/-/_）" />
        </el-form-item>
        <el-form-item label="名称" required>
          <el-input v-model="form.name" placeholder="显示名称，如 小米 MiMo-ASR" />
        </el-form-item>
        <el-form-item label="引擎槽位">
          <el-select v-model="form.engine" style="width: 100%;">
            <el-option v-for="o in ENGINE_SLOTS" :key="o.value" :label="o.label" :value="o.value" />
          </el-select>
          <p class="adv-field-hint">决定它在回退链中的位置：收费槽位（cloud）失败可降免费槽位；免费槽位绝不升级收费。</p>
        </el-form-item>
        <el-form-item label="请求姿势">
          <el-select v-model="form.api" style="width: 100%;">
            <el-option v-for="o in API_POSTURES" :key="o.value" :label="o.label" :value="o.value" />
          </el-select>
          <p class="adv-field-hint">
            音频模型走 chat/completions 选 chat；OpenAI 兼容转写接口（Groq / 硅基等）选 multipart；
            Cloudflare Workers AI 选 cloudflare（模型名拼在端点路径里）；
            自建 SSE 事件流接口选 stepfun_sse（兼容原阶跃 SSE 协议）。
            厂商原生协议（如百炼 DashScope 原生格式）暂不支持，需其 OpenAI 兼容端点。
          </p>
        </el-form-item>
        <el-form-item label="端点" required>
          <el-input v-model="form.endpoint" placeholder="https://api.example.com/v1/chat/completions" />
        </el-form-item>
        <el-form-item label="模型名">
          <el-input v-model="form.model" placeholder="如 mimo-v2.5-asr / whisper-1" />
        </el-form-item>
        <el-form-item label="API Key">
          <el-input
            v-model="form.api_key"
            :type="showApiKey ? 'text' : 'password'"
            :placeholder="dialogMode === 'edit' ? '留空 = 保持原密钥' : 'API 密钥'"
          >
            <template #suffix>
              <el-icon v-if="!showApiKey" style="cursor: pointer;" @click="showApiKey = true"><Eye /></el-icon>
              <el-icon v-else style="cursor: pointer;" @click="showApiKey = false"><EyeOff /></el-icon>
            </template>
          </el-input>
          <p v-if="dialogMode === 'edit'" class="adv-field-hint">
            编辑时留空表示不修改原密钥；含星号的密钥无效，需重新粘贴真实密钥
          </p>
          <p v-if="form.api === 'teleai_async'" class="adv-field-hint">
            天翼星辰支持多账号：多个 Key 用逗号 / 分号 / 换行分隔，每个转写任务轮询取一个；
            QPS 上限填两账号之和（如两个 5 QPS 账号填 10）
          </p>
        </el-form-item>
        <!-- 限流与重试（2026-10-21）：MiMo 16 路叠打实测 568 次 429，参数改为可按 provider 管理 -->
        <el-divider content-position="left">限流与重试（留空或 0 = 用默认）</el-divider>
        <el-form-item label="并发路数">
          <el-input-number v-model="form.concurrency" :min="0" :max="16" controls-position="right" />
          <span class="adv-field-hint" style="margin-left: 6px;">
            默认：收费槽位 4 路 / 免费槽位 8 路
          </span>
        </el-form-item>
        <el-form-item label="单次超时">
          <el-input-number v-model="form.timeout" :min="0" :max="600" :step="10" controls-position="right" />
          <span class="adv-field-hint" style="margin-left: 6px;">秒；默认 180</span>
        </el-form-item>
        <el-form-item label="QPS 上限">
          <el-input-number v-model="form.rate_limit_qps" :min="0" :max="50" :step="0.5" controls-position="right" />
          <span class="adv-field-hint" style="margin-left: 6px;">
            QPS，所有分片共享令牌桶；0 = 不限速（只受并发数约束）
          </span>
        </el-form-item>
        <el-form-item label="429 冷却">
          <el-input-number v-model="form.cooldown_seconds" :min="0" :max="600" :step="5" controls-position="right" />
          <span class="adv-field-hint" style="margin-left: 6px;">
            秒；收到 429 后该 provider 全局暂停，防同步重试风暴；默认 20
          </span>
        </el-form-item>
        <el-form-item label="重试次数">
          <el-input-number v-model="form.max_retries" :min="0" :max="10" controls-position="right" />
          <span class="adv-field-hint" style="margin-left: 6px;">默认 3；退避带抖动并优先读 Retry-After</span>
        </el-form-item>
        <el-form-item label="优先级">
          <el-input-number v-model="form.sort_order" :min="0" :max="9999" controls-position="right" />
          <span style="font-size: 11px; color: #909399; margin-left: 6px;">同槽位内数字越小越先用</span>
        </el-form-item>
        <el-form-item v-if="form.api === 'unisound_async'" label="额外请求体">
          <div style="display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 6px;">
            <el-button size="small" text @click="copyOfficialJson">复制官方示例 JSON</el-button>
          </div>
          <el-input
            v-model="officialImportText"
            type="textarea"
            :rows="3"
            placeholder="从官方文档粘贴整段 curl（含 --data），或只粘贴 JSON 对象"
          />
          <div style="margin: 6px 0;">
            <el-button size="small" type="primary" plain @click="importOfficialJson">导入到表单</el-button>
          </div>
          <el-input
            v-model="form.extra_json"
            type="textarea"
            :rows="5"
            placeholder='{"enable_itn": true, "enable_speaker": false, "hotwords": ["元宇宙"], "context": "可选背景"}'
          />
          <div style="font-size: 11px; color: #909399; line-height: 1.5;">
            导入后自动设为 <code>unisound_async</code> + 官方端点/模型；
            <code>file_id / model / format / sample_rate / channel</code>
            由程序生成并覆盖示例值，留空即只用默认参数。
          </div>
        </el-form-item>
        <el-form-item v-if="form.api === 'teleai_async'" label="额外请求体">
          <el-input
            v-model="form.extra_json"
            type="textarea"
            :rows="5"
            placeholder='{"file_link_base": "https://你的公网基址", "serve_dir": "本机被托管的目录"}'
          />
          <div style="font-size: 11px; color: #909399; line-height: 1.5;">
            <code>file_link_base</code>＝公网可访问基址（本机 http.server + cloudflared 隧道 / 对象存储桶域名）；
            <code>serve_dir</code>＝该基址映射的本机目录。程序把分片复制成随机文件名放到该目录、转写完即删。
            可选透传 <code>hotwords / enable_itn / enable_s2t / enable_sd</code> 等；
            <code>req_id / file_link / enable_callback / return_mode</code> 由程序强制覆盖。回查地址由提交响应动态给出，不用填。
          </div>
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="form.remark" type="textarea" :rows="2" placeholder="如密钥获取地址、计费说明" />
        </el-form-item>
        <el-form-item label="启用">
          <el-switch v-model="form.enabled" />
          <span style="font-size: 11px; color: #909399; margin-left: 8px;">停用后该引擎不参与路由</span>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="handleSubmit">
          {{ dialogMode === 'add' ? '添加' : '保存' }}
        </el-button>
      </template>
    </el-dialog>

    <!-- 测试连接结果 -->
    <el-dialog v-model="testDialogVisible" title="测试连接" width="520px">
      <div v-if="testing" style="text-align: center; padding: 24px;">
        <el-icon class="is-loading" style="font-size: 20px;"><RefreshCcw /></el-icon>
        <p class="adv-field-hint" style="margin-top: 8px;">正在用 2 秒探测音频真实调用一次…</p>
      </div>
      <template v-else-if="testResult">
        <el-alert
          :type="testResult.success ? 'success' : 'error'"
          show-icon
          :closable="false"
          :title="testResult.success ? `链路正常（${testResult.latency_ms}ms）` : `测试失败（${testResult.latency_ms}ms）`"
        />
        <div v-if="testResult.success" style="margin-top: 12px;">
          <p class="adv-field-hint">{{ testResult.note }}</p>
          <p class="adv-field-hint">端点：{{ testResult.endpoint }}</p>
          <p class="adv-field-hint">模型：{{ testResult.model || '（未填写）' }} · 请求姿势：{{ testResult.api }}</p>
          <p v-if="testResult.text" style="margin-top: 8px;">返回文本：{{ testResult.text }}</p>
        </div>
        <div v-else style="margin-top: 12px;">
          <p style="color: var(--el-color-danger); word-break: break-all;">{{ testResult.error }}</p>
        </div>
      </template>
    </el-dialog>
  </div>
</template>
