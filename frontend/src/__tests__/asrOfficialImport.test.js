import { describe, expect, it } from 'vitest'
import { parseUnisoundOfficialBody, UNISOUND_OFFICIAL_JSON } from '../utils/asrOfficialImport'

const officialCurl = `curl --request POST \\
  --url https://maas-api.unisound.com/v1/audio/asr/tasks \\
  --header 'Authorization: Bearer <api_key>' \\
  --header 'Content-Type: application/json' \\
  --data '${UNISOUND_OFFICIAL_JSON}'`

describe('云知声官方请求体导入', () => {
  it('纯 JSON 对象直接导入，示例字段全部保留', () => {
    const result = parseUnisoundOfficialBody(UNISOUND_OFFICIAL_JSON)

    expect(result.ok).toBe(true)
    expect(result.body.file_id).toBe(871009177767936)
    expect(result.body.enable_itn).toBe(true)
    expect(result.body.enable_speaker).toBe(false)
    expect(result.body.speaker_num).toBe(2)
    expect(result.body.word_info).toBe(true)
    expect(result.body.hotwords).toEqual(['元宇宙', '区块链'])
    expect(result.json).toContain('"enable_itn": true')
  })

  it('整段 curl 原样粘贴：只取 --data 里的 JSON，不解析别的字段', () => {
    const result = parseUnisoundOfficialBody(officialCurl)

    expect(result.ok).toBe(true)
    expect(result.body.model).toBe('u2-asr')
    expect(result.body.format).toBe('mp3')
    expect(result.body.sample_rate).toBe(16000)
    expect(result.json).not.toContain('Authorization')
    expect(result.json).not.toContain('curl')
  })

  it('markdown json 代码块也能导入', () => {
    const result = parseUnisoundOfficialBody(`\`\`\`json\n${UNISOUND_OFFICIAL_JSON}\n\`\`\``)

    expect(result.ok).toBe(true)
    expect(result.body.hotwords).toHaveLength(2)
  })

  it('JSON 字符串里带花括号不会被提前截断', () => {
    const result = parseUnisoundOfficialBody('{"context": "示例 } 不是结尾", "enable_itn": true}')

    expect(result.ok).toBe(true)
    expect(result.body.context).toBe('示例 } 不是结尾')
  })

  it('非法 JSON 给出可行动错误，不静默吞掉', () => {
    const result = parseUnisoundOfficialBody("--data '{oops}")

    expect(result.ok).toBe(false)
    expect(result.error).toMatch(/合法 JSON/)
  })

  it('没有 --data 且不是 JSON 对象时明确报错', () => {
    const result = parseUnisoundOfficialBody('curl --request POST https://example.com')

    expect(result.ok).toBe(false)
    expect(result.error).toMatch(/没找到 --data/)
  })

  it('空输入给出明确提示', () => {
    const result = parseUnisoundOfficialBody('   ')

    expect(result.ok).toBe(false)
    expect(result.error).toMatch(/请先粘贴/)
  })
})
