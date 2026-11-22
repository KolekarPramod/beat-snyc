import type { Clip } from '../services/types'

export type SnapMode = 'off' | 'beats' | 'downbeats' | 'edges'

export function snapTargets(mode: SnapMode, beats: number[], downbeats: number[], clips: Clip[], excludeId?: string): number[] {
  if (mode === 'off') return []
  const edges = clips.filter((c) => c.id !== excludeId).flatMap((c) => [c.start, c.start + c.duration])
  if (mode === 'downbeats') return [...downbeats, ...edges]
  if (mode === 'beats') return [...beats, ...edges]
  return edges
}

/** Snap t to the nearest target within tolerance (seconds); returns t unchanged otherwise. */
export function snapTime(t: number, targets: number[], tolerance: number): number {
  let best = t
  let bd = tolerance
  for (const x of targets) {
    const d = Math.abs(x - t)
    if (d <= bd) {
      best = x
      bd = d
    }
  }
  return best
}

export function nearestBeat(t: number, beats: number[]): number | null {
  if (!beats.length) return null
  let best = beats[0]
  for (const b of beats) if (Math.abs(b - t) < Math.abs(best - t)) best = b
  return best
}
