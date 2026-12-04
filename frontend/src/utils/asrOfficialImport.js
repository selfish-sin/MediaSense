/**
 * 云知声 U2-ASR 官方请求体导入（专用，不做通用 curl 解析器）。
 *
 * 只认两种输入：
 * 1. 官方 curl 里的 JSON 对象（--data '{...}'，可整段 curl 原样粘贴）
 * 2. 纯 JSON 对象（含 ```json 代码块包裹）
 *
 * file_id / model / format / sample_rate / channel 由运行时生成，示例值仅作占位；
 * 后端 _request_unisound_async 会强制覆盖这些字段，避免拿文档里的示例 file_id 去建任务。
 */
export const UNISOUND_ENDPOINT = 'https://maas-api.unisound.com/v1'
export const UNISOUND_MODEL = 'u2-asr'

export const UNISOUND_OFFICIAL_JSON = `{
  "file_id": 871009177767936,
  "model": "u2-asr",
  "format": "mp3",
  "sample_rate": 16000,
  "enable_itn": true,
  "channel": 1,
  "enable_speaker": false,
  "speaker_num": 2,
  "word_info": true,
  "context": "上下文信息（限制500字）",
  "hotwords": [
    "元宇宙",
    "区块链"
  ]
}`

/** 从 start 处的 '{' 找到配对 '}'，跳过 JSON 字符串里的花括号。 */
function findClosingBrace(text, start) {
  let depth = 0
  let inString = false
  let escaped = false
  for (let i = start; i < text.length; i++) {
    const ch = text[i]
    if (inString) {
      if (escaped) escaped = false
      else if (ch === '\\') escaped = true
      else if (ch === '"') inString = false
      continue
    }
    if (ch === '"') inString = true
    else if (ch === '{') depth++
    else if (ch === '}') {
      depth--
      if (depth === 0) return i
    }
  }
  return -1
}

function normalizeRaw(raw) {
  let text = String(raw || '').trim()
  const fenced = text.match(/^```(?:json)?\s*([\s\S]*?)\s*```$/i)
  if (fenced) text = fenced[1].trim()
  return text
}

/**
 * @returns {{ok: true, body: object, json: string} | {ok: false, error: string}}
 */
export function parseUnisoundOfficialBody(raw) {
  const text = normalizeRaw(raw)
  if (!text) {
    return { ok: false, error: '请先粘贴官方文档里的 JSON 或 curl 命令' }
  }

  let jsonText
  if (text.startsWith('{')) {
    const end = findClosingBrace(text, 0)
    if (end < 0) {
      return { ok: false, error: 'JSON 缺少结尾的 }，请检查是否复制完整' }
    }
    jsonText = text.slice(0, end + 1)
  } else {
    const match = text.match(/--data(?:-raw|-binary)?\s*=?\s*/i)
    if (!match) {
      return { ok: false, error: '没找到 --data 参数；请粘贴完整 curl 命令，或只粘 JSON 对象' }
    }
    const rest = text.slice(match.index + match[0].length)
    const start = rest.indexOf('{')
    if (start < 0) {
      return { ok: false, error: '--data 后面没有找到 JSON 对象 {...}' }
    }
    const end = findClosingBrace(rest, start)
    if (end < 0) {
      return { ok: false, error: '--data 里的 JSON 缺少结尾的 }，请检查是否复制完整' }
    }
    jsonText = rest.slice(start, end + 1)
  }

  let body
  try {
    body = JSON.parse(jsonText)
  } catch (e) {
    return { ok: false, error: `官方请求体不是合法 JSON：${e.message}` }
  }
  if (!body || typeof body !== 'object' || Array.isArray(body)) {
    return { ok: false, error: '官方请求体必须是 JSON 对象 {...}' }
  }
  return { ok: true, body, json: JSON.stringify(body, null, 2) }
}
