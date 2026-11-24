import { describe, expect, it } from 'vitest'
import { clampRange, exportable, filterClips, fmtLen, fmtStamp } from './extract'
import type { ExtractClip } from './types'

const clip = (id: string, over: Partial<ExtractClip> = {}): ExtractClip => ({
  id, run_id: 'r', source_media_id: 's', rank: 1, start: 0, end: 5, duration: 5, auto_start: 0, auto_end: 5, score: 0.5,
  scores: {}, tags: [], description: '', info: {}, status: 'candidate', has_thumb: false, export_status: 'none',
  export_media_id: null, export_error: null, created_at: '', ...over,
})

describe('clampRange', () => {
  it('clamps to the source', () => {
    expect(clampRange(-2, 999, 100)).toEqual({ start: 0, end: 100 })
    expect(clampRange(0, 500, 3600).error).toBeUndefined() // long whole-scene clips are fine
    expect(clampRange(0, 2000, 3600).error).toMatch(/at most 30 minutes/)
    expect(clampRange(95, 120, 100)).toEqual({ start: 95, end: 100 })
  })
  it('rejects empty and reversed ranges', () => {
    expect(clampRange(10, 10.2, 100).error).toMatch(/at least/)
    expect(clampRange(10, 5, 100).error).toMatch(/before/)
  })
})

describe('fmtStamp', () => {
  it('formats minutes and hours', () => {
    expect(fmtStamp(3.25)).toBe('0:03.3')
    expect(fmtStamp(723.5)).toBe('12:03.5')
    expect(fmtStamp(3723)).toBe('1:02:03.0')
  })
})

describe('gallery helpers', () => {
  const clips = [
    clip('a', { score: 0.2, start: 50 }),
    clip('b', { score: 0.9, start: 10, status: 'selected' }),
    clip('c', { score: 0.5, start: 30, status: 'selected', export_status: 'done', export_media_id: 'm' }),
    clip('d', { score: 0.7, start: 20, status: 'rejected' }),
  ]
  it('filters and sorts', () => {
    expect(filterClips(clips, 'all', 'score').map((c) => c.id)).toEqual(['b', 'd', 'c', 'a'])
    expect(filterClips(clips, 'all', 'time').map((c) => c.id)).toEqual(['b', 'd', 'c', 'a'].sort((x, y) => clips.find((c) => c.id === x)!.start - clips.find((c) => c.id === y)!.start))
    expect(filterClips(clips, 'selected', 'score').map((c) => c.id)).toEqual(['b', 'c'])
    expect(filterClips(clips, 'exported', 'score').map((c) => c.id)).toEqual(['c'])
  })
  it('exports only selected, not yet exported clips', () => {
    expect(exportable(clips).map((c) => c.id)).toEqual(['b'])
  })
})

describe('fmtLen', () => {
  it('formats short and long clip lengths', () => {
    expect(fmtLen(4)).toBe('4.0 s')
    expect(fmtLen(83.4)).toBe('1:23.4')
  })
})
