import type { ExtractClip, ExtractSettings } from './types'

export const DURATIONS = [3, 5, 8, 10, 15]
export const COUNTS: (number | null)[] = [5, 10, 20, 50, null] // null = all
export const MIN_CLIP = 0.5
export const MAX_CLIP = 1800 // after trimming (whole-scene clips can be long single takes)
/** Clip duration 0 = "Original": every clip is one whole scene, cut exactly at the scene changes. */
export const FULL_SCENE = 0

export const MODE_INFO: Record<ExtractSettings['mode'], { label: string; hint: string }> = {
  cinematic: { label: 'Cinematic highlights', hint: 'Sharp, well-lit, well-composed shots with graceful camera moves, close-ups and wide views' },
  action: { label: 'Action highlights', hint: 'Movement first: subject action, vehicles, fast camera moves' },
  balanced: { label: 'Balanced', hint: 'A mix of cinematic and action moments' },
  scene: { label: 'Scene-based', hint: 'The best clip of every detected scene, in timeline order' },
}

export const DEFAULT_SETTINGS: ExtractSettings = { duration: 5, mode: 'balanced', count: 20, min_quality: 0.35, dedupe: true }

/** Clamp an edited in/out range to the source and the allowed clip length (in seconds). */
export function clampRange(start: number, end: number, sourceDuration: number): { start: number; end: number; error?: string } {
  let s = Math.max(0, Number.isFinite(start) ? start : 0)
  let e = Math.min(sourceDuration > 0 ? sourceDuration : Infinity, Number.isFinite(end) ? end : s + MIN_CLIP)
  s = Math.round(s * 1000) / 1000
  e = Math.round(e * 1000) / 1000
  if (e <= s) return { start: s, end: e, error: 'The clip must start before it ends' }
  if (e - s < MIN_CLIP) return { start: s, end: e, error: `A clip must be at least ${MIN_CLIP} s long` }
  if (e - s > MAX_CLIP) return { start: s, end: e, error: `A clip can be at most ${MAX_CLIP / 60} minutes long` }
  return { start: s, end: e }
}

/** Clip length for cards: "4.0 s", "1:23.4". */
export function fmtLen(d: number): string {
  return d < 60 ? `${d.toFixed(1)} s` : fmtStamp(d)
}

/** "1:02:03.5" / "12:03.5" timestamps for source positions. */
export function fmtStamp(t: number): string {
  const neg = t < 0
  t = Math.abs(t)
  const h = Math.floor(t / 3600)
  const m = Math.floor((t % 3600) / 60)
  const s = t % 60
  const ss = s.toFixed(1).padStart(4, '0')
  return `${neg ? '-' : ''}${h ? `${h}:${String(m).padStart(2, '0')}` : m}:${ss}`
}

export type ClipFilter = 'all' | 'candidate' | 'selected' | 'rejected' | 'exported'

export function filterClips(clips: ExtractClip[], f: ClipFilter, sort: 'score' | 'time'): ExtractClip[] {
  const out = clips.filter((c) => (f === 'all' ? true : f === 'exported' ? c.export_status === 'done' : c.status === f))
  return out.sort((a, b) =>
    sort === 'score' ? b.score - a.score || a.start - b.start : a.source_media_id.localeCompare(b.source_media_id) || a.start - b.start)
}

/** Clips the export button acts on: selected and not yet exported / exporting. */
export function exportable(clips: ExtractClip[]): ExtractClip[] {
  return clips.filter((c) => c.status === 'selected' && (c.export_status === 'none' || c.export_status === 'failed'))
}
