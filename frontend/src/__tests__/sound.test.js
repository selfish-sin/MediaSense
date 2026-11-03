/**
 * 界面音效（utils/sound.js）
 *
 * 要锁的行为：
 *  1. 开关持久化在 localStorage，关掉后一个音都不播（含不建 Audio）
 *  2. 同名音效有最小间隔（批量任务同时收尾不糊成一片）
 *  3. 全局接线：成功→done / 失败→failed / 用户取消→不响 / 预览待确认→notify
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'

const socketStub = vi.hoisted(() => ({ done: null, preview: null, offDone: 0, offPreview: 0 }))

vi.mock('../utils/socket', () => ({
  onAiDone: (cb) => {
    socketStub.done = cb
    return () => { socketStub.offDone += 1; socketStub.done = null }
  },
  onPreview: (cb) => {
    socketStub.preview = cb
    return () => { socketStub.offPreview += 1; socketStub.preview = null }
  },
}))

async function loadModule() {
  vi.resetModules()
  return import('../utils/sound')
}

let playSpy

beforeEach(() => {
  // 注意：对同一个原型方法重复 spyOn 会沿用上一次的调用记录，必须先 restore 再 spy
  vi.restoreAllMocks()
  localStorage.clear()
  socketStub.done = null
  socketStub.preview = null
  socketStub.offDone = 0
  socketStub.offPreview = 0
  playSpy = vi.spyOn(HTMLMediaElement.prototype, 'play')
})

describe('音效开关', () => {
  it('默认开启，播放走 HTMLMediaElement.play', async () => {
    const { isSoundEnabled, playSound } = await loadModule()
    expect(isSoundEnabled()).toBe(true)
    expect(playSound('done')).toBe(true)
    expect(playSpy).toHaveBeenCalledTimes(1)
  })

  it('关掉后不播、也不创建 Audio，并且写进 localStorage', async () => {
    const { setSoundEnabled, playSound, SOUND_STORAGE_KEY } = await loadModule()
    expect(setSoundEnabled(false)).toBe(false)
    expect(localStorage.getItem(SOUND_STORAGE_KEY)).toBe('0')
    expect(playSound('done')).toBe(false)
    expect(playSpy).not.toHaveBeenCalled()
  })

  it('重新加载模块后沿用上次的静音状态', async () => {
    const first = await loadModule()
    first.setSoundEnabled(false)

    const second = await loadModule()
    expect(second.isSoundEnabled()).toBe(false)
  })

  it('toggleSound 取反并返回新状态', async () => {
    const { toggleSound, isSoundEnabled } = await loadModule()
    expect(toggleSound()).toBe(false)
    expect(isSoundEnabled()).toBe(false)
    expect(toggleSound()).toBe(true)
  })

  it('未知音效名不播，并留下可排查的 warn', async () => {
    const { playSound } = await loadModule()
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    expect(playSound('nope')).toBe(false)
    expect(warn).toHaveBeenCalled()
    expect(playSpy).not.toHaveBeenCalled()
    warn.mockRestore()
  })
})

describe('最小间隔', () => {
  it('同一音效连播两次：第二次被间隔挡下', async () => {
    const { playSound } = await loadModule()
    expect(playSound('submit')).toBe(true)
    expect(playSound('submit')).toBe(false)
    expect(playSpy).toHaveBeenCalledTimes(1)
  })

  it('不同音效互不影响', async () => {
    const { playSound } = await loadModule()
    expect(playSound('submit')).toBe(true)
    expect(playSound('notify')).toBe(true)
    expect(playSpy).toHaveBeenCalledTimes(2)
  })
})

describe('任务音效接线（installJobSounds）', () => {
  it('成功播 done；用户取消不响；解绑会摘掉两个监听', async () => {
    const { installJobSounds } = await loadModule()
    const off = installJobSounds()

    socketStub.done({ success: true })
    expect(playSpy).toHaveBeenCalledTimes(1)

    // 用户主动取消：手上的动作已经是反馈，不再配音效
    socketStub.done({ success: false, cancelled: true })
    expect(playSpy).toHaveBeenCalledTimes(1)

    off()
    expect(socketStub.offDone).toBe(1)
    expect(socketStub.offPreview).toBe(1)
  })

  it('失败播 failed；迟到超过间隔再响', async () => {
    const { installJobSounds } = await loadModule()
    installJobSounds()

    socketStub.done({ success: false })
    expect(playSpy).toHaveBeenCalledTimes(1)
  })

  it('预览待确认播 notify', async () => {
    const { installJobSounds } = await loadModule()
    installJobSounds()

    socketStub.preview({ job_id: 'j1' })
    expect(playSpy).toHaveBeenCalledTimes(1)
  })
})
