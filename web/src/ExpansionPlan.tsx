import { useState } from 'react'
import { Plus, Trash2 } from 'lucide-react'
import { type ExpansionPlan } from './api'

const categories = ['人物关系', '关键事件', '时间线', '不可违背']
type Fact = ExpansionPlan['facts'][number]
type Volume = ExpansionPlan['volumes'][number]
type Arc = Volume['arcs'][number]

function replace<T>(list: T[], i: number, item: T) {
  return list.map((old, j) => i === j ? item : old)
}

export function Facts({ facts, source, update, locked }: {
  facts: Fact[]; source: string; update: (list: Fact[]) => void; locked: boolean
}) {
  return <div className="stack">
    <div className="between wrap-row"><h3>原作事实 · {facts.length} 条</h3>
      {!locked && <button onClick={() => update([{ kind: categories[0], text: '', quote: '' }, ...facts])}><Plus/>补充事实</button>}
    </div>
    {facts.map((f, i) => {
      const change = (patch: Partial<Fact>) => update(replace(facts, i, { ...f, ...patch }))
      return <section className="card stack" key={i}>
        <div className="between">
          <select aria-label={'第' + (i + 1) + ' 条事实类别'} className="compact" disabled={locked} value={f.kind} onChange={e => change({ kind: e.target.value })}>
            {categories.map(name => <option key={name}>{name}</option>)}
          </select>
          {!locked && <button className="icon" aria-label="删除事实" onClick={() => { if (confirm('删除这条原作事实？')) update(facts.filter((_, j) => j !== i)) }}><Trash2/></button>}
        </div>
        <div className="pair">
          <label>事实描述<textarea rows={3} readOnly={locked} value={f.text} onChange={e => change({ text: e.target.value })}/></label>
          <label>原作引句<textarea rows={3} readOnly={locked} value={f.quote} onChange={e => change({ quote: e.target.value })}/></label>
        </div>
        {(!f.quote.trim() || !source.includes(f.quote)) && <small className="amber">请核对引句，需与原作中的文字一致。</small>}
      </section>
    })}
  </div>
}

export function VolumePlan({ volumes, target, update, locked, jump }: {
  volumes: Volume[]; target: number; update: (list: Volume[]) => void; locked: boolean; jump?: (idx: number) => void
}) {
  const [vi, selectVolume] = useState(0)
  const [ai, selectArc] = useState(0)
  const volume = volumes[vi]
  const arc = volume?.arcs[ai]
  const arcs = volumes.flatMap(v => v.arcs)
  const chapters = arcs.flatMap(a => a.chapters)
  const offset = arcs.slice(0, arcs.indexOf(arc)).reduce((n, a) => n + a.chapters.length, 0)
  const sum = chapters.reduce((n, c) => n + c.words, 0)
  function editVolume(patch: Partial<Volume>) { update(replace(volumes, vi, { ...volume, ...patch })) }
  function editArc(patch: Partial<Arc>) { editVolume({ arcs: replace(volume.arcs, ai, { ...arc, ...patch }) }) }
  return <div className="stack">
    <div className="between wrap-row"><h3>{volumes.length} 卷 · {arcs.length} 弧 · {chapters.length} 章</h3>
      <strong className={sum === target ? 'green' : 'amber'}>已分配 {sum.toLocaleString()} / {target.toLocaleString()} 字</strong>
    </div>
    <div className="pair">
      <label>选择卷<select value={vi} onChange={e => { selectVolume(Number(e.target.value)); selectArc(0) }}>
        {volumes.map((v, i) => <option key={i} value={i}>卷 {i + 1} · {v.title}</option>)}
      </select></label>
      <label>选择故事弧<select value={ai} onChange={e => selectArc(Number(e.target.value))}>
        {volume?.arcs.map((a, i) => <option key={i} value={i}>弧 {i + 1} · {a.title}</option>)}
      </select></label>
    </div>
    {!locked && sum !== target && <small className="amber">保存时将按各章占比重新分配至目标字数，请核对后再确认。</small>}
    {volume && <div className="pair">
      <section className="stack card">
        <label>卷名<input readOnly={locked} value={volume.title} onChange={e => editVolume({ title: e.target.value })}/></label>
        <label>卷纲<textarea rows={4} readOnly={locked} value={volume.outline} onChange={e => editVolume({ outline: e.target.value })}/></label>
      </section>
      {arc && <section className="stack card">
        <label>故事弧标题<input readOnly={locked} value={arc.title} onChange={e => editArc({ title: e.target.value })}/></label>
        <label>弧纲<textarea rows={4} readOnly={locked} value={arc.outline} onChange={e => editArc({ outline: e.target.value })}/></label>
      </section>}
    </div>}
    {arc?.chapters.map((c, i) => {
      const idx = offset + i + 1
      const edit = (patch: Partial<typeof c>) => editArc({ chapters: replace(arc.chapters, i, { ...c, ...patch }) })
      return <section key={idx} className="stack card">
        <div className="between"><h4>第 {idx} 章</h4>{jump && <button className="link small" onClick={() => jump(idx)}>查看正文</button>}</div>
        <div className="pair">
          <label>章名<input readOnly={locked} value={c.title} onChange={e => edit({ title: e.target.value })}/></label>
          <label>分配字数<input type="number" min="1" readOnly={locked} value={c.words || ''} onChange={e => edit({ words: Number(e.target.value) })}/></label>
        </div>
        <label>章节计划<textarea rows={3} readOnly={locked} value={c.plan} onChange={e => edit({ plan: e.target.value })}/></label>
      </section>
    })}
  </div>
}
