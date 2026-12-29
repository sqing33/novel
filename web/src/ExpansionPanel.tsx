import { useEffect, useState } from 'react'
import { ArrowRight, CheckCheck, Pause, RefreshCw, Save, Settings2 } from 'lucide-react'
import { amount, api, message, states, words, type Expansion, type ExpansionPlan, type Run } from './api'
import { Modal, SettingsForm, Spinner, useTask } from './common'
import { Facts, VolumePlan } from './ExpansionPlan'
import type { useStudio } from './useStudio'

const tabs = { home: '扩写进度', source: '短篇原作', facts: '原作事实', outline: '总纲与结局', volumes: '卷弧与章纲', issues: '审校证据' }
const actions = { plan: '提取事实并规划', write: '撰写并审校一批', finish: '一键写至结尾', audit: '全书复审与验收', repair: '自动修订', agent: 'Agent 取证复核' }
type Action = keyof typeof actions
type Tab = keyof typeof tabs
const fmt = (value: number) => value.toLocaleString('zh-CN')

function Overview({ info }: { info: Expansion }) {
  const { final, total, target, usage, limit, reserved } = info
  return <section className="exp-metrics">
    <div><small>正文字数 · 不含空白</small><strong>{fmt(info.words)} / {fmt(target)}</strong>
      <progress value={info.words} max={target} aria-label="正文字数进度"/></div>
    <div><small>已定稿 / 总章数</small><strong>{fmt(final)} / {fmt(total)}</strong>
      <progress value={final} max={total || 1} aria-label="定稿进度"/></div>
    <div><small>累计费用{info.estimated && '（含估算）'} / 上限</small><strong>{amount(usage.cost)} / {limit ? amount(limit) : '未设'}</strong>
      <small>待核账预留 {amount(reserved)}</small></div>
  </section>
}

type ReviewRecord = { idx: number; rev: number; stage: string; issues: Expansion['issues'] }

function PastIssues({ path }: { path: string }) {
  const task = useTask()
  const [records, setRecords] = useState<ReviewRecord[]>()
  const load = () => task.run(async () => {
    const rows = await api<ReviewRecord[]>(path + '/evidence')
    setRecords(rows.filter(row => row.issues.length).reverse())
  })
  return <section className="stack">
    <button className="small" disabled={task.working} onClick={load}>查看历次未通过记录</button>
    {task.status}
    {records && <small>历史记录共 {records.length} 次，修订后的当前状态以扩写进度为准。</small>}
    {records?.map((row, i) => <details key={i} className="card">
      <summary>第 {row.idx} 章 · 版本 {row.rev} · {row.stage === 'audit' ? '完结复审' : row.stage === 'review' ? '逐章审校' : '全书检查'}</summary>
      {row.issues.map((issue, j) => <div className="stack" key={j}>
        <strong>第 {issue.chapter} 章 · {issue.kind}</strong><p>{issue.message}</p>
        {issue.quote && <blockquote>{issue.quote}</blockquote>}
        {issue.evidence && <div><small>{issue.other ? '对照第 ' + issue.other + ' 章' : '原作引句'}</small><blockquote>{issue.evidence}</blockquote></div>}
      </div>)}
    </details>)}
  </section>
}

function Issues({ info, jump, source }: { info: Expansion; jump?: (idx: number) => void; source: () => void }) {
  function link(idx: number) {
    return idx ? <button className="link small" disabled={!jump} onClick={() => jump?.(idx)}>第 {idx} 章<ArrowRight/></button>
      : <button className="link small" onClick={source}>原作 / 全书</button>
  }
  return <section className="stack">
    <h3>审校证据 · {info.issues.length} 项</h3>
    {info.issues.length ? <p>点击章号修订正文，保存后回到扩写进度，选择「撰写并审校一批」。已有正文会优先复审，保留你的修改。</p>
      : <p>{info.complete ? '全书验收通过。' : '当前暂无待处理问题。全书验收通过后才会标记完结。'}</p>}
    {info.issues.map((issue, i) => <article key={i} className="stack card">
      <div className="between wrap-row"><strong className="amber">{issue.kind}</strong>{link(issue.chapter)}</div>
      <div>{issue.message}</div>
      {issue.quote && <div><small>问题引句</small><blockquote>{issue.quote}</blockquote></div>}
      {(issue.other > 0 || issue.evidence) && <div><div className="between"><small>对照证据</small>{link(issue.other)}</div>
        {issue.evidence && <blockquote>{issue.evidence}</blockquote>}</div>}
    </article>)}
  </section>
}

