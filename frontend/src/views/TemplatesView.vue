<script setup>
/**
 * 模板管理 → 三个 Tab：
 * 1. 维度模块编辑器：编辑任意维度模块的提示词文本，保存后覆盖默认，DimensionSelector 实时生效
 * 2. 完全自定义提示词库：从网上收集/自写的完整 prompt，保存为列表，可应用到 HomeView
 * 3. 公共输出纪律：跨输出形态的那一段呈现纪律（定位符/引述/依据/记号/层级/篇幅），
 *    不属于任何维度，整段覆盖；恢复默认只清这一块
 */
import { ref, computed, onMounted, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Pencil, Trash2, Plus, RefreshCw, FileText, Files } from 'lucide-vue-next'
import { useSettingsStore } from '../stores/settingsStore'
import { summaryApi, templatesApi } from '../utils/api'
import { isDialogCancel } from '../utils/errorNotice'
import { DIMENSION_KEYS } from '../utils/recipes'
import DimensionSelector from '../components/DimensionSelector.vue'

const settings = useSettingsStore()

// ============ Tab 切换 ============
// ★ 支持 `?tab=library|modules|discipline`：工作台的「在模板库中编辑」「编辑配方」等入口
//   必须能直达对应 Tab。只 push('/templates') 的话会落到 keep-alive 上次停留的 Tab
//   （首次永远是「维度模块编辑器」），与按钮文案说的目的地不一致。
const TAB_NAMES = ['modules', 'library', 'discipline']
const route = useRoute()
const router = useRouter()
function readTabQuery() {
  const t = route.query.tab
  return typeof t === 'string' && TAB_NAMES.includes(t) ? t : null
}
const activeTab = ref(readTabQuery() || 'modules')  // modules | library | discipline
// 已经在模板页（缓存实例）时再点别的入口：path 不变、组件不重挂，只能靠 query 变化切 Tab
watch(() => route.query.tab, () => {
  const t = readTabQuery()
  if (t && t !== activeTab.value) activeTab.value = t
})
// 手动切 Tab 时把 query 同步成当前 Tab（用 replace，不新增历史记录）。
// 否则 URL 会停在旧 tab：之后从工作台点「在模板库中编辑」时 query 值没变 → 上面的 watch
// 不触发 → 用户还停在模块编辑器上（同一个 bug 从 URL 侧复发）。
watch(activeTab, (t) => {
  if (route.query.tab === t) return
  router.replace({ path: '/templates', query: { ...route.query, tab: t } })
})

// ============ 预设配方编辑器（在维度模块编辑器顶部） ============
// 草稿 = 9 维度选择；选择器选中某配方会载入其维度；可保存为本地自定义配方
const recipeDraft = ref({})                 // { role, mode, content_type, ... }
const editingRecipeKey = ref('')            // 当前编辑的配方 key（'' 表示新建）
const editingRecipeName = ref('')
const editingRecipeDesc = ref('')

function loadRecipeToDraft(recipe) {
  recipeDraft.value = { ...(recipe.dimensions || {}) }
  editingRecipeKey.value = recipe.key
  editingRecipeName.value = recipe.name
  editingRecipeDesc.value = recipe.desc || ''
}

function onRecipeSelect(key) {
  const r = settings.recipes.find(x => x.key === key)
  if (r) loadRecipeToDraft(r)
}

function newRecipe() {
  editingRecipeKey.value = ''
  editingRecipeName.value = ''
  editingRecipeDesc.value = ''
  recipeDraft.value = {}
}

async function saveRecipe() {
  if (!editingRecipeName.value.trim()) {
    ElMessage.warning('请填写配方名称')
    return
  }
  // 已有 key 就地保存（内置配方写覆盖层，不新增配方）；新建才生成 usr_ key
  const key = editingRecipeKey.value || settings.genRecipeKey(editingRecipeName.value)
  settings.saveRecipe({
    key,
    name: editingRecipeName.value.trim(),
    desc: editingRecipeDesc.value.trim(),
    dimensions: { ...recipeDraft.value },
  })
  editingRecipeKey.value = key
  ElMessage.success(key.startsWith('usr_') ? '配方已保存到「我的配方」' : '内置配方已更新（key 不变）')
}

function deleteRecipe() {
  const key = editingRecipeKey.value
  if (!key) {
    ElMessage.warning('请先选择要删除的配方')
    return
  }
  const isBuiltin = !key.startsWith('usr_')
  const label = isBuiltin ? '内置配方' : '自定义配方'
  const tip = isBuiltin ? '删除后可在「恢复内置」中找回。' : ''
  ElMessageBox.confirm(`确认删除${label}「${editingRecipeName.value}」？${tip}`, '删除配方', { type: 'warning' })
    .then(() => {
      settings.deleteRecipe(key)
      newRecipe()
      ElMessage.success('已删除')
    })
    .catch((err) => {
      if (!isDialogCancel(err)) ElMessage.error('删除失败: ' + (err?.message || err))
    })
}

