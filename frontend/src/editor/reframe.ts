/**
 * Browser-side AI auto reframe: the same framing the renderer computes
 * (backend/app/video/reframe.py crop_filter) applied to the proxy <video>.
 */
import type { Clip, FitMode, SubjectTrack, TimelineDoc } from '../services/types'

/** Linear interpolation of a subject track at source time t (clamped at the ends, like numpy.interp). */
export function trackAt(track: SubjectTrack | undefined, t: number): [number, number] {
  if (!track || !track.t.length) return [0.5, 0.5]
  const ts = track.t
  if (t <= ts[0]) return [track.x[0], track.y[0]]
  const n = ts.length - 1
  if (t >= ts[n]) return [track.x[n], track.y[n]]
  let lo = 0
  let hi = n
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1
    if (ts[mid] <= t) lo = mid
    else hi = mid
  }
  const f = (t - ts[lo]) / Math.max(1e-9, ts[hi] - ts[lo])
  return [track.x[lo] + (track.x[hi] - track.x[lo]) * f, track.y[lo] + (track.y[hi] - track.y[lo]) * f]
}

export function clipFit(doc: TimelineDoc, clip: Clip): FitMode {
  return clip.fit || doc.fit || 'blur'
}

/** Subject center + zoom for a clip at source time t (auto / center / manual). */
export function framingAt(clip: Clip, track: SubjectTrack | undefined, srcTime: number): { x: number; y: number; zoom: number } {
  const rf = clip.reframe
  const zoom = rf?.zoom ?? 1
  if (rf?.mode === 'manual') return { x: rf.x, y: rf.y, zoom }
  if (rf?.mode === 'center') return { x: 0.5, y: 0.5, zoom }
  const [x, y] = trackAt(track, srcTime)
  return { x, y, zoom }
}

export interface Box {
  left: number
  top: number
  width: number
  height: number
}

/**
 * Where to draw a vw×vh video inside a W×H frame so the crop window (largest
 * W:H window, divided by zoom) is centered on (cx, cy) and clamped inside the
 * source — the renderer's crop=…,scale=W:H expressed as a CSS box.
 */
export function smartBox(vw: number, vh: number, W: number, H: number, cx: number, cy: number, zoom = 1): Box {
  if (!(vw > 0 && vh > 0 && W > 0 && H > 0)) return { left: 0, top: 0, width: W, height: H }
  const a = W / H
  const z = Math.max(1, zoom)
  const cw = Math.min(vw, vh * a) / z
  const ch = Math.min(vh, vw / a) / z
  const cropX = Math.min(Math.max(cx * vw - cw / 2, 0), vw - cw)
  const cropY = Math.min(Math.max(cy * vh - ch / 2, 0), vh - ch)
  const s = W / cw
  return { left: -cropX * s, top: -cropY * s, width: vw * s, height: vh * s }
}

/** The renderer's output size for a canvas inside a resolution tier (mirrors canvas.scale_to_tier). */
export const TIER_BOX: Record<string, [number, number]> = { '720p': [1280, 720], '1080p': [1920, 1080], '1440p': [2560, 1440], '2160p': [3840, 2160] }

const ASPECT_RATIOS: [string, number][] = [['16:9', 16 / 9], ['9:16', 9 / 16], ['1:1', 1], ['4:5', 4 / 5], ['4:3', 4 / 3], ['21:9', 21 / 9]]

export function scaleToTier(canvas: [number, number], tier: string): [number, number] {
  if (tier === 'project' || !TIER_BOX[tier]) return canvas
  const raw = canvas[0] / canvas[1]
  const named = ASPECT_RATIOS.find(([, v]) => Math.abs(raw - v) / v < 0.01)
  const ratio = named ? named[1] : raw
  const [long, short] = TIER_BOX[tier]
  const [bw, bh] = ratio >= 1 ? [long, short] : [short, long]
  const even = (x: number) => Math.max(2, Math.round(x / 2) * 2)
  if (bw / bh >= ratio) return [even(bh * ratio), even(bh)]
  return [even(bw), even(bw / ratio)]
}

export function aspectLabel(w: number, h: number): string {
  const r = w / h
  const k = ASPECT_RATIOS.find(([, v]) => Math.abs(r - v) / v < 0.01)
  return k ? k[0] : `${w}:${h}`
}
