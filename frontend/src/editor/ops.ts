/**
 * Manual editing engine – TypeScript mirror of backend/app/editor/timeline_ops.py.
 * Both implementations are verified against backend/tests/fixtures/timeline_ops_cases.json.
 *
 * Model: magnetic main track – clips are an ordered gapless sequence,
 * start = sum of previous durations, duration = (src_out - src_in) / speed.
 */
import type { Clip, FitMode, ReframeMode, TimelineDoc, TransitionType } from '../services/types'

export const MIN_CLIP = 0.1
export const MIN_SPEED = 0.25
export const MAX_SPEED = 4
export const TRANSITIONS: TransitionType[] = ['cut', 'crossfade', 'fade_black', 'flash']
export const FITS: FitMode[] = ['blur', 'pad', 'crop', 'smart']
export const REFRAME_MODES: ReframeMode[] = ['auto', 'center', 'manual']
export const MIN_ZOOM = 1
export const MAX_ZOOM = 3

export class TimelineError extends Error {}

export type Op =
  | { type: 'move'; clip_id: string; to_index: number }
  | { type: 'trim'; clip_id: string; src_in?: number; src_out?: number }
  | { type: 'trim_end_to'; clip_id: string; end_time: number }
  | { type: 'split'; clip_id: string; time: number; new_id?: string }
  | { type: 'duplicate'; clip_id: string; new_id?: string }
  | { type: 'replace'; clip_id: string; media_id: string; src_in?: number }
  | { type: 'delete'; clip_id: string }
  | { type: 'insert'; index?: number; media_id: string; src_in: number; src_out: number; speed?: number; new_id?: string }
  | { type: 'set_speed'; clip_id: string; speed: number }
  | { type: 'set_transition'; clip_id: string; transition: TransitionType; duration?: number }
  | { type: 'set_lock'; clip_id: string; locked: boolean }
  | { type: 'set_reframe'; clip_id: string; fit?: FitMode | null; mode?: ReframeMode; x?: number; y?: number; zoom?: number }
  | { type: 'set_doc'; fit?: TimelineDoc['fit']; outro_fade?: number; fps?: number; source_audio_mix?: number; canvas?: [number, number] }

const r = (x: number, n = 6) => {
  const f = 10 ** n
  return Math.round((x + Number.EPSILON * Math.sign(x)) * f) / f
}

export function newClipId(): string {
  const b = new Uint8Array(6)
  crypto.getRandomValues(b)
  return Array.from(b, (x) => x.toString(16).padStart(2, '0')).join('')
}

export function clone<T>(x: T): T {
  return JSON.parse(JSON.stringify(x)) as T
}

export function clipsOf(doc: TimelineDoc): Clip[] {
  return doc.tracks[0].clips
}

export function normalize(doc: TimelineDoc): TimelineDoc {
  const d = clone(doc)
  d.schema ??= 1
  d.fit ??= 'blur'
  d.outro_fade ??= 0
  d.tracks ??= [{ id: 'v1', kind: 'video', clips: [] }]
  d.audio ??= { media_id: '', offset: 0, gain: 1, source_audio_mix: 0 }
  const clips = clipsOf(d)
  let t = 0
  for (const c of clips) {
    c.speed ??= 1
    c.locked ??= false
    c.edited ??= false
    c.transition_in ??= { type: 'cut', duration: 0 }
    c.duration = r((c.src_out - c.src_in) / c.speed)
    c.start = r(t)
    t += c.duration
  }
  clips.forEach((c, i) => {
    const tr = c.transition_in
    if (!TRANSITIONS.includes(tr.type)) tr.type = 'cut'
    if (i === 0 && tr.type === 'crossfade') tr.type = 'fade_black'
    if (tr.type === 'cut') tr.duration = 0
    else {
      const prev = i > 0 ? clips[i - 1].duration : c.duration
      const limit = i > 0 ? 0.45 * Math.min(prev, c.duration) : 0.9 * c.duration
      tr.duration = r(Math.max(0, Math.min(Number(tr.duration) || 0, limit)), 4)
      if (tr.duration <= 0) {
        tr.type = 'cut'
        tr.duration = 0
      }
    }
  })
  d.duration = r(t)
  return d
}

