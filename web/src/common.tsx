import { useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { BookOpenText, Check, Copy, LoaderCircle, X } from 'lucide-react'
import { api, message, type Book, type Settings } from './api'

export function Brand() {
  return <span className="brand"><i><BookOpenText size={23}/></i>墨卷</span>
}
export function Spinner() { return <LoaderCircle className="spin" size={17}/> }
export function CopyText({ text }: { text: string }) {
  const [hint, setHint] = useState('')
  async function copy() {
    try { await navigator.clipboard.writeText(text); setHint('已复制') }
    catch { setHint('请手动选中复制') }
    window.setTimeout(() => setHint(''), 2000)
  }
  return <button className="small" type="button" onClick={copy} disabled={!text}><Copy/>{hint || '复制'}</button>
}
export function Modal({ title, close, children, wide }: { title: string; close: () => void; children: ReactNode; wide?: boolean }) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const el = ref.current!
    el.showModal()
    return () => el.close()
  }, [])
  return <dialog aria-label={title} ref={ref} className={wide ? 'wide' : ''} onCancel={e => { e.preventDefault(); close() }}>
    <header><h2>{title}</h2><button className="icon" aria-label="关闭" onClick={close}><X/></button></header>
    <div className="modal-body">{children}</div>
  </dialog>
}
export function useTask() {
  const [working, setWorking] = useState(false)
  const [error, setError] = useState('')
  const busy = useRef(false)
  async function run(fn: () => Promise<void>) {
    if (busy.current) return
    busy.current = true
    setWorking(true)
    setError('')
    try { await fn() } catch (e) { setError(message(e)) }
    finally { busy.current = false; setWorking(false) }
  }
  const status = error && <div className="danger" role="alert">{error}</div>
  return { working, status, run, setError }
}
export function Submit({ busy, label = '保存' }: { busy: boolean; label?: string }) {
  return <button className="primary" disabled={busy} type="submit">{busy ? <Spinner/> : <Check/>}{label}</button>
}
export function BookForm({ book, done, close }: { book?: Book; done: (b: Book) => void; close: () => void }) {
  const task = useTask()
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const form = new FormData(e.currentTarget)
    const values = Object.fromEntries(form)
    if (!values.budget) delete values.budget
    const title = String(values.title).trim()
    if (!title) { task.setError('请输入书名'); return }
    void task.run(async () => {
      const b = await api<Book>(book ? '/books/' + book.id : '/books', book ? 'PATCH' : 'POST', {
        ...values, title, ...(values.budget !== undefined && { budget: Number(values.budget) }),
      })
      done(b)
    })
  }
  return <Modal title={book ? '作品设定' : '新建作品'} close={() => !task.working && close()}>
    <form onSubmit={submit} className="stack">
      <label>书名<input autoFocus required name="title" placeholder="为故事取个名字" defaultValue={book?.title}/></label>
      <label>题材<input name="genre" placeholder="如 古代言情、科幻、悬疑" defaultValue={book?.genre}/></label>
      <label>故事梗概<textarea rows={4} name="premise" placeholder="谁，因为什么，踏上了怎样的旅途？" defaultValue={book?.premise}/></label>
      <details open={!!book}><summary>世界规则、文风与预算</summary>
        <div className="stack inset">
          <label>世界规则<textarea name="rules" rows={3} defaultValue={book?.rules}/></label>
          <label>文风要求<textarea name="style" rows={3} placeholder="叙事视角、节奏、语言偏好…" defaultValue={book?.style}/></label>
          <label>禁用词句（每行一条）<textarea name="banned" rows={3} defaultValue={book?.banned}/></label>
          <label>上下文预算（tokens）<input name="budget" type="number" min="256" max="1000000" placeholder="沿用系统默认值" defaultValue={book?.budget}/></label>
        </div>
      </details>
      {task.status}<div className="actions"><button type="button" disabled={task.working} onClick={close}>取消</button><Submit busy={task.working} label={book ? '保存设定' : '创建并开始写作'}/></div>
    </form>
  </Modal>
}
export function SettingsForm({ close }: { close: () => void }) {
  const task = useTask()
  const [settings, set] = useState<Settings>()
  const load = () => task.run(async () => set(await api<Settings>('/settings')))
  useEffect(() => { void load() }, [])
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const data = Object.fromEntries(new FormData(e.currentTarget))
    void task.run(async () => {
      if (!data.key) delete data.key
      if (!data.image_key) delete data.image_key
      if ((data.clear_key && data.key) || (data.clear_image_key && data.image_key)) throw new Error('清除密钥时请留空对应的密钥输入框。')
      await api('/settings', 'PUT', {
        ...data, clear_key: !!data.clear_key, clear_image_key: !!data.clear_image_key,
        input_price: Number(data.input_price), output_price: Number(data.output_price), image_price: Number(data.image_price),
        judge_input_price: Number(data.judge_input_price || 0), judge_output_price: Number(data.judge_output_price || 0),
        agent_max_turns: Number(data.agent_max_turns || 8), agent_max_cost: Number(data.agent_max_cost || 0),
        agent_auto_apply: data.agent_auto_apply ? 1 : 0,
      })
      close()
    })
  }
  return <Modal title="模型与计价设置" close={() => !task.working && close()}>
    {settings ? <form className="stack" autoComplete="off" onSubmit={submit}>
      {(['', 'image_'] as const).map(prefix => <section className="stack" key={prefix}>
        <h3>{prefix ? '图像模型' : '写作模型'}</h3>
        <label>接口地址<input name={prefix ? 'image_url' : 'base_url'} placeholder="http://… 或 https://…" defaultValue={prefix ? settings.image_url : settings.base_url}/></label>
        <div className="pair">
          <label>模型名称<input name={prefix + 'model'} defaultValue={prefix ? settings.image_model : settings.model}/></label>
          <label>API Key<input type="password" name={prefix + 'key'} autoComplete="new-password" placeholder={(prefix ? settings.has_image_key : settings.has_key) ? '已配置，留空不改' : '未配置'}/></label>
        </div>
        {!prefix && <label>思考强度（写作模型）<select name="reasoning_effort" defaultValue={settings.reasoning_effort}>
          <option value="">默认（不传）</option>
          <option value="none">关闭思考（none）</option>
          <option value="minimal">minimal</option>
          <option value="low">low</option>
          <option value="medium">medium</option>
          <option value="high">high</option>
        </select></label>}
        {(prefix ? settings.has_image_key : settings.has_key) && <label className="check"><input type="checkbox" name={'clear_' + prefix + 'key'}/>清除已存密钥</label>}
      </section>)}
      <p className="warning">更改接口地址会清空对应的旧密钥。如需继续使用，请填写新密钥。</p>
      <h3>计价标准</h3><div className="pair">
        <label>输入 / 百万 tokens<input name="input_price" type="number" min="0" step="any" required defaultValue={settings.input_price}/></label>
        <label>输出 / 百万 tokens<input name="output_price" type="number" min="0" step="any" required defaultValue={settings.output_price}/></label>
      </div>
      <label>每张图片<input name="image_price" type="number" min="0" step="any" required defaultValue={settings.image_price}/></label>
      <h3>裁决模型（可选）</h3>
      <p>规划去重与 Agent 取证使用的更强模型；留空则沿用写作模型。账本抽取与审校始终用写作模型。</p>
      <label>模型名称<input name="judge_model" placeholder="留空则沿用写作模型" defaultValue={settings.judge_model}/></label>
      <label>推理强度<select name="judge_reasoning_effort" defaultValue={settings.judge_reasoning_effort || 'low'}>
        <option value="">服务端默认</option><option value="minimal">minimal</option><option value="low">low</option><option value="medium">medium</option><option value="high">high</option>
      </select></label>
      <div className="pair">
        <label>输入 / 百万 tokens<input name="judge_input_price" type="number" min="0" step="any" defaultValue={settings.judge_input_price}/></label>
        <label>输出 / 百万 tokens<input name="judge_output_price" type="number" min="0" step="any" defaultValue={settings.judge_output_price}/></label>
      </div>
      <h3>Agent 取证</h3>
      <div className="pair">
        <label>单章最多轮数<input name="agent_max_turns" type="number" min="1" max="20" step="1" defaultValue={settings.agent_max_turns}/></label>
        <label>单章费用上限<input name="agent_max_cost" type="number" min="0" step="any" defaultValue={settings.agent_max_cost}/></label>
      </div>
      <label className="check"><input type="checkbox" name="agent_auto_apply" value="1" defaultChecked={!!settings.agent_auto_apply}/>自动应用通过逐字校验的最小改写</label>
      {task.status}<div className="actions"><Submit busy={task.working} label="保存设置"/></div>
    </form> : <>{task.status}{task.working ? <Spinner/> : <button onClick={load}>重新加载</button>}</>}
  </Modal>
}
