import { describe, expect, it, vi, beforeEach } from 'vitest'

import { useFileUploadQueue } from '../composables/useFileUploadQueue'

// element-plus 只用 ElMessage 提示，测试里桩掉（不引真实组件库）
vi.mock('element-plus', () => ({
  ElMessage: { error: vi.fn(), warning: vi.fn(), success: vi.fn(), info: vi.fn() },
}))

function file(name, size = 1024) {
  return { name, size }
}

/** 造一个可控的上传实现：按名字决定成功/失败/挂起 */
function makeUploader() {
  const calls = []
  const pending = []
  const uploader = vi.fn(async (f, { onProgress, signal } = {}) => {
    calls.push(f.name)
    onProgress?.(50)
    if (f.name.includes('慢')) {
      // 挂起直到 signal 触发：用来验证并发上限
      await new Promise((resolve, reject) => {
        pending.push({ resolve, reject })
        signal?.addEventListener?.('abort', () => {
          const err = new Error('canceled')
          err.name = 'CanceledError'
          reject(err)
        })
      })
    }
    if (f.name.includes('坏')) throw new Error('磁盘满了')
    return { filePath: `/staged/${f.name}`, fileName: f.name }
  })
  return { uploader, calls, pending }
}

const flush = () => new Promise(r => setTimeout(r, 0))

describe('useFileUploadQueue', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('入队后逐个上传，完成的进 readyItems', async () => {
    const { uploader } = makeUploader()
    const q = useFileUploadQueue({ upload: uploader, notify: vi.fn() })

    q.addFiles([file('a.mp4'), file('b.srt')])
    await flush()

    expect(uploader).toHaveBeenCalledTimes(2)
    expect(q.items.value.map(i => i.status)).toEqual(['done', 'done'])
    expect(q.getReadyFiles().map(f => f.filePath)).toEqual(['/staged/a.mp4', '/staged/b.srt'])
  })

  it('上传并发不超过 2', async () => {
    const { uploader } = makeUploader()
    const q = useFileUploadQueue({ upload: uploader, notify: vi.fn() })

    q.addFiles([file('慢1.mp4'), file('慢2.mp4'), file('慢3.mp4')])
    await flush()

    expect(uploader).toHaveBeenCalledTimes(2)   // 第 3 个在等槽位
    expect(q.pendingCount.value).toBe(3)
  })

  it('超限文件被拒绝并说明原因，不进队列', () => {
    const { uploader } = makeUploader()
    const notify = vi.fn()
    const q = useFileUploadQueue({ upload: uploader, notify })

    q.addFiles([file('big.mp4', 9 * 1024 ** 3)])

    expect(uploader).not.toHaveBeenCalled()
    expect(q.items.value).toHaveLength(0)
    expect(notify).toHaveBeenCalled()
    expect(notify.mock.calls[0][1]).toContain('8GB')
  })

  it('超过数量上限的整批被拒', () => {
    const { uploader } = makeUploader()
    const notify = vi.fn()
    const q = useFileUploadQueue({ upload: uploader, notify })

    q.addFiles(Array.from({ length: 31 }, (_, i) => file(`f${i}.mp4`)))

    expect(uploader).not.toHaveBeenCalled()
    expect(q.items.value).toHaveLength(0)
    expect(notify.mock.calls[0][1]).toContain('30')
  })

  it('单个文件失败不影响其它文件，且可重试', async () => {
    const { uploader } = makeUploader()
    const notify = vi.fn()
    const q = useFileUploadQueue({ upload: uploader, notify })

    q.addFiles([file('坏.mp4'), file('好.mp4')])
    await flush()

    const bad = q.items.value.find(i => i.name === '坏.mp4')
    const good = q.items.value.find(i => i.name === '好.mp4')
    expect(bad.status).toBe('error')
    expect(bad.error).toContain('磁盘满了')
    expect(good.status).toBe('done')
    expect(notify).toHaveBeenCalled()   // 失败必须可见

    // 重试（这次文件不叫"坏"了 → 成功）
    bad.raw = file('好2.mp4')
    q.retry(bad.uid)
    await flush()
    expect(q.items.value.find(i => i.uid === bad.uid).status).toBe('done')
  })

  it('移除与清空', async () => {
    const { uploader } = makeUploader()
    const q = useFileUploadQueue({ upload: uploader, notify: vi.fn() })

    q.addFiles([file('a.mp4')])
    await flush()
    q.remove(q.items.value[0].uid)
    expect(q.items.value).toHaveLength(0)

    q.addFiles([file('b.mp4')])
    await flush()
    q.clear()
    expect(q.items.value).toHaveLength(0)
  })

  it('提交后按路径摘掉已提交的文件，其余保留', async () => {
    const { uploader } = makeUploader()
    const q = useFileUploadQueue({ upload: uploader, notify: vi.fn() })

    q.addFiles([file('a.mp4'), file('b.mp4')])
    await flush()

    q.removeByPaths(['/staged/a.mp4'])
    expect(q.items.value.map(i => i.name)).toEqual(['b.mp4'])
  })
})