const selectedRecipeIndex = computed(() =>
  settings.recipes.findIndex((r) => r.key === editingRecipeKey.value),
)
const canMoveUp = computed(() => selectedRecipeIndex.value > 0)
const canMoveDown = computed(() =>
  selectedRecipeIndex.value >= 0 && selectedRecipeIndex.value < settings.recipes.length - 1,
)

function moveSelectedRecipe(delta) {
  if (!editingRecipeKey.value) return
  settings.moveRecipe(editingRecipeKey.value, delta)
}

function resetBuiltins() {
  ElMessageBox.confirm('恢复所有内置配方的默认名称、维度与删除状态？自定义配方不受影响。', '恢复内置配方', { type: 'warning' })
    .then(() => {
      settings.resetBuiltinRecipes()
      newRecipe()
      ElMessage.success('已恢复内置配方')
    })
    .catch((err) => {
      if (!isDialogCancel(err)) ElMessage.error('恢复失败: ' + (err?.message || err))
    })
}

// ============ 维度树 ============
// 顺序与键集统一取自 utils/recipes.js 的 DIMENSION_KEYS（单一事实源，勿在页面里再抄一份——
// 之前这里手抄的 8 键列表缺 speech_fix，导致模板中心看不到「口误与转写纠错」维度）
const dimensionKeys = DIMENSION_KEYS

const dimensionList = computed(() => {
  const dims = settings.promptDimensions || {}
  return dimensionKeys
    .map(key => ({ key, ...dims[key] }))
    .filter(d => d.modules)
})

// ============ 编辑状态 ============
const selectedDim = ref('')
const selectedModule = ref('')
const editingText = ref('')
const originalDefault = ref('')  // 代码默认文本（用于对比/恢复）
const isCustomized = ref(false)  // 当前模块是否已被覆盖
const isCustomModule = ref(false) // 是否为模板中心新增的自定义模块（无代码默认）
const backupOriginal = ref('')   // 最初版本（首次自定义文本）
const backupPrevious = ref('')   // 上一版本（最近一次覆盖前）
const loading = ref(false)
const saving = ref(false)
const dirty = ref(false)

onMounted(async () => {
  await settings.loadDeepConfig()
  if (dimensionList.value.length > 0) {
    const first = dimensionList.value[0]
    selectModule(first.key, first.modules[0].key)
  }
  await loadLibrary()
  await reloadDiscipline()
})

// ============ 公共输出纪律（2026-10-17） ============
// 跨形态的呈现纪律不占维度（不参与选择器），整段可覆盖；后端用保留 key
// __global__/output_discipline 存在同一张覆盖表里。
const disciplineText = ref('')
const disciplineDefault = ref('')
const disciplineCustomized = ref(false)
const disciplineLoading = ref(false)
const disciplineSaving = ref(false)

async function reloadDiscipline() {
  disciplineLoading.value = true
  try {
    const res = await summaryApi.getOutputDiscipline()
    disciplineDefault.value = res.default_text || ''
    disciplineText.value = res.custom_text || res.default_text || ''
    disciplineCustomized.value = !!res.is_customized
  } catch (e) {
    ElMessage.error('加载公共输出纪律失败：' + (e?.message || e))
  } finally {
    disciplineLoading.value = false
  }
}

function fillDisciplineDefault() {
  disciplineText.value = disciplineDefault.value
  ElMessage.info('已填入默认文本，保存后才会生效')
}

async function saveDiscipline() {
  if (!disciplineText.value.trim()) {
    ElMessage.warning('内容不能为空；要恢复默认请点「恢复默认」')
    return
  }
  disciplineSaving.value = true
  try {
    await summaryApi.saveOutputDiscipline(disciplineText.value)
    ElMessage.success('已保存，之后的总结立即生效')
    await reloadDiscipline()
  } catch (e) {
    ElMessage.error('保存失败：' + (e?.message || e))
  } finally {
    disciplineSaving.value = false
  }
}

async function resetDiscipline() {
  try {
    await ElMessageBox.confirm(
      '恢复代码默认会删除当前自定义文本，确定吗？',
      '恢复默认',
      { type: 'warning' },
    )
  } catch (e) {
    if (!isDialogCancel(e)) throw e
    return
  }
  try {
    await summaryApi.resetOutputDiscipline()
    ElMessage.success('已恢复默认')
    await reloadDiscipline()
  } catch (e) {
    ElMessage.error('恢复失败：' + (e?.message || e))
  }
}

function selectModule(dimKey, moduleKey) {
  if (dirty.value) {
    ElMessageBox.confirm('当前模块有未保存的修改，切换将丢失。继续？', '提示', { type: 'warning' })
      .then(() => doSelect(dimKey, moduleKey))
      .catch((err) => {
        if (!isDialogCancel(err)) ElMessage.error('切换失败: ' + (err?.message || err))
      })
    return
  }
  doSelect(dimKey, moduleKey)
}

// 模块加载请求序号：连点不同模块时多个 getOverride 并发在飞，先发后到的响应会把
// 编辑器内容换成上一个模块的，loading 也被先完成的请求提前复位 → 只采纳最后一次
let selectSeq = 0

