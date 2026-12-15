import { useEffect, useSyncExternalStore } from 'react'
import { api, ApiError, message, type Chapter, type Fields } from './api'

const key = (id: string) => 'mojuan:unsaved:' + id
const fields = ['title', 'plan', 'content', 'summary', 'changes'] as const
function diff(from: Chapter, to: Chapter): Partial<Fields> {
  return Object.fromEntries(fields.filter(k => k === 'changes'
    ? JSON.stringify(from[k]) !== JSON.stringify(to[k]) : from[k] !== to[k]).map(k => [k, to[k]]))
}

interface Snapshot {
  current?: Chapter
  saving: boolean
  dirty: boolean
  conflict: boolean
  error: string
  backupError: boolean
  recovered: boolean
}
const clean: Snapshot = { saving: false, dirty: false, conflict: false, error: '', backupError: false, recovered: false }

// A single writer per workspace. Edits made in flight are rebased on the returned revision.
export class Draft {
  private listeners = new Set<() => void>()
  private state = clean
  private base?: Chapter
  private pending?: Promise<void>
  private timer?: number
  constructor(private saved: (chapter: Chapter) => void) {}
  subscribe = (listener: () => void) => {
    this.listeners.add(listener)
    return () => { this.listeners.delete(listener) }
  }
  snapshot = () => this.state
  private publish(next: Partial<Snapshot>) {
    this.state = { ...this.state, ...next }
    this.listeners.forEach(fn => fn())
  }
  private cache() {
    const { current, dirty } = this.state
    if (!current) return
    try {
      if (dirty) sessionStorage.setItem(key(current.id), JSON.stringify(current))
      else sessionStorage.removeItem(key(current.id))
      if (this.state.backupError) this.publish({ backupError: false })
    } catch { this.publish({ backupError: true }) }
  }
  open(server?: Chapter) {
    window.clearTimeout(this.timer)
    this.base = server
    this.publish({ ...clean, current: server })
    if (!server) return
    let local: Chapter | undefined
    try { local = JSON.parse(sessionStorage.getItem(key(server.id)) || 'null') } catch { return }
    if (local?.id !== server.id || !Array.isArray(local.changes)) return
    const changes = diff(server, local)
    if (!Object.keys(changes).length) { this.cache(); return }
    this.publish({ current: { ...server, ...changes }, dirty: true, conflict: local.rev !== server.rev, recovered: true })
    if (!this.state.conflict) this.schedule()
  }
  private schedule() {
    window.clearTimeout(this.timer)
    this.timer = window.setTimeout(() => { void this.flush().catch(() => {}) }, 800)
  }
  edit(patch: Partial<Fields>) {
    const { current, conflict } = this.state
    if (!current || conflict) return
    if (current.locked && patch.plan !== undefined) { patch = { ...patch }; delete patch.plan }
    const invalidated = patch.content !== undefined && patch.content !== current.content
    const next = { ...current, ...(invalidated ? { summary: '', changes: [] } : {}), ...patch }
    this.publish({ current: next, dirty: true, error: '' })
    this.cache()
    this.schedule()
  }
  private async write(base: Chapter, sent: Chapter) {
    const patch = diff(base, sent)
    if (patch.content !== undefined && (sent.summary || sent.changes.length)) {
      patch.summary = sent.summary
      patch.changes = sent.changes
    }
    this.publish({ saving: true, error: '' })
    try {
      const result = await api<Chapter>('/chapters/' + base.id, 'PATCH', { ...patch, rev: base.rev })
      this.base = result
      const later = diff(sent, this.state.current!)
      this.publish({ current: { ...result, ...later }, dirty: Object.keys(later).length > 0, recovered: false })
      this.cache()
      this.saved(result)
    } catch (e) {
      this.publish({ error: message(e), conflict: e instanceof ApiError && e.status === 409 })
      throw e
    } finally { this.publish({ saving: false }) }
  }
  flush = async (): Promise<void> => {
    window.clearTimeout(this.timer)
    if (this.pending) await this.pending
    const { dirty, conflict, current } = this.state
    if (!dirty || !this.base || !current) return
    if (conflict) throw new Error('版本冲突，请先对比并选择保留的稿件。')
    if (!Object.keys(diff(this.base, current)).length) {
      this.publish({ dirty: false, current: this.base, error: '', recovered: false })
      this.cache()
      return
    }
    if (!this.pending) this.pending = this.write(this.base, current).finally(() => { this.pending = undefined })
    await this.pending
    if (this.state.dirty) await this.flush()
  }
  resolve(server: Chapter, keep: boolean) {
    const local = this.state.current!
    this.base = server
    this.publish({ ...clean, current: server })
    if (keep) this.edit(diff(server, local))
    else this.cache()
  }
}

export function useDraft(draft: Draft) {
  const state = useSyncExternalStore(draft.subscribe, draft.snapshot)
  useEffect(() => {
    const guard = (event: BeforeUnloadEvent) => {
      if (draft.snapshot().dirty) { event.preventDefault(); event.returnValue = true }
    }
    const save = () => {
      if (document.hidden && draft.snapshot().dirty) void draft.flush().catch(() => {})
    }
    window.addEventListener('beforeunload', guard)
    document.addEventListener('visibilitychange', save)
    return () => {
      window.removeEventListener('beforeunload', guard)
      document.removeEventListener('visibilitychange', save)
    }
  }, [draft])
  return state
}
