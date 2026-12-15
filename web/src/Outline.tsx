import { useRef, useState, type FormEvent } from 'react'
import { CheckCircle2, ChevronDown, Circle, CircleAlert, FolderOpen, PencilLine, Plus, Waypoints, X } from 'lucide-react'
import { api, chapterName, statuses, type Arc, type Chapter, type Detail, type Run, type Volume } from './api'
import { Modal, Submit, useTask } from './common'

const names = { volumes: '卷', arcs: '故事弧', chapters: '章节' }
export type Creation = { kind: keyof typeof names; parent?: string; existing?: Volume | Arc }
export function nextNode(data: Detail, c?: Chapter): Creation {
  const arc = c?.arc_id || data.arcs.at(-1)?.id
  if (arc) return { kind: 'chapters', parent: arc }
  if (data.volumes.length) return { kind: 'arcs', parent: data.volumes.at(-1)?.id }
  return { kind: 'volumes' }
}
export function Outline({ data, current, create, select, close, disabled }: {
  data: Detail; current?: Chapter; create: (a: Creation) => void; select: (c: Chapter) => void; close: () => void; disabled: boolean
}) {
  const [folded, fold] = useState<string[]>([])
  const [query, search] = useState('')
  function toggle(id: string) { fold(old => old.includes(id) ? old.filter(k => k !== id) : [...old, id]) }
  function branch(v: Volume, arc: boolean) {
    return <div className={'node ' + (arc ? 'arc' : 'volume')}>
      <button className="tree-title" aria-expanded={!folded.includes(v.id)} title={v.title} onClick={() => toggle(v.id)}>
        <ChevronDown className={folded.includes(v.id) ? 'folded' : ''}/>{arc ? <Waypoints/> : <FolderOpen/>}<span className="truncate">{v.title}</span>
      </button>
      {!data.book.expansion && <>
        <button className="icon" disabled={disabled} title={arc ? '编辑故事弧' : '编辑卷'} onClick={() => create({ kind: arc ? 'arcs' : 'volumes', existing: v })}><PencilLine/></button>
        <button className="icon" disabled={disabled} title={arc ? '新建章节' : '新建故事弧'} onClick={() => create({ kind: arc ? 'chapters' : 'arcs', parent: v.id })}><Plus/></button>
      </>}
    </div>
  }
  function entry(c: Chapter) {
    return <button key={c.id} className={'entry ' + (current?.id === c.id ? 'active' : '')} title={chapterName(c) + ' · ' + statuses[c.status]} onClick={() => select(c)}>
      {c.status === 'final' ? <CheckCircle2 className="green"/> : c.status === 'stale' ? <CircleAlert className="amber"/> : <Circle/>}
      <span className="truncate">{chapterName(c)}</span>
    </button>
  }
  const next = nextNode(data, current)
  const filtered = data.chapters.filter(c => chapterName(c).includes(query.trim()))
  return <aside className="outline">
    <header className="between"><h3>作品目录 <small>{data.chapters.length} 章</small></h3>
      <div className="row">{!data.book.expansion && <button className="link small" disabled={disabled} onClick={() => create({ kind: 'volumes' })}><Plus/>新建卷</button>}<button className="icon mobile-tree" aria-label="关闭目录" onClick={close}><X/></button></div>
    </header>
    <input className="tree-search" type="search" placeholder="查找章节" aria-label="查找章节" value={query} onChange={e => search(e.target.value)}/>
    <div className="branches">{query ? (filtered.length ? filtered.map(entry) : <p>没有匹配章节</p>) : data.volumes.map(v => <div key={v.id}>
      {branch(v, false)}
      {!folded.includes(v.id) && data.arcs.filter(a => a.volume_id === v.id).map(a => <div key={a.id}>
        {branch(a, true)}
        {!folded.includes(a.id) && <div className="leaves">{data.chapters.filter(c => c.arc_id === a.id).map(entry)}</div>}
      </div>)}
    </div>)}{!data.volumes.length && <p className="hint">{data.book.expansion ? '确认扩写规划后，目录会显示在这里。' : '按卷、故事弧和章节组织情节。先新建一卷。'}</p>}</div>
    {!data.book.expansion && <footer><button className="full" disabled={disabled} onClick={() => create(next)}><Plus/>新建{names[next.kind]}</button></footer>}
  </aside>
}
export function NodeForm({ node, data, done, close, refresh }: { refresh: () => Promise<void>; node: Creation; data: Detail; done: (result: Volume | Arc | Chapter) => void; close: () => void }) {
  const task = useTask()
  const { kind, existing, parent } = node
  const title = (existing ? '编辑' : '新建') + names[kind]
  const [outline, setOutline] = useState(existing?.outline || '')
  const [suggestion, setSuggestion] = useState<Run>()
  const form = useRef<HTMLFormElement>(null)
  function generate() {
    const values = new FormData(form.current!)
    const name = String(values.get('title')).trim()
    if (!name) { task.setError('请先填写标题'); return }
    void task.run(async () => {
      let run = await api<Run>('/books/' + data.book.id + '/outline', 'POST', {
        kind: kind === 'volumes' ? 'volume' : 'arc', title: name,
        volume_id: values.get('volume_id') || (existing && 'volume_id' in existing ? existing.volume_id : ''), instruction: outline,
      })
      setSuggestion(run)
      while (run.status === 'running') {
        await new Promise(resolve => window.setTimeout(resolve, 600))
        run = await api<Run>('/runs/' + run.id)
        setSuggestion(run)
      }
      await refresh()
    })
  }
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const values = Object.fromEntries(new FormData(event.currentTarget))
    const name = String(values.title).trim()
    if (!name) { task.setError('请输入标题'); return }
    const path = existing ? '/' + kind + '/' + existing.id : '/books/' + data.book.id + '/' + kind
    void task.run(async () => done(await api<Volume | Arc | Chapter>(path, existing ? 'PATCH' : 'POST', { ...values, title: name })))
  }
  return <Modal title={title} close={() => !task.working && close()}>
    <form className="stack" ref={form} onSubmit={submit}>
      {parent && (kind === 'arcs' ? <label>所属卷<select name="volume_id" defaultValue={parent}>{data.volumes.map(v => <option key={v.id} value={v.id}>{v.title}</option>)}</select></label>
        : <label>所属故事弧<select name="arc_id" defaultValue={parent}>{data.arcs.map(a => <option key={a.id} value={a.id}>{data.volumes.find(v => v.id === a.volume_id)?.title} / {a.title}</option>)}</select></label>)}
      <label>{names[kind]}标题<input name="title" autoFocus required defaultValue={existing?.title} placeholder={kind === 'chapters' ? '输入章名，序号自动生成' : '输入标题'}/></label>
      {kind !== 'chapters' && <label>{kind === 'arcs' ? '弧纲' : '卷纲'}<textarea rows={7} name="outline" value={outline} onChange={e => setOutline(e.target.value)} placeholder="目标、冲突、转折和结果…"/></label>}
      {kind !== 'chapters' && <>
        <button type="button" disabled={task.working} onClick={generate}>根据设定和当前大纲生成建议</button>
        {suggestion && <section className="stack card"><small>{suggestion.progress}</small>
          {suggestion.error && <div className="danger">{suggestion.error}</div>}
          {suggestion.output && <pre>{suggestion.output}</pre>}
          {suggestion.status === 'running' && <button type="button" onClick={() => void api('/runs/' + suggestion.id + '/stop','POST').catch(() => task.setError('停止失败，请查看任务记录'))}>停止生成</button>}
          {suggestion.status === 'done' && <button type="button" onClick={() => {
            setOutline(suggestion.output)
            setSuggestion(undefined)
            form.current?.querySelector('textarea')?.focus()
          }}>采用建议并继续编辑</button>}
        </section>}
      </>}
      {task.status}<div className="actions"><Submit busy={task.working} label={existing ? '保存' : title}/></div>
    </form>
  </Modal>
}