async function doSelect(dimKey, moduleKey) {
  selectedDim.value = dimKey
  selectedModule.value = moduleKey
  const seq = ++selectSeq
  loading.value = true
  dirty.value = false
  try {
    const res = await summaryApi.getOverride(dimKey, moduleKey)
    if (seq !== selectSeq) return  // 已被更新的选择取代，丢弃（否则内容会被换回去）
    originalDefault.value = res.default_text || ''
    isCustomized.value = res.is_customized
    isCustomModule.value = !!res.is_custom_module
    backupOriginal.value = res.original_text || ''
    backupPrevious.value = res.previous_text || ''
    editingText.value = res.custom_text || res.default_text || ''
  } catch (err) {
    if (seq !== selectSeq) return
    ElMessage.error('加载模块失败: ' + (err.message || err))
    editingText.value = ''
  } finally {
    if (seq === selectSeq) loading.value = false
  }
}

function onEditText() {
  dirty.value = true
}

async function handleSave() {
  if (!selectedDim.value || !selectedModule.value) return
  saving.value = true
  try {
    await summaryApi.upsertOverride({
      dimension_key: selectedDim.value,
      module_key: selectedModule.value,
      custom_text: editingText.value,
    })
    ElMessage.success('模块已保存，DimensionSelector 将实时生效')
    isCustomized.value = true
    dirty.value = false
    await settings.reloadDimensions()
    await doSelect(selectedDim.value, selectedModule.value)  // 刷新备份字段（文本变更时旧文本已轮转入备份）
  } catch (err) {
    ElMessage.error('保存失败: ' + (err.message || err))
  } finally {
    saving.value = false
  }
}

async function handleReset() {
  if (!selectedDim.value || !selectedModule.value) return
  const isCustom = isCustomModule.value
  const confirmMsg = isCustom
    ? `确认删除自定义模块「${getSelectedModuleInfo()?.name || selectedModule.value}」？它将从维度选择器中移除。`
    : `确认恢复「${selectedDim.value} / ${selectedModule.value}」为代码默认？自定义内容将被删除。`
  try {
    await ElMessageBox.confirm(confirmMsg, isCustom ? '删除自定义模块' : '恢复默认', { type: 'warning' })
    await summaryApi.deleteOverride(selectedDim.value, selectedModule.value)
    ElMessage.success(isCustom ? '已删除' : '已恢复默认')
    isCustomized.value = false
    dirty.value = false
    await settings.reloadDimensions()
    if (isCustom) {
      // 自定义模块删除后不复存在，改选该维度第一个模块
      const dim = dimensionList.value.find(d => d.key === selectedDim.value)
      const first = dim?.modules?.[0]
      if (first) await doSelect(selectedDim.value, first.key)
    } else {
      await doSelect(selectedDim.value, selectedModule.value)
    }
  } catch (err) {
    if (!isDialogCancel(err)) ElMessage.error('操作失败: ' + (err?.message || err))
  }
}

// ============ 覆盖备份恢复 + 一键用默认文本覆盖 ============
const restoring = ref(false)

async function handleRestoreBackup(version) {
  if (!selectedDim.value || !selectedModule.value) return
  restoring.value = true
  try {
    await summaryApi.restoreOverride(selectedDim.value, selectedModule.value, version)
    ElMessage.success(version === 'original' ? '已恢复最初版本（当前文本转入上一版本备份）' : '已恢复上一版本')
    await settings.reloadDimensions()
    await doSelect(selectedDim.value, selectedModule.value)
  } catch (err) {
    ElMessage.error('恢复失败: ' + (err?.message || err))
  } finally {
    restoring.value = false
  }
}

// 一键覆盖：把代码默认文本写入并立即保存（旧自定义文本自动进备份）
async function handleOverwriteWithDefault() {
  if (!selectedDim.value || !selectedModule.value || !originalDefault.value) return
  editingText.value = originalDefault.value
  await handleSave()
}

async function handleResetAll() {
  try {
    await ElMessageBox.confirm(
      '确认清空所有模块覆盖？全部恢复代码默认。此操作不可撤销。',
      '清空所有自定义',
      { type: 'error', confirmButtonText: '确认清空', cancelButtonText: '取消' }
    )
    await summaryApi.resetAllOverrides()
    ElMessage.success('已清空所有覆盖')
    await settings.reloadDimensions()
    if (selectedDim.value) await doSelect(selectedDim.value, selectedModule.value)
  } catch (err) {
    if (!isDialogCancel(err)) ElMessage.error('清空失败: ' + (err?.message || err))
  }
}

function getSelectedModuleInfo() {
  const dim = dimensionList.value.find(d => d.key === selectedDim.value)
  if (!dim) return null
  return dim.modules.find(m => m.key === selectedModule.value) || null
}

// ============ 维度级新增自定义模块 ============
const newModuleDialog = ref(false)
const newModuleDim = ref('')
const newModuleKey = ref('')
const newModuleName = ref('')
const newModuleText = ref('')

