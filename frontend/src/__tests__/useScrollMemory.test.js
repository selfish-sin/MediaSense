import { describe, it, expect, beforeEach, vi, afterEach } from 'vitest'
import { defineComponent, h, reactive, nextTick, createApp } from 'vue'
import { useScrollMemory } from '../composables/useScrollMemory'

/** 造一个可滚动的假容器：内容高度 2000，视口 500；记录注册的 scroll 回调 */
function makeScroller() {
  const scroller = {
    scrollTop: 0,
    scrollHeight: 2000,
    clientHeight: 500,
    handler: null,
    addEventListener: vi.fn((type, fn) => { if (type === 'scroll') scroller.handler = fn }),
    removeEventListener: vi.fn(),
  }
  return scroller
}

/** 所有挂载过的 app：afterEach 必须逐个卸载，否则残留的 watcher/延迟恢复
 *  会跨用例写脏下一个用例的 scroller（表现为随机的 scrollTop 归零）。 */
let mounted = []

/**
 * 把 composable 挂在一个真实组件里跑（需要组件作用域才能用 onMounted/watch）
 * @param {() => object} setup 组件 setup，内部调用 useScrollMemory
 */
function mountWith(setup) {
  const app = createApp(defineComponent({ setup, render: () => h('div') }))
  const root = document.createElement('div')
  document.body.appendChild(root)
  const vm = app.mount(root)
  mounted.push(app)
  return { app, vm, root }
}

describe('useScrollMemory', () => {
  let scroller

  beforeEach(() => {
    scroller = makeScroller()
    vi.stubGlobal('requestAnimationFrame', (cb) => setTimeout(cb, 0))
    vi.stubGlobal('cancelAnimationFrame', (id) => clearTimeout(id))
  })

  afterEach(() => {
    mounted.splice(0).forEach((app) => app.unmount())
    vi.unstubAllGlobals()
    document.body.innerHTML = ''
  })

  it('切走时记下旧页面位置，切回时恢复到原处', async () => {
    const route = reactive({ path: '/models' })
    mountWith(() => {
      useScrollMemory({ route, getScroller: () => scroller, settleMs: 0 })
      return () => h('div')
    })

    scroller.scrollTop = 830
    route.path = '/history' // 切走
    await nextTick()
    route.path = '/models' // 切回
    await nextTick()
    await new Promise((r) => setTimeout(r, 10))

    expect(scroller.scrollTop).toBe(830)
  })

  it('切页瞬间容器被归零，不会把已记住的位置删掉（真实竞态）', async () => {
    const route = reactive({ path: '/history' })
    mountWith(() => {
      useScrollMemory({ route, getScroller: () => scroller, settleMs: 200 })
      return () => h('div')
    })

    // 用户滚到 660 并停下（滚动事件已记账）
    scroller.scrollTop = 660
    scroller.handler()
    expect(scroller.scrollTop).toBe(660)

    // 点进详情：切页瞬间浏览器把容器归零，watch 里再读一次只能是 0
    route.path = '/result/job-1'
    scroller.scrollTop = 0
    await nextTick()
    await new Promise((r) => setTimeout(r, 10))

    // 回历史：不能因为那一次 0 就落在顶部
    route.path = '/history'
    await nextTick()
    await new Promise((r) => setTimeout(r, 10))
    expect(scroller.scrollTop).toBe(660)
  })

  it('切页后 ~60ms 才到的归零 scroll 事件不会污染记忆', async () => {
    const route = reactive({ path: '/history' })
    mountWith(() => {
      useScrollMemory({ route, getScroller: () => scroller, settleMs: 200 })
      return () => h('div')
    })

    scroller.scrollTop = 480
    scroller.handler()
    route.path = '/models'
    await nextTick()

    // 浏览器在切页之后才派发归零事件：此时 route.path 已是新页面
    scroller.scrollTop = 0
    scroller.handler()

    route.path = '/history'
    await nextTick()
    await new Promise((r) => setTimeout(r, 10))
    expect(scroller.scrollTop).toBe(480)
  })

  it('第一次进某页面（无记忆）时落在顶部而不是报错', async () => {
    const route = reactive({ path: '/models' })
    mountWith(() => {
      useScrollMemory({ route, getScroller: () => scroller, settleMs: 0 })
      return () => h('div')
    })

    route.path = '/templates'
    await nextTick()
    await new Promise((r) => setTimeout(r, 10))

    expect(scroller.scrollTop).toBe(0)
  })

  it('用户真的滚回顶部后清掉记忆，不把 0 值留给下一次恢复', async () => {
    const route = reactive({ path: '/models' })
    let mem = null
    mountWith(() => {
      mem = useScrollMemory({ route, getScroller: () => scroller, settleMs: 0 }).memory
      return () => h('div')
    })

    scroller.scrollTop = 500
    route.path = '/history' // 切走 → 记下 500
    await nextTick()
    expect(mem.get('/models')).toBe(500)

    // 用户手动滚回顶部（真实滚动事件，不在静默窗内）
    scroller.scrollTop = 0
    scroller.handler()
    expect(mem.has('/history')).toBe(false)
  })

  it('记忆 key 只看 path：query 变化不应视为换页面', async () => {
    const route = reactive({ path: '/', query: {} })
    mountWith(() => {
      useScrollMemory({ route, getScroller: () => scroller, settleMs: 0 })
      return () => h('div')
    })

    scroller.scrollTop = 420
    route.query = { rerun: 'job-1' } // 同一页面，只是 query 变了
    await nextTick()
    await new Promise((r) => setTimeout(r, 10))

    expect(scroller.scrollTop).toBe(420)
  })

  it('容器为 window 时用 scrollY/scrollTo 记账', async () => {
    const spy = vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
    Object.defineProperty(window, 'scrollY', { value: 260, writable: true, configurable: true })
    const route = reactive({ path: '/models' })

    mountWith(() => {
      useScrollMemory({ route, getScroller: () => window, settleMs: 0 })
      return () => h('div')
    })

    route.path = '/history'
    await nextTick()
    route.path = '/models'
    await nextTick()
    await new Promise((r) => setTimeout(r, 10))

    expect(spy).toHaveBeenCalledWith(0, 260)
    spy.mockRestore()
  })

  it('组件销毁时移除监听并取消待执行的恢复', async () => {
    const removeSpy = vi.spyOn(window, 'removeEventListener')
    const route = reactive({ path: '/models' })
    const { app } = mountWith(() => {
      useScrollMemory({ route, getScroller: () => scroller, settleMs: 0 })
      return () => h('div')
    })

    app.unmount()
    expect(removeSpy).toHaveBeenCalledWith('scroll', expect.any(Function))
    removeSpy.mockRestore()
  })
})
