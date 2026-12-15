import { useState, type FormEvent } from 'react'
import { ImagePlus, Upload } from 'lucide-react'
import { api, chapterName, type Asset } from './api'
import { Modal, Spinner, useTask } from './common'
import type { Props } from './Panels'

function Picture({ asset, caption, refresh, disabled }: { asset: Asset; caption?: string; refresh: () => Promise<void>; disabled: boolean }) {
  const task = useTask()
  const [full, zoom] = useState(false)
  const [paragraph, set] = useState(asset.paragraph || 1)
  function choose(selected: boolean) {
    void task.run(async () => {
      await api('/images/' + asset.id, 'PATCH', { selected, ...(asset.chapter_id && selected && { paragraph }) })
      await refresh()
    })
  }
  return <article className="card stack">
    <button className="thumb" title="查看大图" onClick={() => zoom(true)}><img src={asset.url} alt={asset.name} loading="lazy"/></button>
    <div className="between"><strong>{asset.name}</strong><small>{asset.kind === 'character' ? '角色' : '场景'}{asset.selected && ' · 已选定'}</small></div>
    {caption && <p>{caption}</p>}
    {asset.prompt && <details><summary>提示词</summary><pre>{asset.prompt}</pre></details>}
    {asset.chapter_id && <label>插入段落<input type="number" min="1" value={paragraph || ''} onChange={e => set(Number(e.target.value))}/></label>}
    <div className="row wrap-row">
      {asset.selected && <button disabled={task.working || disabled} onClick={() => choose(false)}>取消选定</button>}
      {(!asset.selected || (asset.chapter_id && paragraph !== asset.paragraph)) && <button disabled={disabled || task.working || paragraph < 1 || !Number.isInteger(paragraph)} onClick={() => choose(true)}>{asset.selected ? '更新段落' : asset.chapter_id ? '选定插入' : '选定'}</button>}
    </div>
    {task.status}
    {full && <Modal title={asset.name} close={() => zoom(false)} wide><img className="full" src={asset.url} alt={asset.name}/></Modal>}
  </article>
}
export function Gallery({ data, c, flush, disabled, refreshImages }: Props) {
  const [upload, mode] = useState(false)
  const [chapter, assign] = useState(c?.id || '')
  const [filter, set] = useState('all')
  const task = useTask()
  const prefix = '/books/' + data.book.id
  const list = data.assets.filter(a => filter === 'all' || (filter === 'here' ? a.chapter_id === c?.id : a.kind === filter))
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const form = e.currentTarget
    const values = new FormData(form)
    if (!String(values.get('name')).trim()) { task.setError('请填写图片名称'); return }
    void task.run(async () => {
      await flush()
      if (upload) await api(prefix + '/upload', 'POST', values)
      else await api(prefix + '/images', 'POST', {
        ...Object.fromEntries(values), ...(chapter && { paragraph: Number(values.get('paragraph')) }),
      })
      await refreshImages()
      form.reset()
      assign(c?.id || '')
      set('all')
    })
  }
  return <>
    <div className="segments"><button className={!upload ? 'active' : ''} onClick={() => mode(false)} disabled={task.working}><ImagePlus/>生成图片</button><button className={upload ? 'active' : ''} onClick={() => mode(true)} disabled={task.working}><Upload/>本地上传</button></div>
    <form className="stack" onSubmit={submit}>
      <div className="pair"><label>类型<select name="kind"><option value="character">角色</option><option value="scene">场景</option></select></label>
        <label>名称<input name="name" required/></label></div>
      <label>关联章节<select value={chapter} onChange={e => assign(e.target.value)} name="chapter_id"><option value="">全书素材</option>{data.chapters.map(v => <option key={v.id} value={v.id}>{chapterName(v)}</option>)}</select></label>
      {chapter && <small>非空行从 1 计数。选定后插入该段后，可在正文底部预览。超出范围的图片会放在章末。</small>}
      {chapter && <label>段落序号（从 1 开始）<input type="number" min="1" defaultValue="1" name="paragraph" required/></label>}
      {upload ? <label>图片文件<input name="file" type="file" accept="image/*" required/></label> : <label>参考图<select name="reference_id"><option value="">不使用</option>{data.assets.map(a => <option key={a.id} value={a.id}>{a.name}</option>)}</select></label>}
      <label>提示词<textarea name="prompt" rows={3} required={!upload} placeholder="角色特征、环境、构图与光影…"/></label>
      {task.status}<button className="primary" disabled={task.working || disabled}>{task.working && <Spinner/>}{upload ? '上传图片' : '开始生成'}</button>
    </form>
    <section className="stack"><div className="between"><h4>图库（{list.length}）</h4><select className="compact" aria-label="筛选图片" value={filter} onChange={e => set(e.target.value)}><option value="all">全部图片</option>{c && <option value="here">本章图片</option>}<option value="character">角色</option><option value="scene">场景</option></select></div>
      {!list.length && <p>这里还没有图片。</p>}
      {list.map(asset => {
        const ch = data.chapters.find(v => v.id === asset.chapter_id)
        return <Picture key={asset.id} asset={asset} caption={ch && chapterName(ch)} refresh={refreshImages} disabled={disabled}/>
      })}
    </section>
  </>
}