function openNewModuleDialog(dimKey) {
  newModuleDim.value = dimKey
  newModuleKey.value = ''
  newModuleName.value = ''
  newModuleText.value = ''
  newModuleDialog.value = true
}

// key 生成：与配方 genRecipeKey 同风格，中英文皆可，非法字符转下划线，撞名自动加序号
function genModuleKey(name, taken) {
  const base = (name || 'module').replace(/[^a-zA-Z0-9\u4e00-\u9fa5]+/g, '_').replace(/^_+|_+$/g, '') || 'module'
  let key = base
  let i = 1
  while (taken.has(key)) { key = `${base}_${i++}` }
  return key
}

async function saveNewModule() {
  const dimKey = newModuleDim.value
  const name = newModuleName.value.trim()
  const text = newModuleText.value.trim()
  if (!name) {
    ElMessage.warning('请填写模块名称')
    return
  }
  if (!text) {
    ElMessage.warning('请填写提示词文本')
    return
  }
  // 同维度现有模块（内置 + 已有自定义）的 key/名称查重——每个维度可加多个，但不能撞车
  const dim = dimensionList.value.find(d => d.key === dimKey)
  const existing = dim?.modules || []
  if (existing.some(m => m.name === name)) {
    ElMessage.warning(`该维度下已有名为「${name}」的模块，请换个名称`)
    return
  }
  let key = newModuleKey.value.trim()
  if (key) {
    if (existing.some(m => m.key === key)) {
      ElMessage.warning(`模块标识「${key}」已存在，请换一个（或留空自动生成）`)
      return
    }
  } else {
    key = genModuleKey(name, new Set(existing.map(m => m.key)))
  }
  saving.value = true
  try {
    await summaryApi.upsertOverride({
      dimension_key: dimKey,
      module_key: key,
      custom_text: text,
      display_name: name,
    })
    ElMessage.success(`自定义模块「${name}」已保存，可在该维度中选用`)
    newModuleDialog.value = false
    await settings.reloadDimensions()
    await doSelect(dimKey, key)
  } catch (err) {
    ElMessage.error('保存失败: ' + (err.message || err))
  } finally {
    saving.value = false
  }
}

// ============ 完全自定义提示词库 ============
// 复用 templates 表：template_type='full_override' 区分
const library = ref([])
const libraryLoading = ref(false)
const libDialogVisible = ref(false)
const libDialogMode = ref('add')  // add | edit
const libEditId = ref(null)
const libForm = ref({ name: '', prompt: '', desc: '' })

async function loadLibrary() {
  libraryLoading.value = true
  try {
    const res = await templatesApi.list()
    // 过滤出 full_override 类型的模板
    library.value = (res.templates || []).filter(t => t.template_type === 'full_override')
  } catch (err) {
    ElMessage.error('加载提示词库失败: ' + (err.message || err))
  } finally {
    libraryLoading.value = false
  }
}

function openAddLibDialog() {
  libDialogMode.value = 'add'
  libEditId.value = null
  libForm.value = { name: '', prompt: '', desc: '' }
  libDialogVisible.value = true
}

function openEditLibDialog(item) {
  libDialogMode.value = 'edit'
  libEditId.value = item.id
  libForm.value = {
    name: item.name,
    prompt: item.prompt,
    desc: (item.options && item.options.desc) || '',
  }
  libDialogVisible.value = true
}

async function saveLib() {
  if (!libForm.value.name || !libForm.value.prompt) {
    ElMessage.warning('请填写名称和提示词')
    return
  }
  saving.value = true
  try {
    const payload = {
      name: libForm.value.name,
      prompt: libForm.value.prompt,
      template_type: 'full_override',
      options: { desc: libForm.value.desc },
    }
    if (libDialogMode.value === 'add') {
      await templatesApi.create(payload)
      ElMessage.success('已添加到提示词库')
    } else {
      await templatesApi.update(libEditId.value, payload)
      ElMessage.success('已更新')
    }
    libDialogVisible.value = false
    await loadLibrary()
  } catch (err) {
    ElMessage.error('保存失败: ' + (err.message || err))
  } finally {
    saving.value = false
  }
}

async function deleteLib(item) {
  try {
    await ElMessageBox.confirm(`确认删除「${item.name}」？`, '提示', { type: 'warning' })
    await templatesApi.delete(item.id)
    ElMessage.success('已删除')
    await loadLibrary()
  } catch (err) {
    if (!isDialogCancel(err)) ElMessage.error('删除失败: ' + (err?.message || err))
  }
}

async function applyLib(item) {
  // 应用到 HomeView：写入 settingsStore 的 fullOverride 并启用
  settings.setFullOverride(item.prompt)
  settings.toggleFullOverride(true)
  ElMessage.success(`已应用「${item.name}」，返回视频处理页即可生效`)
}
</script>

