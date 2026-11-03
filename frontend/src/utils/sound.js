/**
 * 界面音效（2026-11-03）
 *
 * 音源：Kenney「Interface Sounds」包，CC0 1.0 公有领域（可商用、免署名），
 * 见 `public/sounds/LICENSE.md`。5 个短音（0.06~0.5s），已统一响度后转 mp3，共约 14 KB。
 *
 * 设计约束（为什么不是"点了就响"）：
 *  - 只给**有结果意义**的节点配音（任务完成/失败/待确认/提交成功），不给每次点击配音——
 *    连点几十次的列表滚动音效比没有更烦人；
 *  - 同名音效有最小间隔：批量任务 30 个子任务同时收尾时不能糊成一段噪音；
 *  - 开关持久化在 localStorage，**默认开启**；关掉后不再预加载、不播任何音；
 *  - 浏览器没有用户手势时会拒绝 play()（自动播放策略），这里只记一次 warn，不弹错——
 *    音效属于锦上添花，不该让主流程报错。
 */
import { onAiDone, onPreview } from './socket'

const SOUND_SOURCES = {
  done: '/sounds/task-done.mp3',
  failed: '/sounds/task-failed.mp3',
  notify: '/sounds/notify.mp3',
  submit: '/sounds/submit.mp3',
  toggle: '/sounds/toggle.mp3',
}

// 音量刻意压得比素材小：这几个音原素材偏亮，满音量在安静环境里很突兀
const VOLUME = { done: 0.5, failed: 0.45, notify: 0.4, submit: 0.2, toggle: 0.3 }

// 同名音效最小间隔（ms）
const MIN_GAP = { done: 1200, failed: 1200, notify: 800, submit: 200, toggle: 120 }

export const SOUND_STORAGE_KEY = 'mediasense_sound_enabled'

let enabledState = null // null = 还没读过（延迟读，便于测试改 localStorage 后再取）
const players = new Map()
const lastPlayedAt = {}
const warned = new Set()

function readEnabled() {
  try {
    const raw = localStorage.getItem(SOUND_STORAGE_KEY)
    return raw === null ? true : raw === '1'
  } catch {
    // 隐私模式 / 禁用 storage：按开启处理，本次会话内仍可用
    return true
  }
}

export function isSoundEnabled() {
  if (enabledState === null) enabledState = readEnabled()
  return enabledState
}

export function setSoundEnabled(next) {
  enabledState = !!next
  try {
    localStorage.setItem(SOUND_STORAGE_KEY, enabledState ? '1' : '0')
  } catch {
    // 写不进去不影响本次会话的开关状态
  }
  if (!enabledState) stopAll()
  return enabledState
}

export function toggleSound() {
  return setSoundEnabled(!isSoundEnabled())
}

function playerFor(name) {
  if (typeof Audio === 'undefined') return null
  let player = players.get(name)
  if (!player) {
    player = new Audio(SOUND_SOURCES[name])
    player.preload = 'auto'
    players.set(name, player)
  }
  return player
}

/** 播放一个音效；返回是否真的播了（被开关/间隔/环境拦下时返回 false） */
export function playSound(name) {
  const src = SOUND_SOURCES[name]
  if (!src) {
    console.warn(`[sound] 未知音效: ${name}`)
    return false
  }
  if (!isSoundEnabled()) return false

  const now = Date.now()
  const gap = MIN_GAP[name] ?? 200
  if (lastPlayedAt[name] && now - lastPlayedAt[name] < gap) return false

  const player = playerFor(name)
  if (!player) return false

  lastPlayedAt[name] = now
  try {
    player.currentTime = 0
    player.volume = VOLUME[name] ?? 0.4
    const playing = player.play()
    if (playing && typeof playing.catch === 'function') {
      playing.catch((err) => {
        // 自动播放被拒/音频解码失败：每个音效只提醒一次，避免控制台刷屏
        if (warned.has(name)) return
        warned.add(name)
        console.warn(`[sound] 播放 ${name} 失败（${err?.message || err}）`)
      })
    }
    return true
  } catch (err) {
    if (!warned.has(name)) {
      warned.add(name)
      console.warn(`[sound] 播放 ${name} 异常（${err?.message || err}）`)
    }
    return false
  }
}

/** 关掉音效时把正在响的截断 */
export function stopAll() {
  for (const player of players.values()) {
    try {
      player.pause()
      player.currentTime = 0
    } catch {
      // 还没加载出元数据时 currentTime 赋值会抛，忽略即可
    }
  }
}

/**
 * 全局任务音效：完成/失败/待确认。
 * 只挂一次（main.js），不要在每个视图里各挂一份——HomeView 与 ResultView 同时活着时
 * （keep-alive）同一件事会播两遍。
 * @returns {() => void} 解绑函数
 */
export function installJobSounds() {
  const offDone = onAiDone((data = {}) => {
    // 用户自己点的取消不配音效：手上的动作已经给了反馈
    if (data.cancelled) return
    playSound(data.success ? 'done' : 'failed')
  })
  const offPreview = onPreview(() => playSound('notify'))
  return () => {
    offDone()
    offPreview()
  }
}
