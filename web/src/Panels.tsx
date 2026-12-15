import { useState, type ReactNode } from 'react'
import { CheckCheck, CircleDollarSign, ClipboardCheck, History, Images, ListRestart, NotebookTabs, Plus, RefreshCw, RotateCcw, ScanText, Sparkles, Square, Trash2, WandSparkles, X } from 'lucide-react'
import { amount, api, chapterName, kinds, states, statuses, words, type Change, type Chapter, type Context, type Detail, type Fields, type Review, type Run } from './api'
import { CopyText, Spinner, useTask } from './common'
import { Gallery } from './Gallery'

export const panels = {
  review: ['审校定稿', ClipboardCheck], memory: ['章节记忆', NotebookTabs], context: ['上下文', ScanText],
  polish: ['文风润色', WandSparkles], history: ['历史版本', History], gallery: ['插图库', Images],
  runs: ['批量与任务', ListRestart], cost: ['用量成本', CircleDollarSign],
} as const
export type Panel = keyof typeof panels
export type Start = (kind: Run['kind'], count?: number, instruction?: string, retry?: Run) => void
export type Selection = { chapter: string; start: number; end: number; text: string; content: string }
export interface Props {
  feedback: ReactNode
  data: Detail
  c?: Chapter
  panel: Panel
  open: (p?: Panel) => void
  settings: () => void
  edit: (patch: Partial<Fields>) => void
  disabled: boolean
  start: Start
  stop: () => void
  flush: () => Promise<void>
  commit: () => void
  refreshImages: () => Promise<void>
  selection?: Selection
  preview?: Run
  adopt: () => void
  select: (c: Chapter) => void
}
function ReviewPane({ c, disabled, edit, open, commit, flush, start }: Props & { c: Chapter }) {
  const [result, set] = useState<{ output: Review; text: string }>()
  const task = useTask()
  const text = JSON.stringify([c.title, c.content, c.plan, c.summary, c.changes])
  function check() {
    void task.run(async () => {
      await flush()
      set({ output: await api<Review>('/chapters/' + c.id + '/check', 'POST'), text })
    })
  }
  const review = result?.text === text ? result?.output : undefined
  return <>
    <section className="stack"><div className="between"><h4>章节摘要</h4><button className="link small" disabled={disabled || !c.content} onClick={() => start('extract')}><Sparkles/>提取摘要与记忆</button></div>
      <textarea aria-label="章节摘要" rows={5} disabled={disabled} placeholder="概括本章推进的情节、冲突与结局…" value={c.summary} onChange={e => edit({ summary: e.target.value })}/>
      <button onClick={() => open('memory')}><NotebookTabs/>查看记忆变更（{c.changes.length}）</button>
      <p>改动正文会清空本章摘要和变更。修改定稿可能使后续章节需要复核。</p>
    </section>
    <section className="stack"><h4>定稿检查</h4>
      <button onClick={check} disabled={disabled || task.working}>{task.working ? <Spinner/> : <ClipboardCheck/>}运行审校</button>
      {task.status}{review ? <>
        {review.errors.length === 0 && <div className="success">审校通过，无阻断项。</div>}
        {review.errors.map((e, i) => <div key={i} className="danger">{e}</div>)}
        {review.warnings.map((w, i) => <div key={i} className="warning">{w}</div>)}
      </> : <p>{result ? '章节已改动，请重新审校。' : '审校将检查本章内容与记忆引句。'}</p>}
      <button className="primary" disabled={disabled || task.working || !!review?.errors.length || c.status === 'final'} onClick={commit}><CheckCheck/>{c.status === 'final' ? '已定稿' : c.status === 'stale' ? '复核并重新定稿' : '确认定稿'}</button>
    </section>
  </>
}
function Ledger({ data, select }: Pick<Props, 'data' | 'select'>) {
  const [filter, setFilter] = useState('全部')
  const [query, search] = useState('')
  const groups = new Map<string, { entry: Change; chapter: Chapter }[]>()
  for (const chapter of data.chapters) {
    if (chapter.status !== 'final') continue
    for (const entry of chapter.changes) {
      const key = JSON.stringify([entry.kind, entry.name, entry.field])
      const history = groups.get(key) || []
      history.push({ entry, chapter })
      groups.set(key, history)
    }
  }
  const visible = Array.from(groups.values()).filter(rows => {
    const { entry } = rows.at(-1)!
    const matches = filter === '全部' || filter === entry.kind || (filter === '未收伏笔' && entry.kind === '伏笔' && !/^(已?回收|已?收束|已?解决|已?揭晓|已?废弃|已?放弃)$/.test(entry.value.trim()))
    return matches && rows.some(({ entry }) => Object.values(entry).join(' ').includes(query.trim()))
  })
  return <details><summary>全书记忆台账 · {groups.size} 项</summary>
    <div className="stack inset"><p>仅统计各章当前定稿。展开可追溯变更和原文。</p>
      <select aria-label="记忆筛选" value={filter} onChange={e => setFilter(e.target.value)}>{['全部','人物','伏笔','未收伏笔','信息差'].map(s => <option key={s}>{s}</option>)}</select>
      <input placeholder="搜索名称、字段或原句" value={query} onChange={e => search(e.target.value)}/>
      {visible.length === 0 && <p>暂无匹配记忆</p>}
      {visible.map(rows => { const { entry } = rows.at(-1)!; return <details className="card" key={JSON.stringify([entry.kind,entry.name,entry.field])}>
        <summary>{entry.name} · {entry.field} · {entry.value}</summary>
        {rows.map(({entry: item, chapter}) => <div className="stack inset" key={chapter.id}>
          <button className="link small" onClick={() => select(chapter)}>第 {chapter.idx} 章 · {item.value}</button><blockquote>{item.quote}</blockquote>
        </div>)}
      </details> })}
    </div>
  </details>
}
function MemoryPane({ c, disabled, edit, start, open, data, select }: Props & { c: Chapter }) {
  const set = (changes: Change[]) => edit({ changes })
  function change(i: number, patch: Partial<Change>) {
    set(c.changes.map((item, j) => i === j ? { ...item, ...patch } : item))
  }
  return <><div className="stack">
    <Ledger data={data} select={select}/>
    <p>仅在定稿后生效。每条变更都需要一段能在正文中找到的原文。伏笔请沿用同一名称和“状态”字段，收尾时填“已回收”。</p>
    {data.book.expansion && <label>章节摘要<textarea rows={4} disabled={disabled} value={c.summary} onChange={e => edit({ summary: e.target.value })}/></label>}
    <div className="pair">{!data.book.expansion && <button disabled={disabled || !c.content} onClick={() => start('extract')}><Sparkles/>提取记忆</button>}
      <button disabled={disabled} onClick={() => set([{ kind: '人物', name: '', field: '', value: '', quote: '' }, ...c.changes])}><Plus/>添加变更</button></div>
    <button className="link small" onClick={() => open('context')}>查看前文已生效的事实</button>
  </div>
    {c.changes.map((m, i) => <fieldset key={i} className="stack card" disabled={disabled}>
      <div className="between"><strong>变更 {i + 1}</strong><button className="icon" aria-label="删除变更" onClick={() => { if (confirm('删除这条记忆变更？')) set(c.changes.filter((_, j) => j !== i)) }}><Trash2/></button></div>
      <div className="pair"><label>类别<select value={m.kind} onChange={e => change(i, { kind: e.target.value as Change['kind'], ...(e.target.value === '伏笔' ? { field: '状态' } : {}) })}><option>人物</option><option>伏笔</option><option>信息差</option></select></label>
        <label>名称<input value={m.name} onChange={e => change(i, { name: e.target.value })}/></label></div>
      <label>字段<input value={m.field} onChange={e => change(i, { field: e.target.value })}/></label>
      <label>变更值<input value={m.value} onChange={e => change(i, { value: e.target.value })}/></label>
      <label>原文引句<textarea rows={3} value={m.quote} onChange={e => change(i, { quote: e.target.value })}/></label>
      {(!m.quote.trim() || !c.content.includes(m.quote)) && <small className="amber">请粘贴正文中的原句</small>}
    </fieldset>)}
  </>
}
function Lookup({ panel, c, data, edit, flush, disabled }: Props & { c: Chapter }) {
  const [context, setContext] = useState<Context>()
  const [versions, setVersions] = useState<Chapter[]>()
  const task = useTask()
  const history = panel === 'history'
  const load = () => task.run(async () => {
    await flush()
    const prefix = '/chapters/' + c.id
    if (history) setVersions(await api<Chapter[]>(prefix + '/history'))
    else setContext(await api<Context>(prefix + '/context'))
  })
  return <>
    <div className="stack"><p>{history ? '预览保存过的版本。恢复后将作为当前稿件重新保存。' : '查看本次读取时将提供给模型的前文、设定与记忆。'}</p>
      <button onClick={load} disabled={task.working || disabled}>{task.working ? <Spinner/> : <RefreshCw/>}{history ? '读取历史版本' : '查看最新上下文'}</button>{task.status}</div>
    {context && <>
      <div className="success">约 {context.tokens.toLocaleString()} / {data.book.budget.toLocaleString()} tokens</div>
      {!!context.dropped.length && <div className="warning">预算裁剪 · {context.dropped.join('、')}</div>}
      <details open><summary>生效事实（{context.facts.length}）</summary>{context.facts.map((f, i) => <div className="card" key={i}><strong>{f.kind} · {f.name}</strong><p>{f.field} · {f.value}</p><blockquote>{f.quote}</blockquote></div>)}</details>
      <section className="stack"><div className="between"><h4>完整上下文</h4><CopyText text={context.text}/></div><pre>{context.text}</pre></section>
    </>}
    {versions?.length === 0 && <p>尚无历史版本。</p>}
    {versions?.map((v, i) => <details key={i} className="card"><summary>版本 {v.rev} · {statuses[v.status]} · {words(v.content)} 字</summary>
      <div className="stack inset"><h4>{v.title}</h4><p>章纲</p><pre>{v.plan || '无'}</pre><p>正文</p><pre>{v.content || '无'}</pre><p>{v.summary}</p>
        <div className="row"><CopyText text={v.content}/><button disabled={disabled || (c.locked && c.plan !== v.plan)} title={c.locked ? '不同章纲须先解锁' : undefined} onClick={() => {
          if (confirm(data.book.expansion ? '用此版本替换当前正文、摘要与记忆？' : '用此版本替换当前标题、章纲、正文、摘要与记忆？')) edit({ ...(!data.book.expansion && { title: v.title, plan: v.plan }), content: v.content, summary: v.summary, changes: v.changes })
        }}><RotateCcw/>恢复此版</button></div>
      </div>
    </details>)}
  </>
}
function Polish({ c, selection, preview, adopt, start, data, disabled }: Props & { c: Chapter }) {
  const [instruction, set] = useState('')
  const valid = selection?.chapter === c.id && selection.content === c.content && selection.text.trim()
  return <>
    <div className="stack"><h4>作品文风</h4><pre>{data.book.style || '可在作品设定中填写长期文风偏好。'}</pre>
      <h4>原文选区</h4>{valid ? <pre>{selection.text}</pre> : <p>请先在正文编辑区选中需要润色的段落。</p>}
      <label>本次要求<textarea rows={4} value={instruction} onChange={e => set(e.target.value)} placeholder="如 保持叙事视角，减少抽象形容词"/></label>
      <button className="primary" disabled={disabled || !valid} onClick={() => start('polish', undefined, instruction)}><WandSparkles/>润色选区</button>
    </div>
    {preview && <section className="stack"><div className="between"><h4>润色预览</h4><CopyText text={preview.output}/></div>
      <pre>{preview.output}</pre>{preview.error && <div className="danger">{preview.error}</div>}
      {preview.status === 'done' && <button className="primary" disabled={disabled || !valid || !preview.output} onClick={adopt}>采用并替换选区</button>}
    </section>}
  </>
}
function RunText({ run }: { run: Run }) {
  const [full, set] = useState<Run>()
  const task = useTask()
  function read() { void task.run(async () => set(await api<Run>('/runs/' + run.id))) }
  return <div className="stack">
    {run.status !== 'done' && !full && <pre>{run.output}</pre>}
    {!full || full.status === 'running' ? <button className="small" disabled={task.working} onClick={read}>{task.working && <Spinner/>}查看完整输出</button> : null}
    {task.status}{full && <><pre>{full.output}</pre><CopyText text={full.output}/></>}
  </div>
}
function Runs({ c, start, stop, data, disabled, select }: Props) {
  const ready = c && c.status !== 'final' && !c.content.trim() && c.id === data.chapters.at(-1)?.id
  const [count, set] = useState(2)
  return <>
    {c && <section className="stack"><h4>批量续写</h4><p>从全书末尾空白章开始，自动定稿并在同一故事弧下续建章节。共 1–100 章，包含本章。</p>
      <label>续写章数<input type="number" min="1" max="100" step="1" value={count || ''} onChange={e => set(Number(e.target.value))}/></label>
      <button className="primary" disabled={disabled || !ready || count < 1 || count > 100 || !Number.isInteger(count)} onClick={() => start('batch', count)}>确认批量续写</button>
      {!ready && <small>请新建或选择全书最后一章，正文须为空且尚未定稿。</small>}
    </section>}
    <section className="stack"><h4>任务记录</h4>{!data.runs.length && <p>还没有生成任务。</p>}
      {data.runs.map(r => {
        const chapter = data.chapters.find(ch => ch.id === r.chapter_id)
        return <div className="card stack" key={r.id}>
          <div className="between"><strong>{kinds[r.kind]}</strong><span className="tag">{states[r.status]}</span></div>
          {chapter && <button className="link small truncate" onClick={() => select(chapter)}>{chapterName(chapter)}</button>}
          {r.progress && <small>{r.progress}</small>}{r.error && <div className="danger">{r.error}</div>}
          {r.output && <RunText run={r}/>}
          {r.kind !== 'expansion' && <div className="row">
            {r.status === 'running' ? <button className="small" onClick={stop}><Square/>停止</button> : r.status !== 'done' && <button className="small" disabled={disabled || (r.kind === 'plan' && chapter?.locked)} onClick={() => start(r.kind, undefined, undefined, r)}><RotateCcw/>重试</button>}
          </div>}
        </div>
      })}
    </section>
  </>
}
export function Panels(props: Props) {
  const { panel, open, c, data, settings } = props
  const [title, Icon] = panels[panel]
  return <aside className="inspector"><header className="between"><h3><Icon/>{title}</h3><button className="icon" aria-label="关闭工具" onClick={() => open()}><X/></button></header>
    <div className="pane stack" key={panel + c?.id}>
      <div className="drawer-feedback">{props.feedback}</div>
      {panel === 'gallery' ? <Gallery {...props}/> : panel === 'runs' ? <Runs {...props}/> : panel === 'cost' ? <>
        <div className="usage"><p>本书累计费用</p><strong>{amount(data.usage.cost)}</strong></div>
        <div className="pair"><div className="card">输入 tokens<h3>{data.usage.input.toLocaleString()}</h3></div><div className="card">输出 tokens<h3>{data.usage.output.toLocaleString()}</h3></div></div>
        <button onClick={settings}>查看模型与计价</button>
        <section className="stack"><h4>任务明细</h4>{data.runs.map(r => <div key={r.id} className="between"><span>{kinds[r.kind]} · {states[r.status]}</span><strong>{amount(r.cost)}</strong></div>)}</section>
      </> : !c ? <p>{data.book.expansion ? '确认扩写规划后即可选择章节。' : '请先新建或选择章节。'}</p> : panel === 'review' ? <ReviewPane {...props} c={c}/> : panel === 'memory' ? <MemoryPane {...props} c={c}/> : panel === 'polish' ? <Polish {...props} c={c}/> : <Lookup {...props} c={c}/>}
    </div>
  </aside>
}
