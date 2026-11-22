import { create } from 'zustand'
import { api, ApiError } from '../services/api'
import type { TimelineDoc } from '../services/types'
import { applyOp, TimelineError, type Op } from '../editor/ops'
import type { SnapMode } from '../editor/snap'

const HISTORY_LIMIT = 200
const AUTOSAVE_MS = 1500

export type SaveState = 'idle' | 'dirty' | 'saving' | 'saved' | 'error' | 'conflict' | 'offline'

export interface Draft {
  projectId: string
  baseRevision: number
  doc: TimelineDoc
  ts: number
}

const draftKey = (pid: string) => `beatsync.draft.${pid}`

function safeStorage(): Storage | null {
  try {
    return typeof localStorage !== 'undefined' ? localStorage : null
  } catch {
    return null
  }
}

export function readDraft(pid: string): Draft | null {
  try {
    const raw = safeStorage()?.getItem(draftKey(pid))
    return raw ? (JSON.parse(raw) as Draft) : null
  } catch {
    return null
  }
}

export function writeDraft(d: Draft | null, pid: string): void {
  try {
    const s = safeStorage()
    if (!s) return
    if (d) s.setItem(draftKey(pid), JSON.stringify(d))
    else s.removeItem(draftKey(pid))
  } catch {
    /* storage full / private mode – the server copy is the source of truth */
  }
}

interface TimelineState {
  projectId: string | null
  doc: TimelineDoc | null
  revision: number
  versionNumber: number | null
  past: TimelineDoc[]
  future: TimelineDoc[]
  selectedId: string | null
  playhead: number
  playing: boolean
  saveState: SaveState
  saveError: string | null
  draft: Draft | null
  mediaDurations: Record<string, number>
  snap: SnapMode
  zoom: number // pixels per second
  loading: boolean

  load: (projectId: string) => Promise<void>
  setMediaDurations: (m: Record<string, number>) => void
  apply: (op: Op) => boolean
  applyMany: (ops: Op[]) => boolean
  undo: () => void
  redo: () => void
  select: (id: string | null) => void
  setPlayhead: (t: number) => void
  setPlaying: (p: boolean) => void
  setSnap: (s: SnapMode) => void
  setZoom: (z: number) => void
  save: (opts?: { autosave?: boolean; label?: string }) => Promise<void>
  restoreDraft: () => void
  discardDraft: () => void
  replaceFromServer: (doc: TimelineDoc, revision: number, versionNumber: number | null) => void
  reset: () => void
}

let timer: ReturnType<typeof setTimeout> | null = null
let onError: ((msg: string) => void) | null = null
export function setTimelineErrorHandler(fn: (msg: string) => void) {
  onError = fn
}

