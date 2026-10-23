<script setup>
/**
 * 联网检索管理（2026-10-23）
 *
 * 为什么有这一页：2026-10-23 11:41 追问「联网」失败，日志里真实原因是链编排——
 * Ollama 抖动卡满 20s 吃掉 25s 总预算的 80%，Tavily 只剩 5s 也超时，Firecrawl 与
 * 免 Key 的 DuckDuckGo 一次都没发出去就被判「未尝试」。用户在界面上只看到一句失败
 * 文案，既不知道是哪一级、也改不了超时/预算。这一页把链路的 Key 来源、启用状态、
 * 超时、总预算和最近 20 次检索结果全部摊开，并提供单后端 / 整链自检。
 */
import { computed, onActivated, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { AlertTriangle, History, RefreshCw, Search } from 'lucide-vue-next'
import { webSearchApi } from '../utils/api'
import {
  chainLabel, fairSliceSeconds, httpLevelCount, keySourceLabel, providerStateTag,
  testResultSummary, worstCaseSeconds,
} from '../utils/webSearchConfig'

const loading = ref(false)
const saving = ref(false)
const config = ref(null)
const loadError = ref('')

const testing = ref(false)
const testQuery = ref('')
const testProvider = ref('')
const testResult = ref(null)

// Key 只存"用户本次新输入的"：脱敏串回填再提交有覆盖真 Key 的风险（后端也做了双保险）
const form = reactive({
  keys: {},
  timeouts: {},
  enabled: {},
  budget: 25,
  ddgsEnabled: true,
})

const providers = computed(() => config.value?.providers || [])
const chain = computed(() => config.value?.chain || [])
const recent = computed(() => config.value?.recent || [])
// 切片分母只算 HTTP 级：DDGS 走独立兜底预留（实测 13s+，按切片永远来不及）
const httpLevels = computed(() => httpLevelCount(chain.value))
const ddgsReserve = computed(() => {
  const ddgs = config.value?.ddgs
  return ddgs?.enabled && ddgs?.available ? Number(config.value?.ddgs_reserve || 0) : 0
})
const sliceSeconds = computed(() => fairSliceSeconds(form.budget, httpLevels.value))
const worstSeconds = computed(() => worstCaseSeconds(form.budget, ddgsReserve.value))
const hasAnyBackend = computed(() => chain.value.length > 0)

function syncForm(payload, { keepTypedKeys = true } = {}) {
  const nextKeys = {}
  const nextTimeouts = {}
  const nextEnabled = {}
  for (const p of payload.providers || []) {
    // 默认保留用户已输入但未保存的 Key：自检/切页回来会触发刷新，
    // 无条件清空会把用户刚粘贴的 Key 默默抹掉（2026-10-23 自检发现的体验坑）。
    nextKeys[p.key] = keepTypedKeys ? (form.keys[p.key] || '') : ''
    nextTimeouts[p.key] = p.timeout
    nextEnabled[p.key] = p.enabled
  }
  form.keys = nextKeys
  form.timeouts = nextTimeouts
  form.enabled = nextEnabled
  form.budget = payload.total_budget
  form.ddgsEnabled = payload.ddgs?.enabled !== false
}

async function loadConfig({ silent = false } = {}) {
  if (!silent) loading.value = true
  try {
    const payload = await webSearchApi.getConfig()
    config.value = payload
    syncForm(payload)
    loadError.value = ''
  } catch (error) {
    loadError.value = `读取联网检索配置失败：${error.message}`
    if (!silent) ElMessage.error(loadError.value)
  } finally {
    loading.value = false
  }
}

// 首次挂载会同时触发 onActivated：用标志跳过那次重复请求（切回来才静默补拉）
let mountedDone = false
onMounted(async () => {
  await loadConfig()
  mountedDone = true
})
onActivated(() => {
  if (mountedDone) loadConfig({ silent: true })
})

async function saveConfig() {
  saving.value = true
  try {
    const body = { providers: {}, ddgs_enabled: form.ddgsEnabled, total_budget: form.budget }
    for (const p of providers.value) {
      const patch = { enabled: form.enabled[p.key], timeout: form.timeouts[p.key] }
      const typed = (form.keys[p.key] || '').trim()
      if (typed) patch.api_key = typed
      body.providers[p.key] = patch
    }
    const payload = await webSearchApi.saveConfig(body)
    config.value = payload
    syncForm(payload, { keepTypedKeys: false })   // 已入库，输入框可以清空
    ElMessage.success('联网检索配置已保存（立即生效，无需重启）')
  } catch (error) {
    ElMessage.error(`保存失败：${error.message}`)
  } finally {
    saving.value = false
  }
}

async function clearKey(provider) {
  try {
    await ElMessageBox.confirm(
      `删除「${provider.name}」已保存的 Key？删除后会回落到环境变量 / config.py 里的配置。`,
      '清除 Key',
      { confirmButtonText: '清除', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return  // 取消不是错误
  }
  try {
    const payload = await webSearchApi.saveConfig({
      providers: { [provider.key]: { clear_key: true } },
    })
    config.value = payload
    syncForm(payload, { keepTypedKeys: false })
    ElMessage.success('已清除，回落到下一层配置')
  } catch (error) {
    ElMessage.error(`清除失败：${error.message}`)
  }
}

async function runTest(providerKey = '') {
  const query = (testQuery.value || '').trim()
  if (!query) {
    ElMessage.warning('请先输入一个测试关键词（用你真实想问的问题更有参考价值）')
    return
  }
  testing.value = true
  testProvider.value = providerKey
  testResult.value = null
  try {
    testResult.value = await webSearchApi.test(query, providerKey)
  } catch (error) {
    testResult.value = {
      ok: false, provider: providerKey, elapsed: 0, sources: [],
      error: `请求失败：${error.message}`,
    }
  } finally {
    testing.value = false
    loadConfig({ silent: true })   // 自检会进 recent 列表，顺手刷新
  }
}

const testSummary = computed(() => testResultSummary(testResult.value))

// 代理探测结果（后端随配置一起返回）。连不上时所有 HTTP 后端必然全挂，
// 必须在第一屏说清楚，而不是等用户点自检才看到一串「All connection attempts failed」。
const proxyTag = computed(() => {
  const s = config.value?.proxy_status
  if (!s || !s.configured) {
    return { text: '直连', type: 'info', detail: s?.detail || '未配置代理' }
  }
  return s.reachable
    ? { text: '可连接', type: 'success', detail: s.detail }
    : { text: '连不上', type: 'danger', detail: s.detail }
})

function formatTime(value) {
  return value || '-'
}
</script>

<template>
  <div class="page-container ws-page">
    <div class="page-header">
      <div class="page-header-text">
        <h2 class="page-title">联网检索</h2>
        <p class="page-subtitle">
          追问的「联网」与深度研究共用这一条链；配置保存后立即生效，无需重启服务。
        </p>
      </div>
      <div class="page-header-actions">
        <el-button :loading="loading" @click="loadConfig()">
          <el-icon><RefreshCw /></el-icon>刷新
        </el-button>
        <el-button type="primary" :loading="saving" @click="saveConfig">
          保存配置
        </el-button>
      </div>
    </div>

    <el-alert v-if="loadError" :title="loadError" type="error" :closable="false" show-icon />
    <el-alert
      v-else-if="config?.proxy_status?.reachable === false"
      :title="`代理连不上：${config.proxy_status.detail}`"
      type="error" :closable="false" show-icon
    />
    <el-alert
      v-else-if="config && !hasAnyBackend"
      title="当前没有任何可用的搜索后端：配一个 Key，或确认 DuckDuckGo 兜底是否被停用"
      type="warning" :closable="false" show-icon
    />

    <section class="ws-section" v-loading="loading">
      <div class="ws-section-head">
        <div>
          <h3>当前链路</h3>
          <p>{{ chainLabel(chain) }}</p>
        </div>
        <div class="ws-chain-pills">
          <span v-for="key in chain" :key="key" class="ws-pill">{{ key }}</span>
          <span v-if="!chain.length" class="ws-pill ws-pill-empty">空</span>
        </div>
      </div>
      <div class="ws-metrics">
        <div>
          <strong>{{ form.budget > 0 ? `${form.budget}s` : '未设上限' }}</strong>
          <span>整链总预算</span>
        </div>
        <div>
          <strong>{{ sliceSeconds ? `≈ ${sliceSeconds.toFixed(1)}s` : '各自默认' }}</strong>
          <span>每级约分到</span>
        </div>
        <div>
          <strong>{{ worstSeconds ? `${worstSeconds}s` : '不确定' }}</strong>
          <span>最坏等待{{ ddgsReserve ? `（含兜底 ${ddgsReserve}s）` : '' }}</span>
        </div>
        <div>
          <strong :title="proxyTag.detail">{{ config?.proxy || '未设置' }}</strong>
          <span>
            搜索代理
            <el-tag :type="proxyTag.type" size="small" effect="plain">{{ proxyTag.text }}</el-tag>
          </span>
        </div>
      </div>
      <p class="ws-note">
        每级超时 = min(自身超时, 剩余预算 ÷ 剩余 HTTP 级数)。这样一级卡住只会吃掉自己那份，
        后面的后端仍会被真正尝试——修复前正是「第一级卡满 20s，后面两级一次都没发出去」。
        DuckDuckGo 兜底不参与切分，单独预留一段（实测单次 13s+，按切片永远来不及），
        只在前面三级全失败时才会用。
      </p>
    </section>

    <section class="ws-section">
      <div class="ws-section-head">
        <div>
          <h3>搜索后端</h3>
          <p>按链路顺序排列；Key 只回显脱敏串，留空表示不修改。</p>
        </div>
      </div>

      <div v-for="p in providers" :key="p.key" class="ws-provider">
        <div class="ws-provider-info">
          <div class="ws-provider-title">
            <span class="ws-provider-name">{{ p.name }}</span>
            <el-tag :type="providerStateTag(p).type" size="small" effect="plain">
              {{ providerStateTag(p).text }}
            </el-tag>
            <span class="ws-provider-role">{{ p.role }}</span>
          </div>
          <p class="ws-provider-desc">{{ p.note }}</p>
          <p class="ws-provider-meta">
            Key 来源：<strong>{{ keySourceLabel(p.key_source) }}</strong>
            <template v-if="p.has_key"> · 已存 <code>{{ p.key_masked }}</code></template>
            <a :href="p.apply_url" target="_blank" rel="noopener">申请 Key</a>
          </p>
        </div>
        <div class="ws-provider-controls">
          <el-input
            v-model="form.keys[p.key]"
            class="ws-key-input"
            :aria-label="`${p.name} API Key（留空不修改）`"
            :placeholder="p.has_key ? `留空不修改（当前 ${p.key_masked}）` : '填入 API Key'"
            show-password
            clearable
          />
          <div class="ws-inline">
            <label class="ws-field">
              <span>超时（秒）</span>
              <el-input-number v-model="form.timeouts[p.key]" :min="3" :max="120" :step="1" controls-position="right" />
            </label>
            <el-switch
              v-model="form.enabled[p.key]"
              :aria-label="`${p.name} 参与检索`"
              active-text="参与"
              inline-prompt
            />
          </div>
          <div class="ws-provider-actions">
            <el-button size="small" :loading="testing && testProvider === p.key" @click="runTest(p.key)">
              只测这一级
            </el-button>
            <el-button v-if="p.key_source === 'db'" size="small" type="danger" plain @click="clearKey(p)">
              清除已存 Key
            </el-button>
          </div>
        </div>
      </div>

      <div class="ws-provider ws-provider-ddg">
        <div class="ws-provider-info">
          <div class="ws-provider-title">
            <span class="ws-provider-name">DuckDuckGo</span>
            <el-tag :type="config?.ddgs?.available ? 'success' : 'warning'" size="small" effect="plain">
              {{ config?.ddgs?.available ? '可用' : '未安装 ddgs' }}
            </el-tag>
            <span class="ws-provider-role">免 Key 兜底</span>
          </div>
          <p class="ws-provider-desc">最后一级，前三级全失败后才会用到；国内网络需要代理（见上方「搜索代理」）。</p>
        </div>
        <div class="ws-provider-controls">
          <div class="ws-inline">
            <label>参与兜底</label>
            <el-switch v-model="form.ddgsEnabled" aria-label="DuckDuckGo 参与兜底" active-text="启用" inline-prompt />
          </div>
          <div class="ws-provider-actions">
            <el-button size="small" :loading="testing && testProvider === 'ddgs'" @click="runTest('ddgs')">
              只测这一级
            </el-button>
          </div>
        </div>
      </div>
    </section>

    <section class="ws-section">
      <div class="ws-section-head">
        <div>
          <h3>总预算</h3>
          <p>整条链共享的时间上限；设 0 = 关闭预算（每级回各自默认超时，最坏可能等很久）。</p>
        </div>
      </div>
      <div class="ws-inline ws-budget-row">
        <label class="ws-field">
          <span>总预算</span>
          <el-input-number v-model="form.budget" :min="0" :max="300" :step="5" controls-position="right" />
        </label>
        <span class="ws-hint">秒（0 = 关闭预算）</span>
        <el-tag v-if="sliceSeconds" type="info" effect="plain">
          当前每级约 {{ sliceSeconds.toFixed(1) }}s
        </el-tag>
      </div>
    </section>

    <section class="ws-section">
      <div class="ws-section-head">
        <div>
          <h3>自检</h3>
          <p>用真实关键词跑一次检索（会消耗额度）；失败时原样展示每一级的原因。</p>
        </div>
      </div>
      <div class="ws-test-bar">
        <el-input
          v-model="testQuery"
          aria-label="测试检索关键词"
          placeholder="例如：黑格尔 艺术哲学 核心观点"
          clearable
          @keyup.enter="runTest()"
        />
        <el-button type="primary" :loading="testing && !testProvider" @click="runTest()">
          <el-icon><Search /></el-icon>测试整条链路
        </el-button>
      </div>

      <div v-if="testResult" class="ws-test-result">
        <el-alert
          :title="testSummary.title"
          :type="testSummary.type"
          :closable="false"
          show-icon
        />
        <p v-if="testResult.error" class="ws-test-error">{{ testResult.error }}</p>
        <el-table v-if="testResult.sources?.length" :data="testResult.sources" stripe size="small" class="ws-source-table">
          <el-table-column prop="title" label="标题" min-width="220" show-overflow-tooltip />
          <el-table-column prop="snippet" label="摘要" min-width="320" show-overflow-tooltip />
          <el-table-column prop="url" label="链接" min-width="220" show-overflow-tooltip />
        </el-table>
      </div>
    </section>

    <section class="ws-section">
      <div class="ws-section-head">
        <div>
          <h3>最近检索</h3>
          <p>进程内保留最近 20 次（重启清空）；长期记录在 backend/data/logs。</p>
        </div>
        <el-icon class="ws-head-icon"><History /></el-icon>
      </div>
      <el-empty v-if="!recent.length" description="本次启动后还没有检索记录" :image-size="64" />
      <el-table v-else :data="recent" stripe size="small" max-height="360">
        <el-table-column label="时间" width="170">
          <template #default="{ row }">{{ formatTime(row.time) }}</template>
        </el-table-column>
        <el-table-column label="结果" width="92">
          <template #default="{ row }">
            <el-tag :type="row.ok ? 'success' : 'danger'" size="small" effect="plain">
              {{ row.ok ? '成功' : '失败' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="来源" width="110">
          <template #default="{ row }">{{ row.provider || '-' }}（{{ row.count }} 条）</template>
        </el-table-column>
        <el-table-column label="耗时" width="80">
          <template #default="{ row }">{{ row.elapsed }}s</template>
        </el-table-column>
        <el-table-column prop="query" label="查询" min-width="200" show-overflow-tooltip />
        <el-table-column label="原因" min-width="260" show-overflow-tooltip>
          <template #default="{ row }">
            <span v-if="!row.error" class="ws-ok-text">-</span>
            <span v-else class="ws-error-text">
              <el-icon><AlertTriangle /></el-icon>{{ row.error }}
            </span>
          </template>
        </el-table-column>
      </el-table>
    </section>
  </div>
</template>

<style scoped>
.ws-page {
  color: var(--app-text);
}

.ws-section {
  padding: 20px;
  border: 1px solid var(--app-border);
  border-radius: 12px;
  background: rgba(var(--app-dim-color), var(--app-card-opacity, 1));
  backdrop-filter: blur(8px);
  -webkit-backdrop-filter: blur(8px);
  transition: box-shadow 0.2s, border-color 0.2s;
}
.ws-section:hover {
  box-shadow: var(--app-card-glow, 0 8px 28px rgba(0, 0, 0, 0.42));
}

.ws-section-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 18px;
  margin-bottom: 16px;
}
.ws-section-head h3 {
  margin: 0 0 4px;
  font-size: 16px;
  letter-spacing: 0;
}
.ws-section-head p {
  margin: 0;
  color: var(--app-text-secondary);
  font-size: 12px;
  line-height: 1.6;
}
.ws-head-icon {
  color: var(--app-text-secondary);
}

.ws-chain-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  justify-content: flex-end;
}
.ws-pill {
  padding: 2px 10px;
  border-radius: 999px;
  border: 1px solid var(--app-border);
  background: rgba(var(--app-dim-color), 0.6);
  color: var(--app-accent-1);
  font-size: 12px;
  font-weight: 600;
}
.ws-pill-empty {
  color: var(--app-text-secondary);
  font-weight: 400;
}

.ws-metrics {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
}
.ws-metrics > div {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 12px 14px;
  border: 1px solid var(--app-border);
  border-radius: 10px;
  background: rgba(var(--app-dim-color), 0.35);
  min-width: 0;
}
.ws-metrics strong {
  font-size: 16px;
  font-weight: 650;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ws-metrics span {
  color: var(--app-text-secondary);
  font-size: 12px;
}

.ws-note {
  margin: 14px 0 0;
  padding-left: 10px;
  border-left: 3px solid var(--app-accent-1);
  color: var(--app-text-secondary);
  font-size: 12px;
  line-height: 1.7;
}

.ws-provider {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(280px, 420px);
  gap: 18px;
  padding: 16px 0;
  border-top: 1px solid var(--app-border);
}
.ws-provider:first-of-type {
  border-top: none;
  padding-top: 4px;
}
.ws-provider-ddg {
  background: rgba(var(--app-dim-color), 0.25);
  border-radius: 10px;
  padding: 16px;
  margin-top: 4px;
}
.ws-provider-title {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.ws-provider-name {
  font-weight: 650;
  font-size: 14px;
}
.ws-provider-role {
  color: var(--app-text-secondary);
  font-size: 12px;
}
.ws-provider-desc {
  margin: 6px 0 0;
  color: var(--app-text-secondary);
  font-size: 12px;
  line-height: 1.6;
}
.ws-provider-meta {
  margin: 6px 0 0;
  color: var(--app-text-secondary);
  font-size: 12px;
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.ws-provider-meta a {
  color: var(--app-accent-1);
  text-decoration: none;
}
.ws-provider-meta code {
  font-size: 11px;
  padding: 1px 5px;
  border-radius: 4px;
  background: rgba(var(--app-dim-color), 0.8);
}

.ws-provider-controls {
  display: flex;
  flex-direction: column;
  gap: 10px;
  justify-content: center;
}
.ws-key-input {
  width: 100%;
}
.ws-inline {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.ws-inline > label {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  color: var(--app-text-secondary);
  font-size: 12px;
}
.ws-provider-actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
.ws-provider-actions .el-button + .el-button {
  margin-left: 0;
}

.ws-budget-row {
  gap: 12px;
}
.ws-hint {
  color: var(--app-text-secondary);
  font-size: 12px;
}

.ws-test-bar {
  display: flex;
  gap: 10px;
  align-items: center;
}
.ws-test-result {
  margin-top: 14px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.ws-test-error {
  margin: 0;
  padding: 10px 12px;
  border-left: 3px solid #f56c6c;
  background: color-mix(in srgb, #f56c6c 10%, transparent);
  color: var(--app-text);
  font-size: 12px;
  line-height: 1.7;
  white-space: pre-wrap;
  word-break: break-word;
}
.ws-source-table {
  margin-top: 4px;
}
.ws-ok-text {
  color: var(--app-text-secondary);
}
.ws-error-text {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  color: #f56c6c;
}

@media (max-width: 900px) {
  .ws-provider {
    grid-template-columns: 1fr;
  }
  .ws-metrics {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .ws-test-bar {
    flex-direction: column;
    align-items: stretch;
  }
}
</style>