<template>
  <div class="templates-page page-container">
    <!-- 顶部标题 + Tab 切换 -->
    <el-card class="app-card" shadow="never">
      <div class="page-header">
        <div class="page-header-text">
          <h2 class="page-title">模板中心</h2>
          <p class="page-subtitle">维度模块编辑器（修改内置模块提示词） · 完全自定义提示词库（收集/应用完整 prompt）</p>
        </div>
      </div>
    </el-card>

    <el-tabs v-model="activeTab">
      <!-- Tab 1: 维度模块编辑器 -->
      <el-tab-pane label="维度模块编辑器" name="modules">
        <!-- 预设配方编辑器（位于维度树/角色之上） -->
        <div class="recipe-editor">
          <div class="recipe-editor-head">
            <span class="recipe-editor-title">预设配方</span>
            <div class="recipe-editor-bar">
              <el-select
                :model-value="editingRecipeKey"
                placeholder="选择配方进行查看/编辑"
                filterable
                clearable
                style="flex: 1; min-width: 0;"
                @change="onRecipeSelect"
                @clear="newRecipe"
              >
                <el-option
                  v-for="r in settings.recipes"
                  :key="r.key"
                  :label="r.name"
                  :value="r.key"
                >
                  <span style="float: left;">{{ r.name }}</span>
                  <span style="float: right; color: var(--app-text-secondary); font-size: 12px; margin-left: 12px;">
                    {{ r.key.startsWith('usr_') ? '我的' : '内置' }}
                  </span>
                </el-option>
              </el-select>
              <el-button @click="newRecipe">新建</el-button>
              <el-button :disabled="!canMoveUp" @click="moveSelectedRecipe(-1)">上移</el-button>
              <el-button :disabled="!canMoveDown" @click="moveSelectedRecipe(1)">下移</el-button>
              <el-button type="primary" :loading="saving" @click="saveRecipe">保存</el-button>
              <el-button type="danger" :disabled="!editingRecipeKey" @click="deleteRecipe">删除</el-button>
              <el-button plain @click="resetBuiltins">恢复内置</el-button>
            </div>
          </div>
          <div class="recipe-editor-fields">
            <el-input v-model="editingRecipeName" placeholder="配方名称" style="width: 220px;" maxlength="40" />
            <el-input v-model="editingRecipeDesc" placeholder="描述（可选）" style="flex: 1;" maxlength="100" />
          </div>
          <div class="recipe-editor-dims">
            <DimensionSelector v-model="recipeDraft" :show-recipes="false" compact :show-preview="false" :show-custom-add="false" />
          </div>
          <div class="recipe-editor-tip">
            选中内置配方可直接改名/改维度，保存即就地更新（不新增配方）；内置与自定义配方都可删除，可用「上移 / 下移」调整工作台配方条顺序。删除内置后可用「恢复内置」找回；这些设置存在本浏览器。
            保存后回到视频处理页的「维度预设」顶部，点对应卡片即可一键应用。
          </div>
        </div>

        <div style="display: flex; justify-content: flex-end; margin: 12px 0;">
          <el-button type="danger" :icon="RefreshCw" plain size="small" @click="handleResetAll">
            清空所有模块覆盖
          </el-button>
        </div>

        <div class="editor-layout">
          <!-- 左侧：维度 + 模块树 -->
          <div class="sub-panel dim-tree" v-loading="loading && !dimensionList.length">
            <div v-for="dim in dimensionList" :key="dim.key" class="dim-tree-item">
              <div class="dim-tree-label">
                <span>{{ dim.label }}</span>
                <el-button
                  size="small"
                  text
                  :icon="Plus"
                  @click="openNewModuleDialog(dim.key)"
                  title="新增自定义模块"
                />
              </div>
              <div class="module-tree">
                <div
                  v-for="m in dim.modules"
                  :key="m.key"
                  class="module-tree-item"
                  :class="{ active: selectedDim === dim.key && selectedModule === m.key }"
                  @click="selectModule(dim.key, m.key)"
                >
                  <span class="module-tree-name" :title="m.name">{{ m.name }}</span>
                  <!-- 自定义模块标注走低调文本（2026-09-13 用户反馈：绿色 tag 太突兀） -->
                  <span v-if="m.is_custom" class="module-flag">自定义</span>
                  <el-tag v-else-if="m.is_customized" type="warning" size="small" effect="plain">已覆盖</el-tag>
                </div>
              </div>
            </div>
          </div>

          <!-- 右侧：编辑区 -->
          <div class="sub-panel edit-area" v-loading="loading">
            <template v-if="selectedDim && selectedModule">
              <div class="edit-header">
                <div>
                  <span style="font-weight: 600; font-size: 15px;">
                    {{ dimensionList.find(d => d.key === selectedDim)?.label }}
                    <span style="color: var(--app-text-secondary); font-weight: normal;">/</span>
                    {{ getSelectedModuleInfo()?.name || selectedModule }}
                  </span>
                  <el-tag v-if="isCustomModule" type="info" effect="plain" size="small" style="margin-left: 8px;">自定义模块</el-tag>
                  <el-tag v-else-if="isCustomized" type="warning" size="small" style="margin-left: 8px;">已覆盖默认</el-tag>
                  <el-tag v-else type="info" size="small" style="margin-left: 8px;">代码默认</el-tag>
                </div>
                <div class="edit-actions">
                  <el-button
                    v-if="originalDefault"
                    size="small"
                    :loading="saving"
                    :disabled="!dirty && editingText === originalDefault"
                    @click="handleOverwriteWithDefault"
                    title="用代码默认文本覆盖当前内容并立即保存，旧内容自动进备份"
                  >
                    用默认文本覆盖
                  </el-button>
                  <el-button v-if="isCustomized" size="small" type="danger" :icon="Trash2" @click="handleReset">
                    {{ isCustomModule ? '删除模块' : '删除覆盖' }}
                  </el-button>
                  <el-button size="small" type="primary" :icon="Pencil" :loading="saving" @click="handleSave" :disabled="!dirty">
                    保存
                  </el-button>
                </div>
              </div>

              <div style="font-size: 12px; color: var(--app-text-secondary); margin-bottom: 8px;">
                {{ getSelectedModuleInfo()?.desc }}
                <span v-if="dirty" style="color: #e6a23c; margin-left: 8px;">● 未保存</span>
              </div>

              <el-input
                v-model="editingText"
                type="textarea"
                :rows="20"
                @input="onEditText"
                placeholder="输入该模块的提示词文本..."
                style="font-family: 'Consolas', 'Monaco', monospace; font-size: 13px; line-height: 1.6;"
              />

              <el-collapse style="margin-top: 12px;">
                <el-collapse-item v-if="originalDefault" title="查看代码默认文本" name="default">
                  <pre class="default-text-ref">{{ originalDefault }}</pre>
                </el-collapse-item>
                <el-collapse-item
                  v-if="backupOriginal || backupPrevious"
                  title="覆盖备份（覆盖前的旧文本，可一键恢复）"
                  name="backup"
                >
                  <div v-if="backupOriginal" class="backup-block">
                    <div class="backup-head">
                      <span class="backup-label">最初版本（首次自定义的文本）</span>
                      <el-button
                        size="small" type="primary" plain :loading="restoring"
                        :disabled="backupOriginal === editingText"
                        @click="handleRestoreBackup('original')"
                      >恢复此版本</el-button>
                    </div>
                    <pre class="default-text-ref backup-text">{{ backupOriginal }}</pre>
                  </div>
                  <div v-if="backupPrevious" class="backup-block">
                    <div class="backup-head">
                      <span class="backup-label">上一版本（最近一次覆盖前的文本）</span>
                      <el-button
                        size="small" type="primary" plain :loading="restoring"
                        :disabled="backupPrevious === editingText"
                        @click="handleRestoreBackup('previous')"
                      >恢复此版本</el-button>
                    </div>
                    <pre class="default-text-ref backup-text">{{ backupPrevious }}</pre>
                  </div>
                </el-collapse-item>
              </el-collapse>
            </template>

            <div v-else class="empty-hint">
              <el-icon :size="40" color="#c0c4cc"><FileText /></el-icon>
              <div style="margin-top: 12px; color: var(--app-text-secondary);">从左侧选择一个维度模块开始编辑</div>
            </div>
          </div>
        </div>
      </el-tab-pane>

      <!-- Tab 2: 完全自定义提示词库 -->
      <el-tab-pane label="完全自定义提示词库" name="library">
        <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 12px;">
          <div style="font-size: 13px; color: var(--app-text-secondary);">
            <el-icon style="vertical-align: middle;"><Files /></el-icon>
            从网上收集或自写的完整 prompt，保存后可一键应用到视频处理页（覆盖一切维度拼装）
          </div>
          <el-button type="primary" :icon="Plus" size="small" @click="openAddLibDialog">添加提示词</el-button>
        </div>

        <el-card class="app-card" shadow="never" v-loading="libraryLoading">
          <el-table :data="library" style="width: 100%;" :empty-text="libraryLoading ? '加载中...' : '暂无提示词，点击右上角添加'">
            <el-table-column prop="name" label="名称" min-width="180" />
            <el-table-column label="描述" min-width="200">
              <template #default="{ row }">
                <span style="font-size: 12px; color: var(--app-text-secondary);">{{ row.options?.desc || '—' }}</span>
              </template>
            </el-table-column>
            <el-table-column label="提示词内容" min-width="300" show-overflow-tooltip>
              <template #default="{ row }">
                <span style="font-size: 12px; color: var(--app-text-secondary); font-family: 'Consolas', monospace;">{{ row.prompt.slice(0, 120) }}{{ row.prompt.length > 120 ? '...' : '' }}</span>
              </template>
            </el-table-column>
            <el-table-column label="操作" min-width="220" align="center">
              <template #default="{ row }">
                <el-button size="small" type="primary" @click="applyLib(row)">应用</el-button>
                <el-button size="small" :icon="Pencil" @click="openEditLibDialog(row)" />
                <el-button size="small" :icon="Trash2" type="danger" @click="deleteLib(row)" />
              </template>
            </el-table-column>
          </el-table>
        </el-card>

        <!-- 添加/编辑提示词弹窗 -->
        <el-dialog
          v-model="libDialogVisible"
          :title="libDialogMode === 'add' ? '添加提示词' : '编辑提示词'"
          width="700px"
          destroy-on-close
        >
          <el-form label-width="80px">
            <el-form-item label="名称" required>
              <el-input v-model="libForm.name" placeholder="如：B站视频深度分析（来自XX网友分享）" maxlength="60" />
            </el-form-item>
            <el-form-item label="描述">
              <el-input v-model="libForm.desc" placeholder="简短描述这个提示词的适用场景" maxlength="100" />
            </el-form-item>
            <el-form-item label="提示词" required>
              <div style="font-size: 11px; color: var(--app-text-secondary); margin-bottom: 4px;">
                完整 prompt，可用 <code>{'{{CONTENT}}'}</code> 标记内容插入位置
              </div>
              <el-input
                v-model="libForm.prompt"
                type="textarea"
                :rows="14"
                placeholder="粘贴完整的提示词..."
                style="font-family: 'Consolas', monospace; font-size: 13px;"
              />
            </el-form-item>
          </el-form>
          <template #footer>
            <el-button @click="libDialogVisible = false">取消</el-button>
            <el-button type="primary" :loading="saving" @click="saveLib">保存</el-button>
          </template>
        </el-dialog>
      </el-tab-pane>

      <!-- Tab 3: 公共输出纪律（跨形态单点，不属于任何维度） -->
      <el-tab-pane label="公共输出纪律" name="discipline">
        <el-card class="app-card" shadow="never" v-loading="disciplineLoading">
          <div class="discipline-head">
            <div class="discipline-copy">
              <div class="discipline-title">
                公共输出纪律
                <el-tag v-if="disciplineCustomized" type="warning" size="small" style="margin-left: 8px;">已自定义</el-tag>
                <el-tag v-else type="info" size="small" style="margin-left: 8px;">默认</el-tag>
              </div>
              <div class="discipline-desc">
                所有输出形态共用的一段呈现纪律：定位符、引述与转述、依据、记号（禁 LaTeX）、不确定标注、层级、篇幅取舍。
                改动对之后的每次总结立即生效；「恢复默认」只清这一块，不动各维度模块的自定义。
              </div>
            </div>
            <div class="discipline-actions">
              <el-button size="small" @click="fillDisciplineDefault">填入默认文本</el-button>
              <el-button size="small" :icon="RefreshCw" @click="reloadDiscipline">重新加载</el-button>
              <el-button size="small" type="primary" :loading="disciplineSaving" @click="saveDiscipline">保存</el-button>
              <el-button size="small" type="danger" plain :disabled="!disciplineCustomized" @click="resetDiscipline">恢复默认</el-button>
            </div>
          </div>
          <el-input
            v-model="disciplineText"
            type="textarea"
            :rows="18"
            placeholder="【输出纪律】&#10;- 定位：..."
            class="discipline-editor"
          />
          <div class="discipline-hint">
            正文建议以 <code>【输出纪律】</code> 开头：分析立场与认知模式里有「按【输出纪律】执行」的交叉引用；
            漏写标题时后端会自动补一行，但自己写全更稳。
          </div>
        </el-card>
      </el-tab-pane>
    </el-tabs>

    <!-- 新增自定义模块弹窗 -->
    <el-dialog v-model="newModuleDialog" title="新增自定义模块" width="600px" destroy-on-close>
      <div style="font-size: 12px; color: var(--app-text-secondary); margin-bottom: 12px;">
        为维度「{{ dimensionList.find(d => d.key === newModuleDim)?.label }}」新增一个自定义模块，可添加多个。
        保存后会出现在左侧模块树和 DimensionSelector 的对应维度中。
      </div>
      <el-form label-width="80px">
        <el-form-item label="名称" required>
          <el-input v-model="newModuleName" placeholder="如：我的自定义角色（同维度内不可重名）" maxlength="40" />
        </el-form-item>
        <el-form-item label="标识 key">
          <el-input v-model="newModuleKey" placeholder="留空自动生成（支持英文/数字/中文）" />
        </el-form-item>
        <el-form-item label="提示词" required>
          <el-input
            v-model="newModuleText"
            type="textarea"
            :rows="10"
            placeholder="输入该模块的提示词文本..."
            style="font-family: 'Consolas', monospace; font-size: 13px;"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="newModuleDialog = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="saveNewModule">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
