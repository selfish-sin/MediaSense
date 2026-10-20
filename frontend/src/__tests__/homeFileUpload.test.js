import { describe, expect, it, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'

import HomeInputPanel from '../components/HomeInputPanel.vue'

// element-plus 只用 ElMessage 提示，测试里桩掉
vi.mock('element-plus', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    ElMessage: { error: vi.fn(), warning: vi.fn(), success: vi.fn(), info: vi.fn() },
  }
})

const postMock = vi.hoisted(() => vi.fn())
vi.mock('../utils/api.js', () => ({ default: { post: postMock } }))

const UploadStub = {
  name: 'ElUpload',
  props: ['onChange'],
  methods: { clearFiles() {} },
  template: '<div class="upload-stub"><slot /></div>',
}

function mountPanel() {
  return mount(HomeInputPanel, {
    props: {
      inputType: 'file',
      inputUrl: '',
      inputText: '',
      batchUrls: '',
      batchResult: null,
    },
    global: {
      stubs: {
        'el-card': { template: '<div><slot name="header" /><slot /></div>' },
        'el-radio-group': { template: '<div><slot /></div>' },
        'el-radio-button': true,
        'el-input': true,
        'el-icon': { template: '<i><slot /></i>' },
        'el-button': { template: '<button @click="$emit(\'click\')"><slot /></button>' },
        'el-upload': UploadStub,
      },
    },
  })
}

function pickFile(wrapper, name, size = 1024) {
  const upload = wrapper.findComponent(UploadStub)
  // 用真 File：FormData.append 收普通对象会变成字符串 "[object Object]"
  const raw = new File(['x'.repeat(size)], name)
  upload.props('onChange')({ status: 'ready', raw })
}

// 上传链路里有动态 import + promise，多刷几轮让队列走完
async function settle() {
  for (let i = 0; i < 6; i++) await flushPromises()
}

describe('HomeInputPanel 多选上传', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    postMock.mockImplementation(async (url, formData) => {
      if (url === '/jobs/upload') {
        const file = formData.get('file')
        return { success: true, file_path: `/staged/${file.name}`, file_name: file.name }
      }
      return { success: true }
    })
  })

  it('多选后逐个显示文件行，上传完成标记为已上传', async () => {
    const wrapper = mountPanel()
    pickFile(wrapper, '第01讲.mp4')
    pickFile(wrapper, '第02讲.mp4')
    await settle()

    const rows = wrapper.findAll('.upload-row')
    expect(rows).toHaveLength(2)
    expect(wrapper.text()).toContain('第01讲.mp4')
    expect(wrapper.text()).toContain('第02讲.mp4')
    expect(wrapper.text()).toContain('已上传')
    expect(postMock).toHaveBeenCalledTimes(2)
  })

  it('提交时能取到全部已上传文件（父组件靠这个批量提交）', async () => {
    const wrapper = mountPanel()
    pickFile(wrapper, 'a.mp4')
    pickFile(wrapper, 'b.srt')
    await settle()

    const ready = wrapper.vm.getReadyFiles()
    expect(ready.map(f => f.name)).toEqual(['a.mp4', 'b.srt'])
    expect(ready.map(f => f.filePath)).toEqual(['/staged/a.mp4', '/staged/b.srt'])
  })

  it('提交后按路径摘掉已提交的文件', async () => {
    const wrapper = mountPanel()
    pickFile(wrapper, 'a.mp4')
    pickFile(wrapper, 'b.srt')
    await settle()

    wrapper.vm.removeSubmitted(['/staged/a.mp4'])
    await flushPromises()
    expect(wrapper.findAll('.upload-row')).toHaveLength(1)
    expect(wrapper.text()).toContain('b.srt')
  })

  it('移除按钮从列表里删掉该文件', async () => {
    const wrapper = mountPanel()
    pickFile(wrapper, 'a.mp4')
    await settle()

    const removeIcon = wrapper.find('.upload-row-remove')
    expect(removeIcon.exists()).toBe(true)
    await removeIcon.trigger('click')
    await flushPromises()
    expect(wrapper.findAll('.upload-row')).toHaveLength(0)
  })

  it('未选文件时不显示列表', () => {
    const wrapper = mountPanel()
    expect(wrapper.find('.upload-list').exists()).toBe(false)
  })
})
