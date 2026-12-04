import { mount, flushPromises } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import BilibiliCard from '../components/BilibiliCard.vue'

const apiMock = vi.hoisted(() => ({
  status: vi.fn(),
  qr: vi.fn(),
  qrCheck: vi.fn(),
  logout: vi.fn(),
}))
const elMessageMock = vi.hoisted(() => ({ error: vi.fn() }))

vi.mock('../utils/api', () => ({ bilibiliApi: apiMock }))
vi.mock('qrcode', () => ({
  default: { toDataURL: () => Promise.resolve('data:image/png;base64,AA') },
}))
vi.mock('element-plus', async (importOriginal) => ({
  ...(await importOriginal()),
  ElMessage: elMessageMock,
}))

const stubs = {
  'el-dialog': { props: ['modelValue'], template: '<div v-if="modelValue"><slot /></div>' },
  'el-button': { template: '<button><slot /></button>' },
  'el-icon': { template: '<span><slot /></span>' },
}

let wrappers = []

function openDialog() {
  const w = mount(BilibiliCard, { global: { stubs } })
  wrappers.push(w)
  return w
}

async function scanWith(payload) {
  const w = openDialog()
  await w.find('.bilibili-entry').trigger('click')
  await flushPromises()
  apiMock.qrCheck.mockResolvedValueOnce(payload)
  await vi.advanceTimersByTimeAsync(2000)
  await flushPromises()
  return w
}

describe('BilibiliCard 扫码结果以 /status 为准', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    apiMock.status.mockResolvedValue({ logged_in: false })
    apiMock.qr.mockResolvedValue({ url: 'https://example.com/qr', qrcode_key: 'k' })
    apiMock.qrCheck.mockResolvedValue({ code: 86101 })
  })

  afterEach(() => {
    wrappers.forEach((w) => w.unmount())
    wrappers = []
    vi.useRealTimers()
    vi.clearAllMocks()
  })

  it('扫码成功但 Cookie 没存下时不谎报「已登录」', async () => {
    const w = await scanWith({ code: 0, message: '登录成功' })
    expect(w.text()).toContain('扫码成功，但登录态未保存到本机')
    expect(w.text()).not.toContain('B站已登录')
  })

  it('/status 确认已登录才显示成功', async () => {
    apiMock.status.mockResolvedValueOnce({ logged_in: false }).mockResolvedValueOnce({ logged_in: true })
    const w = await scanWith({ code: 0, message: '登录成功' })
    expect(w.text()).toContain('B站已登录')
    expect(w.text()).not.toContain('未保存到本机')
  })

  it('二维码获取失败时展示后端原因而不是空泛文案', async () => {
    apiMock.qr.mockResolvedValue({ error: '生成失败: 风控' })
    const w = openDialog()
    await w.find('.bilibili-entry').trigger('click')
    await flushPromises()
    expect(w.text()).toContain('生成失败: 风控')
  })
})
