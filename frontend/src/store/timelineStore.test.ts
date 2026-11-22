import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import type { TimelineDoc } from '../services/types'

const fixture = JSON.parse(readFileSync(resolve(__dirname, '../../../backend/tests/fixtures/timeline_ops_cases.json'), 'utf8')) as {
  base: TimelineDoc
  media: Record<string, number>
}

// in-memory localStorage
const mem = new Map<string, string>()
;(globalThis as unknown as { localStorage: Storage }).localStorage = {
  getItem: (k: string) => mem.get(k) ?? null,
  setItem: (k: string, v: string) => void mem.set(k, v),
  removeItem: (k: string) => void mem.delete(k),
  clear: () => mem.clear(),
  key: () => null,
  length: 0,
} as Storage

const server = { revision: 3, doc: fixture.base as TimelineDoc, saves: 0, conflict: false }
vi.mock('../services/api', () => {
  class ApiError extends Error {
    status: number
    constructor(status: number, msg: string) {
      super(msg)
      this.status = status
    }
  }
  return {
    ApiError,
    api: {
      timeline: async () => ({ timeline: { id: 't', revision: server.revision, version: { number: 7 }, document: server.doc } }),
      saveTimeline: async (_pid: string, doc: TimelineDoc, base: number) => {
        if (server.conflict || base !== server.revision) throw new ApiError(409, 'changed elsewhere')
        server.saves++
        server.revision++
        server.doc = doc
        return { revision: server.revision, version: { number: 8 }, document: doc }
      },
    },
  }
})

const { useTimeline, readDraft } = await import('./timelineStore')

beforeEach(async () => {
  vi.useFakeTimers()
  mem.clear()
  server.revision = 3
  server.doc = fixture.base
  server.saves = 0
  server.conflict = false
  await useTimeline.getState().load('p1')
  useTimeline.getState().setMediaDurations(fixture.media)
})
afterEach(() => {
  vi.useRealTimers()
})

describe('timeline store', () => {
  it('applies ops with undo/redo', () => {
    const s = useTimeline.getState()
    expect(s.apply({ type: 'delete', clip_id: 'c2' })).toBe(true)
    expect(useTimeline.getState().doc!.tracks[0].clips.map((c) => c.id)).toEqual(['c1', 'c3', 'c4'])
    useTimeline.getState().undo()
    expect(useTimeline.getState().doc!.tracks[0].clips).toHaveLength(4)
    useTimeline.getState().redo()
    expect(useTimeline.getState().doc!.tracks[0].clips).toHaveLength(3)
  })

  it('rejects invalid ops without changing history', () => {
    expect(useTimeline.getState().apply({ type: 'set_speed', clip_id: 'c1', speed: 9 })).toBe(false)
    expect(useTimeline.getState().past).toHaveLength(0)
  })

  it('autosaves after debounce and clears the draft', async () => {
    useTimeline.getState().apply({ type: 'set_lock', clip_id: 'c1', locked: true })
    expect(readDraft('p1')).not.toBeNull()
    expect(useTimeline.getState().saveState).toBe('dirty')
    await vi.advanceTimersByTimeAsync(1600)
    expect(server.saves).toBe(1)
    expect(useTimeline.getState().saveState).toBe('saved')
    expect(useTimeline.getState().revision).toBe(4)
    expect(readDraft('p1')).toBeNull()
  })

  it('offers an unsaved draft after a refresh', async () => {
    server.conflict = true // save fails -> draft remains
    useTimeline.getState().apply({ type: 'delete', clip_id: 'c4' })
    await vi.advanceTimersByTimeAsync(1600)
    expect(useTimeline.getState().saveState).toBe('conflict')
    server.conflict = false
    await useTimeline.getState().load('p1') // simulated page refresh
    const st = useTimeline.getState()
    expect(st.draft).not.toBeNull()
    st.restoreDraft()
    expect(useTimeline.getState().doc!.tracks[0].clips).toHaveLength(3)
  })

  it('drops a draft based on an older revision', async () => {
    useTimeline.getState().apply({ type: 'delete', clip_id: 'c4' })
    server.revision = 10 // someone else saved meanwhile
    await useTimeline.getState().load('p1')
    expect(useTimeline.getState().draft).toBeNull()
  })
})
