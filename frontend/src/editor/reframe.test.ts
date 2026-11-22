import { describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { aspectLabel, framingAt, scaleToTier, smartBox, trackAt } from './reframe'
import { applyOp, validateCanvas } from './ops'
import type { Clip, TimelineDoc } from '../services/types'

const dims = JSON.parse(readFileSync(resolve(__dirname, '../../../backend/tests/fixtures/canvas_dims.json'), 'utf8')) as Record<string, Record<string, [number, number]>>

describe('project formats match the backend (shared fixture)', () => {
  it('export sizes for every aspect × resolution', () => {
    for (const [aspect, tiers] of Object.entries(dims)) {
      const base = tiers['2160p']
      for (const [tier, wh] of Object.entries(tiers)) {
        expect(scaleToTier(base, tier), `${aspect} ${tier}`).toEqual(wh)
        expect(() => validateCanvas(wh)).not.toThrow()
      }
      expect(aspectLabel(base[0], base[1])).toBe(aspect)
    }
  })
  it('project size keeps the canvas', () => {
    expect(scaleToTier([1080, 1350], 'project')).toEqual([1080, 1350])
  })
})

describe('subject track interpolation', () => {
  const track = { t: [0, 1, 2], x: [0.2, 0.6, 0.6], y: [0.5, 0.3, 0.3] }
  it('interpolates and clamps like numpy.interp', () => {
    expect(trackAt(track, 0.5)[0]).toBeCloseTo(0.4)
    expect(trackAt(track, 0.5)[1]).toBeCloseTo(0.4)
    expect(trackAt(track, -1)).toEqual([0.2, 0.5])
    expect(trackAt(track, 9)).toEqual([0.6, 0.3])
    expect(trackAt(undefined, 1)).toEqual([0.5, 0.5])
  })
  it('manual / center modes ignore the track', () => {
    const c = { reframe: { mode: 'manual', x: 0.1, y: 0.9, zoom: 1.5 } } as Clip
    expect(framingAt(c, track, 1)).toEqual({ x: 0.1, y: 0.9, zoom: 1.5 })
    expect(framingAt({ reframe: { mode: 'center', x: 0, y: 0, zoom: 1 } } as Clip, track, 1)).toEqual({ x: 0.5, y: 0.5, zoom: 1 })
    expect(framingAt({} as Clip, track, 1)).toEqual({ x: 0.6, y: 0.3, zoom: 1 })
  })
})

describe('smart crop box (same window as the FFmpeg crop)', () => {
  it('16:9 source into a 9:16 frame follows the subject and clamps at the edges', () => {
    // 640x360 source, 90x160 frame: crop window = 202.5x360 source px
    const mid = smartBox(640, 360, 90, 160, 0.5, 0.5)
    expect(mid.height).toBeCloseTo(160)
    expect(mid.width).toBeCloseTo(640 * (160 / 360))
    expect(mid.left).toBeCloseTo(-(320 - 101.25) * (160 / 360))
    const left = smartBox(640, 360, 90, 160, 0.0, 0.5)
    expect(left.left).toBeCloseTo(0) // clamped to the left edge
    const right = smartBox(640, 360, 90, 160, 1.0, 0.5)
    expect(right.left + right.width).toBeCloseTo(90) // clamped to the right edge
  })
  it('zoom shrinks the crop window', () => {
    const z = smartBox(640, 360, 160, 90, 0.5, 0.5, 2)
    expect(z.width).toBeCloseTo(320)
    expect(z.left).toBeCloseTo(-80)
    expect(z.top).toBeCloseTo(-45)
  })
})

describe('format ops', () => {
  const doc = {
    schema: 1, fps: 30, canvas: [3840, 2160], fit: 'blur', duration: 1, outro_fade: 0,
    audio: { media_id: 'm', offset: 0, gain: 1, source_audio_mix: 0 },
    tracks: [{ id: 'v1', kind: 'video', clips: [{ id: 'a', media_id: 'x', src_in: 0, src_out: 1, speed: 1, locked: false, edited: false, start: 0, duration: 1, transition_in: { type: 'cut', duration: 0 } }] }],
  } as TimelineDoc
  it('converts the canvas and switches to AI reframe', () => {
    const d = applyOp(doc, { type: 'set_doc', canvas: [1080, 1920], fit: 'smart' })
    expect(d.canvas).toEqual([1080, 1920])
    expect(d.fit).toBe('smart')
  })
  it('rejects canvases the renderer cannot produce', () => {
    for (const c of [[1081, 1920], [64, 64], [4200, 1000], [3840, 3840], [4000, 1000]]) {
      expect(() => applyOp(doc, { type: 'set_doc', canvas: c as [number, number] }), String(c)).toThrow()
    }
  })
})
