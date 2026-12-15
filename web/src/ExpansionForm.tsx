import { useRef, useState, type FormEvent } from 'react'
import { Upload } from 'lucide-react'
import { api, words } from './api'
import { Modal, Submit, useTask } from './common'

function detectTitle(text: string) {
  const lines = text.split(/\r\n?|\n/, 12).map(line => line.trim()).filter(Boolean)
  for (const line of lines) {
    const title = line.match(/^(?:#{1,6}\s+|(?:【(?:书名|标题)】|\[(?:书名|标题)\]|<title>|(?:书名|标题)\s*[:：])\s*[:：]?\s*)(.+?)(?:<\/title>)?$/i)?.[1]
      || line.match(/^《([^》]+)》/)?.[1]
    if (title) return title.replace(/^《(.+)》$/, '$1').trim()
  }
  const first = lines.find(line => !/^(?:[【#<\[]|标签|作者)/.test(line))
  return first && first.length <= 50 && !/[。！？]$/.test(first) ? first : ''
}

export function ExpansionForm({ done, close }: { done: (id: string) => void; close: () => void }) {
  const task = useTask()
  const file = useRef<HTMLInputElement>(null)
  const [source, setSource] = useState('')
  const [filename, setFilename] = useState('')
  const [title, setTitle] = useState<string>()
  const [target, setTarget] = useState(1000000)
  const [average, setAverage] = useState(2500)
  const name = title ?? (detectTitle(source) || filename.replace(/\.txt$/i, ''))
  function read(txt: File) {
    void task.run(async () => {
      const bytes = await txt.arrayBuffer()
      try {
        setSource(new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(bytes))
        setFilename(txt.name)
      } catch { throw new Error('无法读取原文，请将文件另存为 UTF-8 编码的 TXT。') }
    })
  }
  function submit(e: FormEvent) {
    e.preventDefault()
    if (!name.trim() || !source.trim()) { task.setError('请填写书名和短篇原文。'); return }
    if (Math.ceil(target / average) > 1200) { task.setError('全书最多 1,200 章，请调高章均字数或减少目标字数。'); return }
    void task.run(async () => {
      const book = await api<{ id: string }>('/expansions', 'POST', { title: name.trim(), source, target, chapter_words: average })
      done(book.id)
    })
  }
  return <Modal title="从短篇扩写" close={() => !task.working && close()} wide>
    <form onSubmit={submit} className="stack">
      <div className="between wrap-row">
        <div><h3>短篇原文</h3><small>{filename && filename + ' · '}{words(source)} 字 · 保留标题、标签和空行</small></div>
        <input hidden type="file" ref={file} accept=".txt,text/plain" onChange={e => {
          const txt = e.target.files?.[0]
          if (txt) read(txt)
        }}/>
        <button type="button" disabled={task.working} onClick={() => { if (file.current) { file.current.value = ''; file.current.click() } }}><Upload/>导入 TXT（UTF-8）</button>
      </div>
      <textarea autoFocus required aria-label="短篇原文" rows={9} readOnly={task.working} value={source} placeholder="在此粘贴完整短篇，或导入本地文件…" onChange={e => { setSource(e.target.value); setFilename('') }}/>
      <label>书名<input required value={name} disabled={task.working} onChange={e => setTitle(e.target.value)} placeholder="根据原文自动识别，可修改"/></label>
      <div className="pair">
        <label>目标字数<input type="number" required min="300" max="3000000" value={target || ''} disabled={task.working} onChange={e => setTarget(Number(e.target.value))}/></label>
        <label>章均字数<input type="number" required min="300" max="6000" value={average || ''} disabled={task.working} onChange={e => setAverage(Number(e.target.value))}/></label>
      </div>
      <p>{target > 0 && average > 0 && <>预计约 {Math.ceil(target / average).toLocaleString()} 章。</>}创建时仅保存到本地，确认模型与费用后再开始规划。</p>
      <small>目标 300–3,000,000 字，章均 300–6,000 字，全书最多 1,200 章。小规模试写可用 1,200 字、章均 300 字。</small>
      {task.status}<div className="actions"><button type="button" disabled={task.working} onClick={close}>取消</button><Submit busy={task.working} label="创建并查看扩写"/></div>
    </form>
  </Modal>
}