export const useTimeline = create<TimelineState>((set, get) => {
  function schedule() {
    if (timer) clearTimeout(timer)
    timer = setTimeout(() => void get().save({ autosave: true }), AUTOSAVE_MS)
  }

  function commit(next: TimelineDoc) {
    const { doc, past, projectId, revision } = get()
    if (!doc) return
    set({ doc: next, past: [...past, doc].slice(-HISTORY_LIMIT), future: [], saveState: 'dirty' })
    if (projectId) writeDraft({ projectId, baseRevision: revision, doc: next, ts: Date.now() }, projectId)
    schedule()
  }

  return {
    projectId: null,
    doc: null,
    revision: 0,
    versionNumber: null,
    past: [],
    future: [],
    selectedId: null,
    playhead: 0,
    playing: false,
    saveState: 'idle',
    saveError: null,
    draft: null,
    mediaDurations: {},
    snap: 'beats',
    zoom: 60,
    loading: false,

    async load(projectId) {
      if (timer) clearTimeout(timer)
      set({ projectId, loading: true, doc: null, past: [], future: [], selectedId: null, draft: null, saveState: 'idle', saveError: null })
      const { timeline } = await api.timeline(projectId)
      if (get().projectId !== projectId) return
      if (!timeline) {
        set({ loading: false, doc: null, revision: 0, versionNumber: null })
        return
      }
      const draft = readDraft(projectId)
      const usable = draft && draft.baseRevision === timeline.revision && JSON.stringify(draft.doc) !== JSON.stringify(timeline.document)
      set({
        doc: timeline.document, revision: timeline.revision, versionNumber: timeline.version.number, loading: false,
        draft: usable ? draft : null, saveState: 'saved',
      })
      if (!usable && draft) writeDraft(null, projectId)
    },
    setMediaDurations(m) {
      set({ mediaDurations: m })
    },
    apply(op) {
      return get().applyMany([op])
    },
    applyMany(ops) {
      let d = get().doc
      if (!d) return false
      try {
        for (const op of ops) d = applyOp(d, op, get().mediaDurations)
      } catch (e) {
        if (e instanceof TimelineError) {
          onError?.(e.message)
          return false
        }
        throw e
      }
      commit(d)
      return true
    },
    undo() {
      const { past, doc, future, projectId, revision } = get()
      if (!past.length || !doc) return
      const prev = past[past.length - 1]
      set({ doc: prev, past: past.slice(0, -1), future: [doc, ...future].slice(0, HISTORY_LIMIT), saveState: 'dirty' })
      if (projectId) writeDraft({ projectId, baseRevision: revision, doc: prev, ts: Date.now() }, projectId)
      schedule()
    },
    redo() {
      const { past, doc, future, projectId, revision } = get()
      if (!future.length || !doc) return
      const next = future[0]
      set({ doc: next, past: [...past, doc], future: future.slice(1), saveState: 'dirty' })
      if (projectId) writeDraft({ projectId, baseRevision: revision, doc: next, ts: Date.now() }, projectId)
      schedule()
    },
    select(id) {
      set({ selectedId: id })
    },
    setPlayhead(t) {
      const d = get().doc
      set({ playhead: Math.max(0, d ? Math.min(t, d.duration) : t) })
    },
    setPlaying(p) {
      set({ playing: p })
    },
    setSnap(s) {
      set({ snap: s })
    },
    setZoom(z) {
      set({ zoom: Math.max(8, Math.min(400, z)) })
    },
    async save(opts = {}) {
      const { projectId, doc, revision, saveState } = get()
      if (!projectId || !doc || saveState === 'conflict') return
      if (timer) clearTimeout(timer)
      set({ saveState: 'saving' })
      const sent = doc
      try {
        const r = await api.saveTimeline(projectId, sent, revision, opts.autosave ?? true, opts.label ?? '')
        if (get().projectId !== projectId) return
        const changedSince = get().doc !== sent
        set({ revision: r.revision, versionNumber: r.version.number, saveState: changedSince ? 'dirty' : 'saved', saveError: null })
        if (changedSince) {
          writeDraft({ projectId, baseRevision: r.revision, doc: get().doc!, ts: Date.now() }, projectId)
          schedule()
        } else writeDraft(null, projectId)
      } catch (e) {
        if (e instanceof ApiError && e.status === 409) set({ saveState: 'conflict', saveError: e.message })
        else if (e instanceof ApiError && e.status === 0) {
          set({ saveState: 'offline', saveError: e.message })
          timer = setTimeout(() => void get().save(opts), 5000)
        } else set({ saveState: 'error', saveError: (e as Error).message })
      }
    },
    restoreDraft() {
      const { draft, doc } = get()
      if (!draft || !doc) return
      set({ doc: draft.doc, past: [doc], future: [], draft: null, saveState: 'dirty' })
      schedule()
    },
    discardDraft() {
      const pid = get().projectId
      if (pid) writeDraft(null, pid)
      set({ draft: null })
    },
    replaceFromServer(doc, revision, versionNumber) {
      if (timer) clearTimeout(timer)
      const pid = get().projectId
      if (pid) writeDraft(null, pid)
      set({ doc, revision, versionNumber, past: [], future: [], saveState: 'saved', saveError: null, draft: null })
    },
    reset() {
      if (timer) clearTimeout(timer)
      set({ projectId: null, doc: null, past: [], future: [], selectedId: null, playhead: 0, playing: false, saveState: 'idle', draft: null })
    },
  }
})