/* 整页按应用 UI 对待：非编辑区一律箭头光标、不出现文本光标与拖选 */
.templates-page {
  cursor: default;
  user-select: none;
}
/* 可编辑控件显式还原文本光标与选择（父级 user-select 会波及表单控件内部） */
.templates-page :deep(.el-textarea__inner),
.templates-page :deep(.el-input__inner),
.templates-page :deep(.el-select__input) {
  cursor: text;
  user-select: text;
}

/* el-tabs 外壳不再套卡片（全站约定：卡片只出现在 pane 内容里），
   页面纵向间距由 .page-container 的 gap 提供 */
.editor-layout {
  margin-top: 4px;
  display: grid;
  grid-template-columns: 280px 1fr;
  gap: 16px;
  min-height: 600px;
}

/* ====== 预设配方编辑器（维度树之上，紧凑） ====== */
.recipe-editor {
  background: var(--app-hover-bg);
  border: 1px solid var(--app-border);
  border-radius: 8px;
  padding: 12px;
  margin-bottom: 12px;
  transition: background 0.25s, border-color 0.25s;
}
.recipe-editor-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
  flex-wrap: wrap;
}
.recipe-editor-title {
  font-size: 11px;
  font-weight: 600;
  color: var(--app-text);
  white-space: nowrap;
}
.recipe-editor-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  row-gap: 8px;
  flex: 1;
  min-width: 0;
}
.recipe-editor-fields {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
  flex-wrap: wrap;
}
.recipe-editor-dims {
  border-top: 1px dashed var(--app-border);
  padding-top: 6px;
}
/* 编辑器内维度选择器进一步紧凑 */
.recipe-editor-dims :deep(.dimension-selector) .dim-row {
  margin-bottom: 5px;
}
.recipe-editor-dims :deep(.module-chip) {
  padding: 3px 6px;
  font-size: 11px;
}
.recipe-editor-dims :deep(.dim-label) {
  font-size: 11.5px;
}
.recipe-editor-tip {
  font-size: 11px;
  color: var(--app-text-secondary);
  margin-top: 8px;
  line-height: 1.5;
}