export function ExpansionPanel({ desk }: { desk: ReturnType<typeof useStudio> }) {
  const path = '/books/' + desk.data.book.id + '/expansion'
  const task = useTask()
  const [info, setInfo] = useState<Expansion>()
  const [draft, edit] = useState<ExpansionPlan>()
  const [tab, view] = useState<Tab>('home')
  const [settings, configure] = useState(false)
  const [count, batch] = useState(10)
  const [budget, price] = useState<number>()
  const [network, warn] = useState('')
  const [version, reload] = useState(0)
  const [pending, wait] = useState(true)
  const [pausing, pause] = useState(false)
  function refresh() {
    wait(true)
    reload(n => n + 1)
  }
  // Stay mounted when the dialog closes during a run. Sync the full book only at the end.
  useEffect(() => {
    let closed = false
    let timer: number
    let observed = desk.active?.id
    async function poll() {
      try {
        const current = await api<Expansion>(path)
        if (closed) return
        const run = current.run
        if (run?.status === 'running') {
          if (observed !== run.id) desk.register(run)
          observed = run.id
        } else if (observed || version > 0 || (current.confirmed && !desk.data.chapters.length)) {
          await desk.syncExpansion()
          if (closed) return
        }
        if (!version && run?.count && (run.action === 'write' || run.action === 'finish')) batch(run.count)
        setInfo(current)
        warn('')
        wait(false)
        if (run?.status !== 'running') { pause(false); return }
      } catch (e) {
        if (closed) return
        warn(message(e) + ' 正在自动重连…')
      }
      timer = window.setTimeout(poll, 1500)
    }
    void poll()
    return () => { closed = true; window.clearTimeout(timer) }
  }, [version])
  useEffect(() => {
    if (!draft) return
    const guard = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = true }
    window.addEventListener('beforeunload', guard)
    return () => window.removeEventListener('beforeunload', guard)
  }, [!!draft])

  if (!desk.expanding) return null
  function close() {
    if (!task.working && (!draft || confirm('规划有未保存的修改，确认舍弃并关闭？'))) desk.expand(false)
  }
  if (!info) return <Modal title="扩写与审校" close={close}><div className="row"><Spinner/>{network || '正在读取扩写详情…'}</div></Modal>
  const { model, base_url, input_price, output_price, judge_model, judge_input_price, judge_output_price, usage, revision, run, confirmed, complete, final, total, reserved } = info
  const previous = run?.action
  const live = run?.status === 'running'
  const retry = run && !live && run.status !== 'done'
  const plan = draft || info.plan
  const limit = budget ?? info.limit
  const busy = task.working || pending
  const locked = confirmed || busy || live
  const validPrice = !!model.trim() && !!base_url.trim() && input_price > 0 && output_price > 0
    && (!judge_model.trim() || (judge_input_price > 0 && judge_output_price > 0))
  const validLimit = Number.isFinite(limit) && limit > usage.cost + info.reserved
  const validCount = Number.isInteger(count) && count >= 1 && count <= 100
  const jump = confirmed && !busy && !live ? (idx: number) => void task.run(() => desk.syncExpansion(idx)) : undefined
  const change = (patch: Partial<ExpansionPlan>) => { if (plan && !locked) edit({ ...plan, ...patch }) }
  function save(confirmPlan: boolean) {
    if (confirmPlan && !confirm('保存并确认整份规划？确认后将创建目录，锁定原作事实、总纲、结局、卷弧与章纲。正文和记忆仍可修订。')) return
    void task.run(async () => {
      const saved = await api<Expansion>(path, 'PUT', { revision, plan, confirm: confirmPlan })
      setInfo(saved)
      edit(undefined)
      if (saved.confirmed) { view('home'); await desk.syncExpansion() }
    })
  }
  function start(action: Action) {
    const batching = action === 'finish' || action === 'write'
    const label = action === 'plan' && plan ? '重新提取并替换现有规划' : actions[action]
    const scope = action === 'finish' ? '每批 ' + count + ' 章，批间自动继续，写至结尾后自动复审。'
      : action === 'write' ? '本次最多 ' + count + ' 章，已有正文先复审。' : ''
    const judge = judge_model.trim()
      ? ['裁决模型 ' + judge_model + '（规划去重与 Agent 取证）',
        '裁决模型每百万 tokens 输入 ' + judge_input_price + '，输出 ' + judge_output_price + '。'].join('\n')
      : '裁决模型未配置，规划去重与 Agent 取证沿用写作模型。'
    if (!confirm([label + '？' + scope,
      '将按任务需要向当前写作模型发送原作、规划、章节正文与记忆等内容。',
      '模型 ' + model, '外发地址 ' + base_url,
      '每百万 tokens 输入 ' + input_price + '，输出 ' + output_price + '。',
      judge,
      '本书已用 ' + amount(usage.cost) + '，待核账预留 ' + amount(reserved) + '，累计金额上限 ' + limit + '。',
      '同意外发并承担模型调用费用？'].join('\n'))) return
    void task.run(async () => {
      const started = await api<Run>(path + '/run', 'POST', {
        revision, action, count: batching ? count : 10, limit, consent: true, model, base_url, input_price, output_price,
        judge_model, judge_input_price, judge_output_price,
      })
      pause(false)
      setInfo(old => old && { ...old, run: started, limit })
      desk.register(started)
      refresh()
    })
  }
  function stop() {
    if (live) void task.run(async () => {
      await api('/runs/' + run.id + '/stop', 'POST')
      pause(true)
    })
  }
  function launch(action: Action) {
    const batching = action === 'write' || action === 'finish'
    const label = action === 'plan' && plan && !retry ? '重新提取并规划' : actions[action]
    const primary = action === 'plan' ? !plan : action === 'write' ? final < total : action === 'audit' && final === total
    return <button className={primary ? 'primary' : ''} onClick={() => start(action)} disabled={busy || !!draft || !validPrice || !validLimit || (batching && !validCount)}>
      {retry && (previous === action || !confirmed) && '继续 / 重试 · '}{label}
    </button>
  }
  const home = <div className="stack">
    <Overview info={info}/>
    <div className="between wrap-row">
      <small>章均 {fmt(info.chapter_words)} 字 · 完结需 {fmt(info.target)}–{fmt(Math.floor(info.target * 1.05))} 字</small>
      <small>全书复审进度 {fmt(info.audit_cursor)} / {fmt(info.total)} 章</small>
    </div>
    {run && <section className="stack exp-run" aria-live="polite">
      <div className="between wrap-row"><strong className="row">{live && <Spinner/>}{previous ? actions[previous] : '最近任务'} · {states[run.status]}</strong>
        {live && <button className="small" disabled={task.working || pausing} onClick={stop}><Pause/>{pausing ? '正在暂停…' : '暂停任务'}</button>}</div>
      {run.progress && <div>{run.progress}</div>}
      {run.error && <div className="danger">{run.error}</div>}
      {retry && !complete && <p>选择上次的操作继续或重试。请先核对预算和审校问题。</p>}
    </section>}
    {info.issues.length > 0 && <div className="warning between wrap-row">有 {info.issues.length} 项问题待核对<button className="small" onClick={() => view('issues')}>查看审校证据<ArrowRight/></button></div>}
    {complete ? <div className="success row"><CheckCheck/>全书验收通过，已完结。可返回编辑器导出作品。</div>
      : !confirmed && plan ? <div className="success between wrap-row">请核对原作事实、总纲与结局、卷弧与章纲，再确认规划。<button className="small" onClick={() => view('facts')}>核对事实<ArrowRight/></button></div>
      : !confirmed ? <p>先提取原作事实并生成规划。核对并确认后，再按计划撰写正文。</p>
      : <p>单批从下一章未定稿处开始，已有正文先审校，不覆盖。选择「一键写至结尾」将跨批自动继续并在结尾复审，可随时暂停。</p>}
    <section className="card stack">
      <div className="between wrap-row"><h3>写作模型与计价</h3>
        <button className="link small" disabled={busy || live || !!draft} onClick={() => configure(true)}><Settings2/>模型设置</button></div>
      <div><strong>{model || '未设置模型'}</strong><p>外发地址 {base_url || '未设置'}</p></div>
      <div className="between wrap-row"><small>每百万 tokens · 输入 {input_price} / 输出 {output_price}</small>
        <small>本书用量 · 输入 {fmt(usage.input)} / 输出 {fmt(usage.output)} tokens</small></div>
      {judge_model.trim() && <div><strong>裁决模型 {judge_model}</strong><p>规划去重与 Agent 取证 · 每百万 tokens 输入 {judge_input_price} / 输出 {judge_output_price}</p></div>}
      {!validPrice && <div className="warning">请在模型设置中填写写作模型与接口地址，输入、输出单价都需大于 0。</div>}
      {!live && !complete && <>
        <div className="pair">
          <label>本书累计金额上限<input type="number" min="0" step="any" value={limit || ''} placeholder="按模型计价单位填写" disabled={busy} onChange={e => price(Number(e.target.value))}/></label>
          {confirmed && <label>每批章数（1–100）<input type="number" min="1" max="100" value={count || ''} disabled={busy} onChange={e => batch(Number(e.target.value))}/></label>}
        </div>
        {!validLimit && <small className="amber">上限需高于已用费用和待核账预留之和 {amount(usage.cost + info.reserved)}。</small>}
        {confirmed && !validCount && <small className="amber">请填写 1 到 100 之间的整数。</small>}
        <p>启动前将再次确认外发内容、地址与费用。上限按全书写作请求累计，配图另计。用量缺失时按估算值结算，实际账单以服务商为准。</p>
        <div className="row wrap-row">
          {!confirmed ? launch('plan') : <>
            {(final < total || (retry && previous === 'write')) && launch('write')}
            {(final < total || (retry && (!previous || previous === 'finish'))) && launch('finish')}
            {final === total && launch('audit')}
            {info.issues.length > 0 && launch('agent')}
          </>}
        </div>
      </>}
    </section>
  </div>
  return <Modal title="扩写与审校" close={close} wide>
    <div className="expansion stack">
      <div className="between"><h3 className="truncate" title={desk.data.book.title}>{desk.data.book.title}</h3>
        <div className="row"><span className="tag">{complete ? '已完结' : live ? '任务进行中' : confirmed ? '规划已锁定' : plan ? '规划待确认' : '待规划'}</span>
          <button className="icon" aria-label="刷新扩写详情" disabled={!!draft || busy || live} onClick={refresh}><RefreshCw/></button></div>
      </div>
      <nav className="segments" aria-label="扩写工具">
        {(Object.keys(tabs) as Tab[]).map(key => <button key={key} className={tab === key ? 'active' : ''} aria-pressed={tab === key}
          disabled={!plan && (key === 'facts' || key === 'outline' || key === 'volumes')} onClick={() => view(key)}>
          {tabs[key]}{key === 'issues' && info.issues.length > 0 ? ' · ' + info.issues.length : ''}
        </button>)}
      </nav>
      <div className="exp-page" key={tab}>
        {tab === 'home' ? home : tab === 'source' ? <section className="stack"><h3>短篇原作 <small>{words(info.source)} 字 · 只读</small></h3><pre>{info.source}</pre></section>
          : tab === 'issues' ? <><Issues info={info} jump={jump} source={() => view('source')}/><PastIssues key={revision} path={path}/></>
          : !plan ? <p>生成规划后可查看。</p>
          : tab === 'facts' ? <Facts source={info.source} facts={plan.facts} locked={locked} update={facts => change({ facts })}/>
          : tab === 'outline' ? <div className="stack">
            <label>全书总纲<textarea rows={9} readOnly={locked} value={plan.synopsis} onChange={e => change({ synopsis: e.target.value })}/></label>
            <label>结局<textarea rows={6} readOnly={locked} value={plan.ending} onChange={e => change({ ending: e.target.value })}/></label>
          </div> : <VolumePlan key={revision} volumes={plan.volumes} target={info.target} locked={locked} update={volumes => change({ volumes })} jump={jump}/>}
      </div>
      {network && <div className="warning">{network}</div>}{task.status}
      {plan && !confirmed && !live && <footer className="between wrap-row">
        <small>{draft ? '有未保存的修改' : '已保存 · 版本 ' + revision} · 确认后锁定规划</small>
        <div className="row wrap-row"><button disabled={busy || !draft} onClick={() => save(false)}><Save/>保存规划</button>
          <button className="primary" disabled={busy} onClick={() => save(true)}><CheckCheck/>确认规划</button></div>
      </footer>}
    </div>
    {settings && <SettingsForm close={() => { configure(false); refresh() }}/>}
  </Modal>
}
