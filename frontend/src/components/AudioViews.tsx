import { useEffect, useRef, useState } from 'react'
import WaveSurfer from 'wavesurfer.js'
import RegionsPlugin from 'wavesurfer.js/dist/plugins/regions.esm.js'
import type { AudioResult, Clip } from '../services/types'
import { colorFor, fmtTime } from '../services/format'

const SECTION_COLORS: Record<string, string> = {
  intro: 'rgba(96,165,250,0.12)', low: 'rgba(96,165,250,0.12)', mid: 'rgba(124,92,255,0.12)', build: 'rgba(245,177,76,0.14)',
  high: 'rgba(244,114,182,0.16)', outro: 'rgba(96,165,250,0.12)', main: 'rgba(124,92,255,0.10)',
}

function useWidth<T extends HTMLElement>() {
  const ref = useRef<T>(null)
  const [w, setW] = useState(0)
  useEffect(() => {
    const el = ref.current
    if (!el) return
    const ro = new ResizeObserver(() => setW(el.clientWidth))
    ro.observe(el)
    setW(el.clientWidth)
    return () => ro.disconnect()
  }, [])
  return [ref, w] as const
}

/** Waveform (wavesurfer.js with precomputed peaks) + beat/downbeat markers + section regions. */
export function BeatWaveform({ audioUrl, peaks, analysis, height = 110 }: { audioUrl: string; peaks: number[]; analysis: AudioResult; height?: number }) {
  const [wrapRef, width] = useWidth<HTMLDivElement>()
  const holder = useRef<HTMLDivElement>(null)
  const overlay = useRef<HTMLCanvasElement>(null)
  const ws = useRef<WaveSurfer | null>(null)
  const [playing, setPlaying] = useState(false)
  const [time, setTime] = useState(0)

  useEffect(() => {
    if (!holder.current) return
    const regions = RegionsPlugin.create()
    const w = WaveSurfer.create({
      container: holder.current, height, waveColor: '#3c4456', progressColor: '#7c5cff', cursorColor: '#f5b14c', cursorWidth: 2,
      barWidth: 2, barGap: 1, barRadius: 1, url: audioUrl, peaks: [peaks], duration: analysis.duration, normalize: true,
      plugins: [regions], interact: true,
    })
    w.on('decode', () => {
      regions.clearRegions()
      for (const s of analysis.sections) {
        regions.addRegion({ start: s.start, end: s.end, color: SECTION_COLORS[s.label] || SECTION_COLORS.main, drag: false, resize: false,
          content: s.label })
      }
    })
    w.on('play', () => setPlaying(true))
    w.on('pause', () => setPlaying(false))
    w.on('timeupdate', (t) => setTime(t))
    ws.current = w
    return () => {
      w.destroy()
      ws.current = null
    }
  }, [audioUrl, peaks, analysis, height])

  useEffect(() => {
    const c = overlay.current
    if (!c || !width) return
    const dpr = window.devicePixelRatio || 1
    c.width = width * dpr
    c.height = height * dpr
    const g = c.getContext('2d')!
    g.scale(dpr, dpr)
    g.clearRect(0, 0, width, height)
    const sx = (t: number) => (t / analysis.duration) * width
    const down = new Set(analysis.downbeats.map((d) => d.toFixed(3)))
    for (const b of analysis.beats) {
      const isDown = down.has(b.toFixed(3))
      g.fillStyle = isDown ? 'rgba(245,177,76,0.95)' : 'rgba(245,177,76,0.35)'
      g.fillRect(Math.round(sx(b)), isDown ? 0 : height - 14, isDown ? 2 : 1, isDown ? height : 14)
    }
  }, [analysis, width, height])

  return (
    <div className="space-y-2">
      <div ref={wrapRef} className="relative rounded-md bg-ink-900 p-0">
        <div ref={holder} />
        <canvas ref={overlay} className="pointer-events-none absolute inset-0" style={{ width: '100%', height }} />
      </div>
      <div className="flex items-center gap-3 text-xs text-slate-400">
        <button className="btn-ghost btn-sm" onClick={() => ws.current?.playPause()}>{playing ? '❚❚ Pause' : '▶ Play'}</button>
        <span className="font-mono">{fmtTime(time)} / {fmtTime(analysis.duration)}</span>
        <span className="flex items-center gap-1"><span className="h-3 w-0.5 bg-beat" /> downbeat</span>
        <span className="flex items-center gap-1"><span className="h-2 w-px bg-beat/50" /> beat</span>
      </div>
    </div>
  )
}

/** Energy curve with section bands. */
export function EnergyGraph({ analysis, height = 90 }: { analysis: AudioResult; height?: number }) {
  const [ref, width] = useWidth<HTMLDivElement>()
  const canvas = useRef<HTMLCanvasElement>(null)
  useEffect(() => {
    const c = canvas.current
    if (!c || !width) return
    const dpr = window.devicePixelRatio || 1
    c.width = width * dpr
    c.height = height * dpr
    const g = c.getContext('2d')!
    g.scale(dpr, dpr)
    g.clearRect(0, 0, width, height)
    const d = analysis.duration
    for (const s of analysis.sections) {
      g.fillStyle = SECTION_COLORS[s.label] || SECTION_COLORS.main
      g.fillRect((s.start / d) * width, 0, ((s.end - s.start) / d) * width, height)
      g.fillStyle = '#94a3b8'
      g.font = '10px Inter, sans-serif'
      g.fillText(s.label, (s.start / d) * width + 4, 12)
    }
    const e = analysis.energy
    const grad = g.createLinearGradient(0, 0, 0, height)
    grad.addColorStop(0, 'rgba(124,92,255,0.55)')
    grad.addColorStop(1, 'rgba(124,92,255,0.02)')
    g.beginPath()
    g.moveTo(0, height)
    e.forEach((v, i) => g.lineTo((i / Math.max(1, e.length - 1)) * width, height - v * (height - 16)))
    g.lineTo(width, height)
    g.closePath()
    g.fillStyle = grad
    g.fill()
    g.beginPath()
    e.forEach((v, i) => {
      const x = (i / Math.max(1, e.length - 1)) * width
      const y = height - v * (height - 16)
      if (i) g.lineTo(x, y)
      else g.moveTo(x, y)
    })
    g.strokeStyle = '#a58fff'
    g.lineWidth = 1.5
    g.stroke()
  }, [analysis, width, height])
  return (
    <div ref={ref} className="rounded-md bg-ink-900">
      <canvas ref={canvas} style={{ width: '100%', height }} />
    </div>
  )
}

/** Compact strip of an edit: one colored block per clip (color = source clip). */
export function MiniTimeline({ clips, duration, mediaIndex, height = 26, playhead }: {
  clips: Clip[]; duration: number; mediaIndex: Record<string, number>; height?: number; playhead?: number
}) {
  return (
    <div className="relative flex w-full overflow-hidden rounded bg-ink-900" style={{ height }}>
      {clips.map((c) => (
        <div key={c.id} title={`${fmtTime(c.start)} • ${c.duration.toFixed(2)}s • ${c.transition_in.type}`}
          className="h-full border-r border-ink-950/80"
          style={{ width: `${(c.duration / duration) * 100}%`, background: colorFor(c.media_id, mediaIndex[c.media_id]), opacity: c.transition_in.type === 'cut' ? 0.85 : 0.6 }} />
      ))}
      {playhead != null && <div className="absolute top-0 h-full w-0.5 bg-white" style={{ left: `${(playhead / duration) * 100}%` }} />}
    </div>
  )
}