/** Mirrors backend/app/editor/canvas.py validate_canvas. */
export function validateCanvas(c: unknown): [number, number] {
  if (!Array.isArray(c) || c.length < 2) throw new TimelineError('Canvas must be [width, height] in whole pixels')
  const [w, h] = [Number(c[0]), Number(c[1])]
  if (!Number.isInteger(w) || !Number.isInteger(h)) throw new TimelineError('Canvas must be [width, height] in whole pixels')
  if (w % 2 || h % 2) throw new TimelineError('Canvas width and height must be even')
  if (Math.min(w, h) < 128 || Math.max(w, h) > 4096) throw new TimelineError('Canvas sides must be within 128–4096 px')
  if (w * h > 3840 * 2160) throw new TimelineError('Canvas larger than 4K UHD (3840×2160 pixels)')
  if (Math.max(w / h, h / w) > 3 + 1e-9) throw new TimelineError('Canvas aspect ratio must be between 1:3 and 3:1')
  return [w, h]
}

function reframeValue(cur: Clip['reframe'] | undefined, op: { mode?: ReframeMode; x?: number; y?: number; zoom?: number }) {
  const base = { mode: 'auto' as ReframeMode, x: 0.5, y: 0.5, zoom: 1, ...(cur || {}) }
  const rf = { mode: base.mode, x: base.x, y: base.y, zoom: base.zoom }
  if (op.mode !== undefined) rf.mode = op.mode
  else if (op.x !== undefined || op.y !== undefined) rf.mode = 'manual'
  if (op.x !== undefined) rf.x = op.x
  if (op.y !== undefined) rf.y = op.y
  if (op.zoom !== undefined) rf.zoom = op.zoom
  if (!REFRAME_MODES.includes(rf.mode)) throw new TimelineError(`reframe mode must be one of ${REFRAME_MODES.join(', ')}`)
  const [x, y, z] = [Number(rf.x), Number(rf.y), Number(rf.zoom)]
  if (![x, y, z].every(Number.isFinite)) throw new TimelineError('reframe x, y and zoom must be numbers')
  rf.x = r(Math.min(1, Math.max(0, x)), 4)
  rf.y = r(Math.min(1, Math.max(0, y)), 4)
  rf.zoom = r(Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, z)), 3)
  return rf
}

function find(doc: TimelineDoc, id: string): number {
  const i = clipsOf(doc).findIndex((c) => c.id === id)
  if (i < 0) throw new TimelineError(`Clip ${id} not found`)
  return i
}

