import { useEffect, useRef, useState } from 'react'
import { api, kinds, message, request, type Arc, type Chapter, type Detail, type Run, type Volume } from './api'
import { useTask } from './common'
import { Draft, useDraft } from './draft'
import { nextNode, type Creation } from './Outline'
import type { Panel, Selection, Start } from './Panels'

const locationChapter = () => new URLSearchParams(location.search).get('chapter')
function remember(id?: string) {
  const url = new URL(location.href)
  if (id) url.searchParams.set('chapter', id)
  else url.searchParams.delete('chapter')
  history.replaceState(null, '', url)
}
function replaceRun(data: Detail, run: Run) {
  return { ...data, runs: [run, ...data.runs.filter(r => r.id !== run.id)] }
}
export function useStudio(initial: Detail, back: () => void) {
  const [data, set] = useState(initial)
  const path = '/books/' + data.book.id
  const load = () => api<Detail>(path)
  const chapters = useRef(initial.chapters)
  chapters.current = data.chapters
  const [draft] = useState(() => new Draft(saved => {
    // Re-read downstream revisions only. The editor may already contain new keystrokes.
    if (chapters.current.some(ch => ch.idx > saved.idx && ch.status === 'final')) {
      void load().then(fresh => {
        const byId = new Map(fresh.chapters.map(ch => [ch.id, ch]))
        set(old => ({ ...old, chapters: old.chapters.map(ch => {
          const latest = byId.get(ch.id)
          return latest && ch.idx > saved.idx && latest.rev >= ch.rev ? latest : ch
        }) }))
      }).catch(e => task.setError(message(e) + ' 后续章节状态可能未更新，请刷新。'))
    }
    set(old => ({ ...old, chapters: old.chapters.map(v => v.id === saved.id ? saved : v) }))
  }))
  const state = useDraft(draft)
  const c = state.current
  const [panel, open] = useState<Panel | undefined>(!initial.book.expansion && window.innerWidth >= 1160 ? 'review' : undefined)
  const [expanding, expand] = useState(false)
  const [tree, showTree] = useState(false)
  const [node, setNode] = useState<Creation>()
  const [bookForm, editBook] = useState(false)
  const [mode, switchMode] = useState<'plan' | 'content'>('content')
  const [selection, setSelection] = useState<Selection>()
  const [remote, compare] = useState<Chapter>()
  const [progress, track] = useState<Run>()
  const [network, warn] = useState('')
  const [polish, preview] = useState<{ id: string; source: Selection }>()
  const active = data.runs.find(r => r.status === 'running')
  const task = useTask()
  const disabled = !!(active || state.conflict || task.working)
  const ref = useRef<HTMLTextAreaElement>(null)

  function choose(chapter?: Chapter) {
    draft.open(chapter)
    remember(chapter?.id)
    setSelection(undefined)
    switchMode('content')
    showTree(false)
    if (window.innerWidth < 1160) open(undefined)
  }
  useEffect(() => {
    const first = initial.chapters.find(ch => ch.id === locationChapter()) || (initial.book.expansion ? initial.chapters.find(ch => ch.status !== 'final') : undefined) || initial.chapters.at(-1)
    draft.open(first)
    remember(first?.id)
    if (active && active.kind !== 'expansion') track({ ...active, output: '' })
    if (initial.book.expansion && !first) void openExpansion()
    const shortcut = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
        e.preventDefault()
        void draft.flush().catch(() => {})
      }
    }
    window.addEventListener('keydown', shortcut)
    return () => window.removeEventListener('keydown', shortcut)
  }, [])

  // Refresh authoritative status flags without replacing a dirty editor.
  function sync(fresh: Detail) {
    set(fresh)
    const { current, dirty, saving } = draft.snapshot()
    if (!current && fresh.book.expansion && fresh.chapters.length) choose(fresh.chapters[0])
    if (current && !dirty && !saving) {
      const found = fresh.chapters.find(ch => ch.id === current.id)
      if (found && found.rev >= current.rev) draft.open(found)
    }
  }
  const openExpansion = () => task.run(async () => {
    await draft.flush()
    open(undefined)
    showTree(false)
    expand(true)
  })
  async function syncExpansion(idx?: number) {
    if (idx) await draft.flush()
    const fresh = await load()
    if (!idx) { sync(fresh); return }
    const target = fresh.chapters.find(ch => ch.idx === idx)
    if (!target) throw new Error('找不到对应章节，请刷新作品。')
    set(fresh)
    choose(target)
    expand(false)
  }
  const refresh = () => task.run(async () => { await draft.flush(); sync(await load()) })
  const refreshImages = async () => {
    const { assets, usage } = await load()
    set(old => ({ ...old, assets, usage }))
  }
  const save = () => task.run(draft.flush)
  const leave = () => task.run(async () => { await draft.flush(); back() })
  const select = (chapter: Chapter) => task.run(async () => {
    await draft.flush()
    const fresh = await load()
    set(fresh)
    choose(fresh.chapters.find(v => v.id === chapter.id))
  })
  const create = (info: Creation) => task.run(async () => {
    await draft.flush()
    setNode(info)
  })
  function created(item: Volume | Arc | Chapter) {
    setNode(undefined)
    if (node?.kind === 'chapters' && 'rev' in item) {
      set(old => ({ ...old, chapters: [...old.chapters, item] }))
      choose(item)
    } else if ('outline' in item) {
      const kind = 'volume_id' in item ? 'arcs' : 'volumes'
      const items = data[kind].map(v => v.id === item.id ? item : v)
      if (!node?.existing) items.push(item)
      set(old => ({ ...old, [kind]: items }))
      if (!node?.existing && !data.chapters.length) setNode(kind === 'volumes' ? { kind: 'arcs', parent: item.id } : { kind: 'chapters', parent: item.id })
    }
  }
  function toggleLock() {
    if (!c || disabled) return
    void task.run(async () => {
      await draft.flush()
      const current = draft.snapshot().current!
      const result = await api<Chapter>('/chapters/' + c.id, 'PATCH', { rev: current.rev, locked: !current.locked })
      draft.open(result)
      set(old => ({ ...old, chapters: old.chapters.map(ch => ch.id === c.id ? result : ch) }))
    })
  }
  function commit() {
    if (!c || !confirm('确认已复核本章，定稿并使本章记忆生效？')) return
    void task.run(async () => {
      await draft.flush()
      const saved = await api<Chapter>('/chapters/' + c.id + '/commit', 'POST', { rev: draft.snapshot().current!.rev })
      draft.open(saved)
      set(old => ({ ...old, chapters: old.chapters.map(v => v.id === saved.id ? saved : v) }))
      sync(await load())
    })
  }
  function register(run: Run) {
    if (run.kind !== 'expansion') track(run)
    set(old => replaceRun(old, run))
  }
  const start: Start = (kind, count, instruction, retry) => {
    if (data.book.expansion || kind === 'expansion' || disabled || (!c && !retry)) return
    if (kind === 'plan' && (retry ? data.chapters.find(ch => ch.id === retry.chapter_id) : c)?.locked) {
      task.setError('请先解锁对应章纲。')
      return
    }
    const risk = kind === 'batch' ? '将从全书末尾空白章开始自动写作、定稿并在同弧新增章节' + (count ? '，共 ' + count + ' 章' : '') + '。可能覆盖已有内容并产生费用，确认继续？'
      : retry ? '确认按原任务参数重试「' + kinds[kind] + '」？成功后可能改写原章节。'
      : kind === 'plan' && c?.plan ? '将替换现有章纲，确认继续？'
      : kind === 'draft' && c?.content ? '将替换现有正文并影响本章记忆，确认继续？'
      : kind === 'extract' && (c?.summary || c?.changes.length) ? '将替换已有摘要和记忆变更，确认继续？' : ''
    if (risk && !confirm(risk)) return
    void task.run(async () => {
      await draft.flush()
      const current = draft.snapshot().current
      if (kind === 'polish' && !retry && (!selection?.text.trim() || selection.content !== current?.content || selection.chapter !== current.id)) throw new Error('正文已变化，请重新选择要润色的文字。')
      const run = retry ? await api<Run>('/runs/' + retry.id + '/retry', 'POST') : await api<Run>('/chapters/' + current!.id + '/runs', 'POST', {
        kind, count, instruction, rev: current!.rev, selection: kind === 'polish' ? selection?.text : undefined,
      })
      if (kind === 'polish') {
        const source = retry ? (polish?.id === retry.id ? polish.source : undefined) : selection
        if (source) { preview({ id: run.id, source }); open('polish') }
      }
      if (kind === 'plan') switchMode('plan')
      if (kind === 'draft') switchMode('content')
      register(run)
      if (run.status !== 'running') {
        const full = await api<Run>('/runs/' + run.id)
        track(full)
        sync(replaceRun(await load(), full))
      }
    })
  }
  const stop = () => task.run(async () => {
    if (!active) return
    const r = await api<Run>('/runs/' + active.id + '/stop', 'POST')
    register(r)
    if (r.status !== 'running') {
      const full = await api<Run>('/runs/' + r.id)
      track(full)
      sync(replaceRun(await load(), full))
    }
  })
  useEffect(() => {
    if (!active || active.kind === 'expansion') return
    let ended = false
    let timer: number
    const poll = async () => {
      try {
        const r = await api<Run>('/runs/' + active.id)
        if (ended) return
        if (r.status !== 'running') {
          const fresh = await load()
          if (ended) return
          warn('')
          track(r)
          sync(replaceRun(fresh, r))
          return
        }
        warn('')
        register(r)
      } catch (e) {
        if (ended) return
        warn(message(e) + ' 正在自动重连…')
      }
      timer = window.setTimeout(poll, 950)
    }
    void poll()
    return () => { ended = true; window.clearTimeout(timer); warn('') }
  }, [active?.id])

  function capture() {
    const box = ref.current
    if (!box || !c || mode !== 'content') return
    const { selectionStart: start, selectionEnd: end, value: content } = box
    if (start === end) return
    setSelection(prev => prev?.start === start && prev.end === end && prev.content === content ? prev : { chapter: c.id, start, end, content, text: content.slice(start, end) })
  }
  const result = polish && polish.source === selection && progress?.id === polish.id ? progress : undefined
  function adopt() {
    if (disabled || !result?.output || result.status !== 'done' || !selection || !c || c.id !== selection.chapter || c.content !== selection.content) return
    draft.edit({ content: c.content.slice(0, selection.start) + result.output + c.content.slice(selection.end) })
    preview(undefined)
    setSelection(undefined)
    switchMode('content')
    if (window.innerWidth < 1160) open(undefined)
  }
  function resolve(keep: boolean) {
    if (!remote || active) return
    if (!confirm(keep ? '确认用本地稿覆盖对比中的服务端版本？' : '确认舍弃本地未保存改动并读取服务端版本？')) return
    draft.resolve(remote, keep)
    compare(undefined)
    if (keep) save()
  }
  function inspect() {
    void task.run(async () => {
      const fresh = await load()
      const other = fresh.chapters.find(ch => ch.id === c?.id)
      if (!other) throw new Error('无法读取最新版本。')
      set(fresh)
      compare(other)
    })
  }
  async function download(format: string) {
    await task.run(async () => {
      await draft.flush()
      const res = await request(path + '/export/' + format)
      const link = document.createElement('a')
      link.href = URL.createObjectURL(await res.blob())
      link.download = data.book.title + '.' + format
      link.click()
      window.setTimeout(() => URL.revokeObjectURL(link.href), 10000)
    })
  }
  function startQuality(endpoint: string, body: unknown) {
    if (disabled) return
    void task.run(async () => {
      await draft.flush()
      const run = await api<Run>(endpoint, 'POST', body)
      register(run)
      if (run.status !== 'running') {
        const full = await api<Run>('/runs/' + run.id)
        track(full)
        sync(replaceRun(await load(), full))
      }
    })
  }
  return { data, set, c, state, draft, expanding, expand, openExpansion, syncExpansion, register, panel, open, tree, showTree, node, setNode, bookForm, editBook, mode, switchMode, selection, remote, compare, progress, track, network, active, task, disabled, ref, refresh, refreshImages, save, leave, select, create, created, toggleLock, commit, start, stop, capture, result, adopt, resolve, inspect, download, startQuality, next: nextNode(data, c) }
}
