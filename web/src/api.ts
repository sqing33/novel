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
export const kinds = { volume: '卷纲建议', arc: '故事弧建议', plan: '生成章纲', draft: '生成正文', polish: '局部润色', batch: '批量续写', extract: '提取记忆', expansion: '短篇扩写', diagnose: '诊断问题', repair: '一键修复' }
export const severityText = { high: '高', medium: '中', low: '低' } as const
export const fixText = { local: '局部改写', regenerate: '整章重生成' } as const
export interface QualityIssue {
  id: string
  type: string
  severity: 'high' | 'medium' | 'low'
  chapter: number
  paragraph: number
  quote: string
  message: string
  other: number
  evidence: string
  fix: 'local' | 'regenerate'
  suggestion: string
  instruction: string
  source: string
  status: string
}
export interface QualityReport {
  id: string
  chapter_id: string
  chapter_idx: number
  rev: number
  stale: boolean
  summary: string
  model: string
  run_id: string
  created: string
  issues: QualityIssue[]
}
export interface QualityChapter {
  chapter_id: string
  idx: number
  title: string
  status: 'draft' | 'final' | 'stale'
  rev: number
  flagged: boolean
  flag: { reason: string; source: string; severity: string; updated: string } | null
  report: QualityReport | null
  issues: QualityIssue[]
  summary: string
  stale: boolean
  blocking: number
}
export interface BookIssues {
  book_id: string
  chapters: QualityChapter[]
  total_issues: number
  blocking_issues: number
  flagged_count: number
}
export interface RepairStep {
  attempt: number
  action: string
  issue_ids: string[]
  replacements?: { paragraph: number; before: string; after: string }[]
  after_rev?: number
  after_chars?: number
  error?: string
}
export interface RepairRecord {
  id: string
  chapter_id: string
  chapter_idx: number
  status: 'running' | 'fixed' | 'clean' | 'failed'
  mode: 'auto' | 'local' | 'regenerate'
  max_attempts: number
  attempts: number
  before_rev: number
  after_rev: number
  error: string
  run_id: string
  rolled_back: string | null
  created: string
  updated: string
  issues_before_count: number
  issues_after_count: number
  blocking_after: number
  issues_before?: QualityIssue[]
  issues_after?: QualityIssue[]
  steps?: RepairStep[]
  original?: Partial<Chapter>
}
export const states = { running: '进行中', failed: '失败', stopped: '已停止', done: '已完成', interrupted: '已中断' }
export const statuses = { draft: '草稿', final: '已定稿', stale: '待复核' }
export interface Run {
  action?: 'plan' | 'write' | 'finish' | 'audit' | 'repair' | 'agent'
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
  judge_model: string
  judge_input_price: number
  judge_output_price: number
  agent_auto_apply: number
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
  judge_model: string
  judge_input_price: number
  judge_output_price: number
  judge_reasoning_effort: string
  agent_max_turns: number
  agent_max_cost: number
  agent_auto_apply: number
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
