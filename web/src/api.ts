export interface Book {
  expansion?: boolean
  id: string
  title: string
  premise: string
  genre: string
  rules: string
  style: string
  banned: string
  budget: number
  updated: string
}
export interface Volume { id: string; title: string; outline: string }
export interface Arc extends Volume { volume_id: string }
export interface Change {
  kind: '人物' | '伏笔' | '信息差'
  name: string
  field: string
  value: string
  quote: string
}
export interface Chapter {
  id: string
  arc_id: string
  idx: number
  title: string
  plan: string
  content: string
  summary: string
  changes: Change[]
  status: 'draft' | 'final' | 'stale'
  rev: number
  locked: boolean
}
export type Fields = Pick<Chapter, 'title' | 'plan' | 'content' | 'summary' | 'changes'>
export interface Context { text: string; tokens: number; dropped: string[]; facts: Change[] }
export interface Review { errors: string[]; warnings: string[] }
export const kinds = { volume: '卷纲建议', arc: '故事弧建议', plan: '生成章纲', draft: '生成正文', polish: '局部润色', batch: '批量续写', extract: '提取记忆', expansion: '短篇扩写' }
export const states = { running: '进行中', failed: '失败', stopped: '已停止', done: '已完成', interrupted: '已中断' }
export const statuses = { draft: '草稿', final: '已定稿', stale: '待复核' }
export interface Run {
  action?: 'plan' | 'write' | 'finish' | 'audit'
  count?: number
  id: string
  chapter_id: string
  kind: keyof typeof kinds
  status: keyof typeof states
  output: string
  error: string
  progress: string
  cost: number
}
export interface ExpansionPlan {
  facts: { kind: string; text: string; quote: string }[]
  synopsis: string
  ending: string
  volumes: {
    title: string
    outline: string
    arcs: { title: string; outline: string; chapters: { title: string; plan: string; words: number }[] }[]
  }[]
}
export interface Expansion {
  source: string
  target: number
  chapter_words: number
  revision: number
  plan: ExpansionPlan | null
  confirmed: boolean
  words: number
  total: number
  final: number
  complete: boolean
  issues: { kind: string; message: string; chapter: number; quote: string; other: number; evidence: string }[]
  run: Run | null
  usage: Detail['usage']
  limit: number
  base_url: string
  reserved: number
  audit_cursor: number
  estimated: boolean
  model: string
  input_price: number
  output_price: number
}
export interface Asset {
  id: string
  name: string
  kind: 'character' | 'scene'
  chapter_id: string
  paragraph: number
  prompt: string
  url: string
  selected: boolean
}
export interface Detail {
  book: Book
  volumes: Volume[]
  arcs: Arc[]
  chapters: Chapter[]
  runs: Run[]
  assets: Asset[]
  usage: { input: number; output: number; cost: number }
}
export interface Settings {
  base_url: string
  model: string
  has_key: boolean
  image_url: string
  image_model: string
  has_image_key: boolean
  input_price: number
  output_price: number
  image_price: number
  reasoning_effort: string
}
export class ApiError extends Error {
  constructor(message: string, readonly status: number) { super(message) }
}
export function message(e: unknown) {
  return e instanceof TypeError ? '连接失败，请检查本地服务后重试。' : e instanceof Error ? e.message : '操作失败，请重试。'
}
export async function request(path: string, method = 'GET', data?: unknown) {
  const form = data instanceof FormData
  const res = await fetch('/api' + path, {
    method, cache: 'no-store',
    headers: data && !form ? { 'Content-Type': 'application/json' } : {},
    body: form ? data : JSON.stringify(data),
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({}))
    throw new ApiError(typeof err.detail === 'string' ? err.detail : '请求失败（' + res.status + '）', res.status)
  }
  return res
}
export async function api<T>(path: string, method?: string, data?: unknown): Promise<T> {
  return (await request(path, method, data)).json()
}
export const words = (text: string) => text.replace(/\s/g, '').length.toLocaleString('zh-CN')
export const amount = (value: number) => Number(value.toFixed(6)).toLocaleString('zh-CN', { maximumFractionDigits: 6 })
export const chapterName = (c: Chapter) => '第' + c.idx + '章 ' + c.title