export function applyOp(doc: TimelineDoc, op: Op, media: Record<string, number> = {}): TimelineDoc {
  const d = normalize(doc)
  const clips = clipsOf(d)
  switch (op.type) {
    case 'move': {
      const i = find(d, op.clip_id)
      const [c] = clips.splice(i, 1)
      const j = Math.max(0, Math.min(Math.trunc(op.to_index), clips.length))
      c.edited = true
      clips.splice(j, 0, c)
      break
    }
    case 'trim': {
      const c = clips[find(d, op.clip_id)]
      let a = op.src_in ?? c.src_in
      let b = op.src_out ?? c.src_out
      const lim = media[c.media_id] ?? b
      a = Math.max(0, a)
      b = Math.min(lim, b)
      if ((b - a) / c.speed < MIN_CLIP) throw new TimelineError('Clip would become too short')
      c.src_in = r(a, 4)
      c.src_out = r(b, 4)
      c.edited = true
      break
    }
    case 'trim_end_to': {
      const c = clips[find(d, op.clip_id)]
      const nd = op.end_time - c.start
      if (nd < MIN_CLIP) throw new TimelineError('Clip would become too short')
      const b = c.src_in + nd * c.speed
      const lim = media[c.media_id] ?? b
      c.src_out = r(Math.min(b, lim), 4)
      c.edited = true
      break
    }
    case 'split': {
      const i = find(d, op.clip_id)
      const c = clips[i]
      const local = op.time - c.start
      if (local < MIN_CLIP || c.duration - local < MIN_CLIP) throw new TimelineError('Split point too close to clip edge')
      const cut = r(c.src_in + local * c.speed, 4)
      const second = clone(c)
      second.id = op.new_id || newClipId()
      second.src_in = cut
      second.transition_in = { type: 'cut', duration: 0 }
      second.edited = true
      c.src_out = cut
      c.edited = true
      clips.splice(i + 1, 0, second)
      break
    }
    case 'duplicate': {
      const i = find(d, op.clip_id)
      const dup = clone(clips[i])
      dup.id = op.new_id || newClipId()
      dup.edited = true
      dup.locked = false
      dup.transition_in = { type: 'cut', duration: 0 }
      clips.splice(i + 1, 0, dup)
      break
    }
    case 'replace': {
      const c = clips[find(d, op.clip_id)]
      if (!(op.media_id in media)) throw new TimelineError('Unknown media for replace')
      let need = c.duration * c.speed
      const mdur = media[op.media_id]
      let a = op.src_in ?? 0
      let speed = c.speed
      if (need > mdur) {
        speed = mdur / c.duration
        if (speed < MIN_SPEED) throw new TimelineError('Replacement clip is too short for this slot')
        a = 0
        need = mdur
      }
      a = Math.max(0, Math.min(a, mdur - need))
      Object.assign(c, { media_id: op.media_id, src_in: r(a, 4), src_out: r(a + need, 4), speed: r(speed, 4), edited: true })
      delete c.scene_index
      break
    }
    case 'delete':
      clips.splice(find(d, op.clip_id), 1)
      break
    case 'insert': {
      if (Object.keys(media).length && !(op.media_id in media)) throw new TimelineError('Unknown media for insert')
      let b = op.src_out
      if (Object.keys(media).length) b = Math.min(b, media[op.media_id])
      const sp = op.speed ?? 1
      if ((b - op.src_in) / sp < MIN_CLIP) throw new TimelineError('Inserted clip too short')
      const clip: Clip = {
        id: op.new_id || newClipId(), media_id: op.media_id, src_in: r(op.src_in, 4), src_out: r(b, 4), speed: sp,
        locked: false, edited: true, transition_in: { type: 'cut', duration: 0 }, start: 0, duration: 0,
      }
      clips.splice(Math.max(0, Math.min(op.index ?? clips.length, clips.length)), 0, clip)
      break
    }
    case 'set_speed': {
      const c = clips[find(d, op.clip_id)]
      if (op.speed < MIN_SPEED || op.speed > MAX_SPEED) throw new TimelineError(`Speed must be within ${MIN_SPEED}–${MAX_SPEED}`)
      const lim = media[c.media_id] ?? c.src_in + c.duration * op.speed
      const b = Math.min(c.src_in + c.duration * op.speed, lim)
      if ((b - c.src_in) / op.speed < MIN_CLIP) throw new TimelineError('Not enough footage at this speed')
      c.speed = op.speed
      c.src_out = r(b, 4)
      c.edited = true
      break
    }
    case 'set_transition': {
      const c = clips[find(d, op.clip_id)]
      if (!TRANSITIONS.includes(op.transition)) throw new TimelineError('Unknown transition')
      c.transition_in = { type: op.transition, duration: op.duration ?? 0 }
      c.edited = true
      break
    }
    case 'set_lock':
      clips[find(d, op.clip_id)].locked = op.locked
      break
    case 'set_reframe': {
      const c = clips[find(d, op.clip_id)]
      if (op.fit !== undefined) {
        if (op.fit === null) delete c.fit
        else if (!FITS.includes(op.fit)) throw new TimelineError('Unknown fit')
        else c.fit = op.fit
      }
      if (op.mode !== undefined || op.x !== undefined || op.y !== undefined || op.zoom !== undefined) c.reframe = reframeValue(c.reframe, op)
      c.edited = true
      break
    }
    case 'set_doc':
      if (op.fit !== undefined && !FITS.includes(op.fit)) throw new TimelineError('Unknown fit')
      if (op.fit !== undefined) d.fit = op.fit
      if (op.outro_fade !== undefined) d.outro_fade = op.outro_fade
      if (op.fps !== undefined) d.fps = op.fps
      if (op.source_audio_mix !== undefined) d.audio.source_audio_mix = op.source_audio_mix
      if (op.canvas !== undefined) d.canvas = validateCanvas(op.canvas)
      break
    default:
      throw new TimelineError(`Unknown operation '${(op as { type: string }).type}'`)
  }
  return normalize(d)
}

/** Index of the clip playing at timeline time t (binary search). */
export function clipIndexAt(clips: Clip[], t: number): number {
  let lo = 0
  let hi = clips.length - 1
  if (hi < 0) return -1
  if (t <= 0) return 0
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1
    if (clips[mid].start <= t) lo = mid
    else hi = mid - 1
  }
  return lo
}