/* 嵌套子面板（维度树 / 编辑区）：共用同一套卡片基准，避免两处各自漂移 */
.sub-panel {
  background: rgba(var(--app-dim-color), var(--app-card-opacity, 1));
  border: 1px solid var(--app-border);
  border-radius: 12px;
  padding: 16px;
  backdrop-filter: blur(8px);
  -webkit-backdrop-filter: blur(8px);
  transition: box-shadow 0.2s, border-color 0.2s;
}
.sub-panel:hover {
  box-shadow: var(--app-card-glow, 0 8px 28px rgba(0, 0, 0, 0.42));
}
/* 左侧维度树 */
.dim-tree {
  max-height: 70vh;
  overflow-y: auto;
}
.dim-tree-item {
  margin-bottom: 16px;
}
.dim-tree-label {
  font-size: 13px;
  font-weight: 600;
  color: var(--app-text);
  padding: 4px 0;
  border-bottom: 1px solid var(--app-border);
  margin-bottom: 6px;
  display: flex;
  justify-content: space-between;
  align-items: center;
  transition: color 0.25s, border-color 0.25s;
}
.module-tree {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.module-tree-item {
  padding: 6px 10px;
  border-radius: 4px;
  cursor: pointer;
  font-size: 13px;
  color: var(--app-text);
  display: flex;
  justify-content: space-between;
  align-items: center;
  transition: all 0.15s;
}
.module-tree-item:hover {
  background: var(--app-chip-hover-bg);
}
.module-tree-item.active {
  background: var(--app-accent-1);
  color: #fff;
}
.module-tree-item.active :deep(.el-tag) {
  --el-tag-bg-color: rgba(255,255,255,0.2);
  color: #fff;
}
.module-tree-name {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.module-flag {
  font-size: 11px;
  color: var(--app-text-secondary);
  flex-shrink: 0;
}
.module-tree-item.active .module-flag {
  color: rgba(255, 255, 255, 0.75);
}

/* 右侧编辑区 */
.edit-area {
  max-height: 70vh;
  overflow-y: auto;
}
.edit-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 8px;
  flex-wrap: wrap;
  gap: 8px;
}
.edit-actions {
  display: flex;
  gap: 8px;
}
.default-text-ref {
  font-size: 12px;
  color: var(--app-text-secondary);
  background: var(--app-hover-bg);
  padding: 10px;
  border-radius: 4px;
  white-space: pre-wrap;
  word-break: break-word;
  line-height: 1.5;
  font-family: 'Consolas', monospace;
  max-height: 200px;
  overflow-y: auto;
  margin: 0;
  transition: background 0.25s, color 0.25s;
}
/* 覆盖备份面板 */
.backup-block {
  margin-bottom: 12px;
}
.backup-block:last-child {
  margin-bottom: 0;
}
.backup-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 4px;
}
.backup-label {
  font-size: 12px;
  color: var(--app-text);
  font-weight: 600;
}
.backup-text {
  max-height: 120px;
}
.empty-hint {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  height: 100%;
  min-height: 400px;
}

/* 公共输出纪律标签页 */
.discipline-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
  margin-bottom: 12px;
}
.discipline-copy {
  min-width: 0;
}
.discipline-title {
  font-size: 15px;
  font-weight: 600;
}
.discipline-desc {
  margin-top: 6px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--app-text-secondary);
}
.discipline-actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  justify-content: flex-end;
}
.discipline-editor :deep(.el-textarea__inner) {
  font-family: 'Consolas', 'Monaco', monospace;
  font-size: 12px;
  line-height: 1.6;
}
.discipline-hint {
  margin-top: 8px;
  font-size: 12px;
  color: var(--app-text-secondary);
}
</style>
