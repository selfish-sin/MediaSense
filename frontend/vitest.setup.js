/**
 * vitest 全局 setup（2026-11-03）
 *
 * jsdom 没有实现 `HTMLMediaElement.prototype.play()`：不 stub 的话每次调用都会往
 * 控制台抛 `Error: Not implemented: HTMLMediaElement.prototype.play`——真实失败会被这行
 * 噪音淹没。音效逻辑本身（开关/最小间隔/事件接线）由 `sound.test.js` 断言。
 */
// 注意：`// @vitest-environment node` 的套件（bgStore.test.js）里没有 DOM，必须跳过
if (typeof HTMLMediaElement !== 'undefined') {
  HTMLMediaElement.prototype.play = () => Promise.resolve()
  HTMLMediaElement.prototype.pause = () => {}
}
