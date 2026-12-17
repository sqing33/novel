import { useEffect, useRef, useState } from 'react'
import { ArrowLeft, BookOpen, ChevronLeft, CircleCheck, CheckCheck, Download, FilePenLine, ListTree, LockKeyhole, LockKeyholeOpen, PanelRightOpen, Plus, RefreshCw, RotateCcw, Save, Settings2, SlidersHorizontal, Sparkles, Square, WandSparkles, X } from 'lucide-react'
import { api, kinds, states, statuses, words, type Chapter, type Detail, type Run } from './api'
import { BookForm, Brand, CopyText, Modal, Spinner, useTask } from './common'
import { ExpansionPanel } from './ExpansionPanel'
import { NodeForm, Outline } from './Outline'
import { panels, Panels, type Panel } from './Panels'
import { useStudio } from './useStudio'

type Desk = ReturnType<typeof useStudio>
type StudioProps = { id: string; back: () => void; settings: () => void }
export function Studio({ id, back, settings }: StudioProps) {
  const [data, set] = useState<Detail>()
  const task = useTask()
  const load = () => task.run(async () => set(await api<Detail>('/books/' + id)))
  useEffect(() => { void load() }, [])
  if (!data) return <main className="empty loading"><Brand/>{task.status || <Spinner/>}{!task.working && <button onClick={load}>重试</button>}<button onClick={back}><ArrowLeft/>返回书架</button></main>
  return <Workspace initial={data} back={back} settings={settings}/>
}
function Comparison({ c }: { c: Chapter }) {
  return <div className="card stack"><h4>{c.title} · 版本 {c.rev}</h4><p>章纲</p><pre>{c.plan || '空'}</pre><p>正文</p><pre>{c.content || '空'}</pre>
    <p>摘要与记忆</p><pre>{c.summary}{'\n'}{JSON.stringify(c.changes, null, 2)}</pre><CopyText text={JSON.stringify(c, null, 2)}/></div>
}
function Progress({ run, desk }: { run: Run; desk: Desk }) {
  const ref = useRef<HTMLPreElement>(null)
  const live = run.status === 'running'
  useEffect(() => {
    if (live && ref.current) ref.current.scrollTop = ref.current.scrollHeight
  }, [run.output, live])
  return <section className="progress stack">
    <div className="between"><strong className="row">{live ? <Spinner/> : run.status === 'done' ? <CircleCheck/> : null}{kinds[run.kind]} · {states[run.status]}</strong>
      <div className="row">{run.output && <CopyText text={run.output}/>}
        {live ? <button className="small" disabled={desk.task.working} onClick={desk.stop}><Square/>停止</button> : <>
          {run.status !== 'done' && run.kind !== 'diagnose' && run.kind !== 'repair' && <button className="small" disabled={desk.disabled} onClick={() => desk.start(run.kind, undefined, undefined, run)}><RotateCcw/>重试</button>}
          <button className="icon" aria-label="关闭任务提示" onClick={() => desk.track(undefined)}><X/></button></>}
      </div>
    </div>
    {run.progress && <small>{run.progress}</small>}
    {run.error && <div className="danger">{run.error}</div>}
    {desk.network && <div className="warning">{desk.network}</div>}
    {run.output && (live || run.status !== 'done') && <pre ref={ref}>{run.output}</pre>}
    {run.kind === 'polish' && run.status === 'done' && <button className="link small" onClick={() => desk.open(desk.result ? 'polish' : 'runs')}>{desk.result ? '预览润色并采用' : '查看任务输出'}</button>}
  </section>
}
function ReadChapter({ c, data, close }: { c: Chapter; data: Detail; close: () => void }) {
  const lines = c.content.split(/\r\n|[\n\r\u2028\u2029]/).filter(line => line.trim())
  const pictures = data.assets.filter(a => a.selected && a.chapter_id === c.id)
  const images = (n: number) => pictures.filter(a => Math.min(a.paragraph, lines.length) === n).map(a =>
    <figure key={a.id} style={{ margin: '1.5em 0', textAlign: 'center' }}>
      <img src={a.url} alt={a.name} style={{ maxWidth: '100%', maxHeight: '68vh', borderRadius: 6 }}/>
      <figcaption><small>{a.name}</small></figcaption>
    </figure>)
  return <Modal title={c.title} close={close} wide><article style={{ fontFamily: 'serif', fontSize: 19, lineHeight: 2, overflowWrap: 'anywhere' }}>
    {images(0)}{lines.map((line, i) => <div key={i}><div style={{ textIndent: '2em', whiteSpace: 'pre-wrap' }}>{line}</div>{images(i + 1)}</div>)}
    {!lines.length && !pictures.length && <p>本章暂无正文或插图。</p>}
  </article></Modal>
}
function Manuscript({ desk: d, c }: { desk: Desk; c: Chapter }) {
  const [reading, read] = useState(false)
  const plan = d.mode === 'plan'
  const expanding = d.data.book.expansion
  const [size, resize] = useState(18)
  return <>
    <div className="editor-nav between">
      <div className="segments"><button className={plan ? 'active' : ''} onClick={() => d.switchMode('plan')}>章纲</button><button className={!plan ? 'active' : ''} onClick={() => d.switchMode('content')}>正文</button></div>
      {expanding ? <button className="primary" disabled={d.task.working} onClick={d.openExpansion}>{d.active ? <Spinner/> : <Sparkles/>}扩写与审校</button> : <div className="row">
        {plan && <button className="ghost" disabled={d.disabled} onClick={d.toggleLock} title={c.locked ? '解锁章纲' : '锁定章纲'}>{c.locked ? <LockKeyhole/> : <LockKeyholeOpen/>}{c.locked ? '解锁' : '锁定'}</button>}
        {!plan && <button className="ghost polish" onClick={() => { d.capture(); d.open('polish') }} title="选中正文后润色"><WandSparkles/><span>局部润色</span></button>}
        <button className="primary" disabled={d.disabled || (plan && c.locked)} onClick={() => d.start(plan ? 'plan' : 'draft')}><Sparkles/>{plan ? '生成章纲' : '生成正文'}</button>
      </div>}
    </div>
    <div className="sheet">
      <div className="byline row"><span>第 {c.idx} 章</span><span className={'tag ' + c.status}>{statuses[c.status]}</span><small>版本 {c.rev}</small></div>
      <input className="chapter-title" aria-label="章节标题" placeholder="章节标题" readOnly={d.disabled || expanding} value={c.title} onChange={e => d.draft.edit({ title: e.target.value })}/>
      {c.status === 'stale' && <div className="warning">前文已修改，请核对本章记忆，审校后重新定稿。</div>}
      {plan && (expanding || c.locked) && <div className="success">{expanding ? '扩写规划已确认，章纲与标题已锁定。' : '章纲已锁定，解锁后可修改或重新生成。'}</div>}
      <textarea className="manuscript" aria-label={plan ? '章纲' : '正文'} style={{ fontSize: size }} key={d.mode + c.id} ref={d.ref}
        readOnly={d.disabled || (plan && (expanding || c.locked))} spellCheck={false} placeholder={plan ? '规划本章目标、人物出场、关键转折与章末悬念…' : expanding ? '在这里修订正文，保存后回到扩写面板继续审校…' : '在这里落笔，或根据章纲生成正文…'} value={c[d.mode]}
        onSelect={d.capture} onChange={e => d.draft.edit({ [d.mode]: e.target.value })}/>
    </div>
    {d.progress && <Progress run={d.progress} desk={d}/>}
    <footer className="editor-status between">
      <div className="row"><small>{words(c[d.mode])} 字</small><button className="icon" aria-label="缩小字号" disabled={size <= 14} onClick={() => resize(size - 2)}>A−</button><button className="icon" aria-label="放大字号" disabled={size >= 28} onClick={() => resize(size + 2)}>A+</button></div>
      <button className="link small" onClick={() => read(true)}><BookOpen/>图文预览</button>
      {reading && <ReadChapter c={c} data={d.data} close={() => read(false)}/>}
      {expanding ? <button className="link small" onClick={() => d.open('memory')}>章节记忆</button> : <button className="link small" onClick={() => d.open('review')}><CircleCheck/>审校定稿</button>}
    </footer>
  </>
}
function Workspace({ initial, back, settings }: Omit<StudioProps, 'id'> & { initial: Detail }) {
  const d = useStudio(initial, back)
  const { data, c, state, panel, open, task } = d
  const [exporting, show] = useState(false)
  const [menu, more] = useState(false)
  function tool(p?: Panel) {
    d.showTree(false)
    more(false)
    open(p)
  }
  useEffect(() => {
    function escape(e: KeyboardEvent) {
      if (e.key === 'Escape' && !document.querySelector('dialog[open]')) { d.showTree(false); more(false); open(undefined) }
    }
    window.addEventListener('keydown', escape)
    return () => window.removeEventListener('keydown', escape)
  }, [])
  const actions = <>
    {!data.book.expansion && <button className="ghost" title="作品设定" disabled={d.disabled} onClick={() => { more(false); d.editBook(true) }}><SlidersHorizontal/>作品设定</button>}
    <button className="ghost" disabled={task.working || !!d.active} title="刷新作品" onClick={() => { more(false); void d.refresh() }}><RefreshCw/>刷新</button>
    <button className="ghost" title="导出作品" disabled={d.disabled} onClick={() => { more(false); show(true) }}><Download/>导出</button>
    <button className="ghost" title="模型设置" onClick={() => { more(false); settings() }}><Settings2/>模型设置</button>
  </>
  const tools = (Object.keys(panels) as Panel[]).map(p => {
    if (data.book.expansion && (p === 'runs' || p === 'polish' || p === 'review')) return null
    const [label, Icon] = panels[p]
    return <button key={p} className={panel === p ? 'active' : ''} title={label} onClick={() => tool(panel === p && !menu ? undefined : p)}><Icon/>{label}</button>
  })
  return <div className="studio">
    <header className="studio-header between">
      <div className="row identity"><button className="ghost" onClick={d.leave} title="返回书架"><ChevronLeft/><span>书架</span></button>
        <button className="icon mobile-tree" aria-label="打开目录" onClick={() => { tool(); d.showTree(true) }}><ListTree/></button>
        <strong className="truncate" title={data.book.title}>{data.book.title}</strong>
      </div>
      <div className="row global">
        {c && <button className={'save ghost ' + (state.error || state.conflict ? 'amber' : '')} onClick={state.conflict ? d.inspect : d.save} disabled={task.working || !!d.active} title="保存（Ctrl / ⌘ + S）">
          {state.saving ? <Spinner/> : state.dirty ? <Save/> : <CheckCheck/>}{state.conflict ? '版本冲突' : state.error ? '重试保存' : state.saving ? '保存中' : state.dirty ? '保存' : '已保存'}</button>}
        <nav className="desktop-actions">{actions}</nav><button className="mobile-tools ghost" onClick={() => more(true)}><PanelRightOpen/>工具</button>
      </div>
    </header>
    <main className={'desk' + (d.tree ? ' tree-on' : '') + (panel ? ' pane-on' : '')}>
      {(d.tree || panel) && <button className="shade" aria-label="收起侧栏" onClick={() => tool()}/>}
      <Outline data={data} current={c} create={d.create} select={d.select} disabled={d.disabled} close={() => d.showTree(false)}/>
      <article className="editor">
        {task.status && <div className="alert between">{task.status}<button className="icon" aria-label="关闭错误" onClick={() => task.setError('')}><X/></button></div>}
        {state.conflict ? <div className="warning between">检测到版本冲突，已暂停保存。<button className="small" onClick={d.inspect}>对比解决</button></div>
          : state.error ? <div className="danger between">{state.error}<button className="small" onClick={d.save}>重试保存</button></div>
          : state.recovered && <div className="success">已恢复本标签页未保存的草稿。</div>}
        {state.backupError && <div className="warning">浏览器无法缓存草稿，请确认保存后再关闭。</div>}
        {c ? <Manuscript desk={d} c={c}/> : data.book.expansion ? <div className="empty begin">
          <i><BookOpen size={34}/></i><h2>从短篇到长篇</h2><p>{d.active?.progress || '核对原作事实与全书规划，确认后生成目录。'}</p>
          <button className="primary" disabled={task.working} onClick={d.openExpansion}>{d.active ? <Spinner/> : <Sparkles/>}扩写与审校</button>
        </div> : <div className="empty begin">
          <i><BookOpen size={34}/></i><h2>开启你的故事</h2><p>先建卷，再为故事弧添加章节。</p>
          <button className="primary" disabled={d.disabled} onClick={() => d.create(d.next)}><Plus/>{d.next.kind === 'volumes' ? '新建第一卷' : d.next.kind === 'arcs' ? '新建故事弧' : '新建第一章'}</button>
          <button className="link" disabled={d.disabled} onClick={() => d.editBook(true)}><FilePenLine/>完善作品设定</button>
        </div>}
      </article>
      {panel && <Panels feedback={<>{task.status}{state.error && <div className="danger">{state.error}</div>}{d.progress && <Progress run={d.progress} desk={d}/>}</>} data={data} c={c} panel={panel} open={tool} settings={settings} disabled={d.disabled} select={d.select}
        edit={patch => d.draft.edit(patch)} start={d.start} stop={d.stop} flush={d.draft.flush} commit={d.commit} refreshImages={d.refreshImages}
        selection={d.selection} preview={d.result} adopt={d.adopt} startQuality={d.startQuality} refreshBook={() => { void d.refresh() }}/>}
      <nav className="rail" aria-label="写作工具">{tools}</nav>
    </main>
    {data.book.expansion && (d.expanding || d.active?.kind === 'expansion') && <ExpansionPanel desk={d}/>}
    {menu && <Modal title="写作工具" close={() => more(false)}><nav className="tool-grid">{tools}{actions}</nav></Modal>}
    {d.node && <NodeForm refresh={d.refresh} key={d.node.kind} data={data} node={d.node} close={() => d.setNode(undefined)} done={d.created}/>}
    {d.bookForm && <BookForm book={data.book} close={() => d.editBook(false)} done={book => { d.set(old => ({ ...old, book: { ...old.book, ...book } })); d.editBook(false) }}/>}
    {exporting && <Modal title="导出作品" close={() => show(false)}><div className="stack"><p>保存当前改动后下载作品文件。</p>
      {['txt', 'md', 'epub'].map(format => <button key={format} disabled={task.working} onClick={() => { show(false); void d.download(format) }}><Download/>{format.toUpperCase()}</button>)}</div></Modal>}
    {d.remote && c && <Modal title="对比冲突稿件" close={() => d.compare(undefined)} wide><div className="stack">
      <div className="pair compare"><div><h3>本地草稿</h3><Comparison c={c}/></div><div><h3>服务端最新稿</h3><Comparison c={d.remote}/></div></div>
      {d.active ? <div className="warning">请等待生成结束后重新对比。</div> : <div className="actions"><button onClick={() => d.resolve(false)}>使用服务端稿</button><button className="primary" disabled={d.remote.locked && d.remote.plan !== c.plan} onClick={() => d.resolve(true)}>{d.remote.locked && d.remote.plan !== c.plan ? '章纲已锁定，请先复制本地稿' : '保留本地稿'}</button></div>}
    </div></Modal>}
  </div>
}
