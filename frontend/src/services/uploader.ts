import { create } from 'zustand'
import { api, ApiError } from './api'
import type { MediaItem, MediaRole } from './types'

export type UploadStatus = 'queued' | 'uploading' | 'finishing' | 'done' | 'error' | 'cancelled'

export interface UploadItem {
  key: string
  projectId: string
  file: File
  kind: 'video' | 'audio'
  role: MediaRole
  status: UploadStatus
  progress: number
  error?: string
  uploadId?: string
  resumed?: boolean
  media?: MediaItem
}

export const FILE_CONCURRENCY = 3
const MAX_RETRIES = 4

/** Stable key so a re-selected file after refresh resumes the same server session. */
export function clientKey(f: { name: string; size: number; lastModified: number }): string {
  return `${f.name}:${f.size}:${f.lastModified}`
}

export function missingChunks(total: number, received: number[]): number[] {
  const got = new Set(received)
  const out: number[] = []
  for (let i = 0; i < total; i++) if (!got.has(i)) out.push(i)
  return out
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms))

interface UploadState {
  items: Record<string, UploadItem>
  add: (projectId: string, files: File[], kind: 'video' | 'audio', onDone?: (m: MediaItem) => void, role?: MediaRole) => void
  cancel: (key: string) => void
  clearFinished: (projectId: string) => void
}

const controllers = new Map<string, AbortController>()
const callbacks = new Map<string, (m: MediaItem) => void>()

export const useUploads = create<UploadState>((set, get) => {
  const update = (key: string, patch: Partial<UploadItem>) =>
    set((s) => (s.items[key] ? { items: { ...s.items, [key]: { ...s.items[key], ...patch } } } : s))

  async function runOne(item: UploadItem) {
    const ctrl = new AbortController()
    controllers.set(item.key, ctrl)
    try {
      update(item.key, { status: 'uploading', error: undefined })
      const { upload } = await api.initUpload(item.projectId, {
        filename: item.file.name, size: item.file.size, kind: item.kind, client_key: clientKey(item.file), role: item.role,
      })
      const todo = missingChunks(upload.total_chunks, upload.received)
      let done = upload.total_chunks - todo.length
      update(item.key, { uploadId: upload.id, resumed: done > 0, progress: done / upload.total_chunks })
      for (const n of todo) {
        const blob = item.file.slice(n * upload.chunk_size, Math.min(item.file.size, (n + 1) * upload.chunk_size))
        let attempt = 0
        for (;;) {
          if (ctrl.signal.aborted) throw new DOMException('aborted', 'AbortError')
          try {
            await api.putChunk(upload.id, n, blob, ctrl.signal)
            break
          } catch (e) {
            if ((e as Error).name === 'AbortError') throw e
            if (e instanceof ApiError && e.status >= 400 && e.status < 500 && e.status !== 408 && e.status !== 429) throw e
            if (++attempt > MAX_RETRIES) throw e
            await sleep(1000 * 2 ** attempt)
          }
        }
        done++
        update(item.key, { progress: done / upload.total_chunks })
      }
      update(item.key, { status: 'finishing' })
      const { media } = await api.completeUpload(upload.id)
      update(item.key, { status: 'done', progress: 1, media })
      callbacks.get(item.key)?.(media)
    } catch (e) {
      if ((e as Error).name === 'AbortError') update(item.key, { status: 'cancelled' })
      else update(item.key, { status: 'error', error: (e as Error).message })
    } finally {
      controllers.delete(item.key)
      callbacks.delete(item.key)
      pump()
    }
  }

  function pump() {
    const items = Object.values(get().items)
    let active = items.filter((i) => i.status === 'uploading' || i.status === 'finishing').length
    for (const it of items) {
      if (active >= FILE_CONCURRENCY) break
      if (it.status === 'queued') {
        active++
        void runOne(it)
      }
    }
  }

  return {
    items: {},
    add(projectId, files, kind, onDone, role = 'clip') {
      const next = { ...get().items }
      for (const f of files) {
        const key = `${projectId}|${role}|${clientKey(f)}`
        if (next[key] && ['queued', 'uploading', 'finishing'].includes(next[key].status)) continue
        next[key] = { key, projectId, file: f, kind, role, status: 'queued', progress: 0 }
        if (onDone) callbacks.set(key, onDone)
      }
      set({ items: next })
      pump()
    },
    cancel(key) {
      controllers.get(key)?.abort()
      const it = get().items[key]
      if (it && it.status === 'queued') update(key, { status: 'cancelled' })
      if (it?.uploadId) void api.abortUpload(it.uploadId).catch(() => undefined)
    },
    clearFinished(projectId) {
      const next: Record<string, UploadItem> = {}
      for (const [k, v] of Object.entries(get().items)) {
        if (v.projectId === projectId && ['done', 'cancelled'].includes(v.status)) continue
        next[k] = v
      }
      set({ items: next })
    },
  }
})
