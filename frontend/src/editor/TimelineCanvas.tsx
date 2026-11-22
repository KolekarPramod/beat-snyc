import { useCallback, useEffect, useRef, useState } from 'react'
import { urls } from '../services/api'
import type { Clip, TimelineDoc } from '../services/types'
import { colorFor, fmtTime } from '../services/format'
import { useTimeline } from '../store/timelineStore'
import { clipIndexAt, MIN_CLIP } from './ops'
import { snapTargets, snapTime } from './snap'

export const MEDIA_DRAG_TYPE = 'application/x-beatsync-media'

const RULER = 22
const BEATS = 16
const TRACK = 70
const AUDIO = 46
const GAP = 6
const HEIGHT = RULER + BEATS + GAP + TRACK + GAP + AUDIO + 8
const TRACK_Y = RULER + BEATS + GAP
const AUDIO_Y = TRACK_Y + TRACK + GAP
const EDGE = 7

type Drag =
  | { kind: 'scrub' }
  | { kind: 'move'; clip: Clip; x0: number; active: boolean; x: number }
  | { kind: 'trimEnd'; clip: Clip; x0: number; x: number }
  | { kind: 'trimStart'; clip: Clip; x0: number; x: number }

interface Props {
  doc: TimelineDoc
  beats: number[]
  downbeats: number[]
  peaks: number[] | null
  audioDuration: number
  mediaIndex: Record<string, number>
  mediaNames: Record<string, string>
  onSeek: (t: number) => void
}

function niceStep(pxPerSec: number): number {
  const steps = [0.5, 1, 2, 5, 10, 15, 30, 60]
  return steps.find((s) => s * pxPerSec >= 70) ?? 120
}

export function TimelineCanvas({ doc, beats, downbeats, peaks, audioDuration, mediaIndex, mediaNames, onSeek }: Props) {
  const wrap = useRef<HTMLDivElement>(null)
  const canvas = useRef<HTMLCanvasElement>(null)
  const [width, setWidth] = useState(800)
  const [scrollX, setScrollX] = useState(0)
  const [drag, setDrag] = useState<Drag | null>(null)
  const [dropHint, setDropHint] = useState<{ x: number; mode: 'insert' | 'replace'; index: number } | null>(null)
  const [imgTick, setImgTick] = useState(0)
  const thumbs = useRef(new Map<string, HTMLImageElement>())
  const { zoom, playhead, selectedId, snap, playing } = useTimeline()
  const clips = doc.tracks[0].clips
  const total = Math.max(doc.duration, audioDuration)
  const contentW = total * zoom + 200

  useEffect(() => {
    const el = wrap.current
    if (!el) return
    const ro = new ResizeObserver(() => setWidth(el.clientWidth))
    ro.observe(el)
    setWidth(el.clientWidth)
    return () => ro.disconnect()
  }, [])

  // keep playhead visible during playback
  useEffect(() => {
    if (!playing) return
    const x = playhead * zoom - scrollX
    if (x > width - 60 || x < 0) setScrollX(Math.max(0, playhead * zoom - width * 0.25))
  }, [playhead, playing, zoom, width, scrollX])

  const thumb = useCallback((mid: string) => {
    let img = thumbs.current.get(mid)
    if (!img) {
      img = new Image()
      img.onload = () => setImgTick((n) => n + 1)
      img.src = urls.thumb(mid)
      thumbs.current.set(mid, img)
    }
    return img.complete && img.naturalWidth ? img : null
  }, [])

  const tx = useCallback((t: number) => t * zoom - scrollX, [zoom, scrollX])
  const tOf = useCallback((x: number) => (x + scrollX) / zoom, [zoom, scrollX])

  const snapTo = useCallback((t: number, excludeId?: string) => {
    const targets = snapTargets(snap, beats, downbeats, clips, excludeId)
    return snapTime(t, targets, 10 / zoom)
  }, [snap, beats, downbeats, clips, zoom])

  // geometry during an active drag (live preview)
  const preview = useCallback((): { clips: Clip[]; insertX: number | null } => {
    if (!drag || drag.kind === 'scrub') return { clips, insertX: null }
    const dx = drag.x - drag.x0
    if (drag.kind === 'move') {
      if (!drag.active) return { clips, insertX: null }
      const t = tOf(drag.x)
      const others = clips.filter((c) => c.id !== drag.clip.id)
      let idx = others.findIndex((c) => c.start + c.duration / 2 > t)
      if (idx < 0) idx = others.length
      const ix = idx < others.length ? tx(others[idx].start) : tx(others.length ? others[others.length - 1].start + others[others.length - 1].duration : 0)
      return { clips, insertX: ix }
    }
    const c = drag.clip
    const out = clips.map((x) => ({ ...x }))
    const i = out.findIndex((x) => x.id === c.id)
    if (drag.kind === 'trimEnd') {
      let end = snapTo(c.start + Math.max(MIN_CLIP, c.duration + dx / zoom), c.id)
      end = Math.max(c.start + MIN_CLIP, end)
      out[i].duration = end - c.start
    } else {
      const nd = Math.max(MIN_CLIP, c.duration - dx / zoom)
      out[i].duration = Math.min(nd, c.src_out / c.speed)
    }
    let t = 0
    for (const x of out) {
      x.start = t
      t += x.duration
    }
    return { clips: out, insertX: null }
  }, [drag, clips, tOf, tx, snapTo, zoom])

  // ---------------------------------------------------------------- draw
  useEffect(() => {
    const c = canvas.current
    if (!c) return
    const dpr = window.devicePixelRatio || 1
    c.width = width * dpr
    c.height = HEIGHT * dpr
    const g = c.getContext('2d')!
    g.setTransform(dpr, 0, 0, dpr, 0, 0)
    g.fillStyle = '#111319'
    g.fillRect(0, 0, width, HEIGHT)

    // ruler
    g.fillStyle = '#151821'
    g.fillRect(0, 0, width, RULER)
    const step = niceStep(zoom)
    g.font = '10px Inter, sans-serif'
    g.textBaseline = 'middle'
    for (let t = Math.floor(tOf(0) / step) * step; t <= tOf(width); t += step) {
      const x = Math.round(tx(t)) + 0.5
      g.strokeStyle = '#3c4456'
      g.beginPath()
      g.moveTo(x, RULER - 8)
      g.lineTo(x, RULER)
      g.stroke()
      g.fillStyle = '#94a3b8'
      g.fillText(fmtTime(t, false), x + 3, 9)
    }

    // beats lane
    const dset = new Set(downbeats.map((d) => d.toFixed(3)))
    for (const b of beats) {
      const x = tx(b)
      if (x < -2 || x > width + 2) continue
      const down = dset.has(b.toFixed(3))
      g.fillStyle = down ? '#f5b14c' : 'rgba(245,177,76,0.45)'
      g.fillRect(Math.round(x), down ? RULER + 1 : RULER + 7, down ? 2 : 1, down ? BEATS - 2 : BEATS - 8)
      if (down && zoom > 25) {
        g.fillStyle = 'rgba(245,177,76,0.07)'
        g.fillRect(Math.round(x), TRACK_Y, 1, TRACK + GAP + AUDIO)
      }
    }

    // video track
    g.fillStyle = '#0b0d11'
    g.fillRect(0, TRACK_Y, width, TRACK)
    const { clips: shown, insertX } = preview()
    for (const cl of shown) {
      const x = tx(cl.start)
      const w = cl.duration * zoom
      if (x + w < 0 || x > width) continue
      const color = colorFor(cl.media_id, mediaIndex[cl.media_id])
      g.save()
      g.beginPath()
      g.roundRect(x + 1, TRACK_Y + 2, Math.max(2, w - 2), TRACK - 4, 4)
      g.clip()
      g.fillStyle = color + '33'
      g.fillRect(x, TRACK_Y, w, TRACK)
      const img = w > 24 ? thumb(cl.media_id) : null
      if (img) {
        const th = TRACK - 22
        const tw = (img.naturalWidth / img.naturalHeight) * th
        for (let ix = x + 2; ix < x + w; ix += tw + 2) g.drawImage(img, ix, TRACK_Y + 4, tw, th)
        g.fillStyle = 'rgba(0,0,0,0.35)'
        g.fillRect(x, TRACK_Y, w, TRACK)
      }
      g.fillStyle = color
      g.fillRect(x, TRACK_Y + TRACK - 16, w, 14)
      g.fillStyle = '#0b0d11'
      g.font = '10px Inter, sans-serif'
      if (w > 40) g.fillText(`${cl.locked ? '🔒 ' : ''}${mediaNames[cl.media_id] ?? ''}`.slice(0, Math.floor(w / 6)), x + 5, TRACK_Y + TRACK - 9)
      if (w > 36) {
        g.fillStyle = '#e2e8f0'
        g.fillText(`${cl.duration.toFixed(2)}s${cl.speed !== 1 ? ` ×${cl.speed}` : ''}`, x + 5, TRACK_Y + 10)
      }
      const tr = cl.transition_in
      if (tr.type !== 'cut') {
        const tw = Math.max(6, tr.duration * zoom)
        const grad = g.createLinearGradient(x, 0, x + tw, 0)
        const tc = tr.type === 'flash' ? '255,255,255' : tr.type === 'fade_black' ? '0,0,0' : '124,92,255'
        grad.addColorStop(0, `rgba(${tc},0.85)`)
        grad.addColorStop(1, `rgba(${tc},0)`)
        g.fillStyle = grad
        g.fillRect(x, TRACK_Y, tw, TRACK - 16)
      }
      if (cl.edited) {
        g.fillStyle = '#22d3ee'
        g.beginPath()
        g.arc(x + w - 7, TRACK_Y + 8, 3, 0, Math.PI * 2)
        g.fill()
      }
      g.restore()
      g.strokeStyle = cl.id === selectedId ? '#ffffff' : 'rgba(0,0,0,0.6)'
      g.lineWidth = cl.id === selectedId ? 2 : 1
      g.beginPath()
      g.roundRect(x + 1, TRACK_Y + 2, Math.max(2, w - 2), TRACK - 4, 4)
      g.stroke()
      if (cl.id === selectedId) {
        g.fillStyle = '#ffffff'
        g.fillRect(x + 1, TRACK_Y + TRACK / 2 - 10, 3, 20)
        g.fillRect(x + w - 4, TRACK_Y + TRACK / 2 - 10, 3, 20)
      }
    }
    if (insertX != null) {
      g.fillStyle = '#22d3ee'
      g.fillRect(insertX - 1, TRACK_Y - 3, 3, TRACK + 6)
    }
    if (dropHint) {
      g.fillStyle = dropHint.mode === 'replace' ? 'rgba(34,211,238,0.25)' : '#22d3ee'
      if (dropHint.mode === 'replace' && shown[dropHint.index]) {
        const cl = shown[dropHint.index]
        g.fillRect(tx(cl.start), TRACK_Y, cl.duration * zoom, TRACK)
      } else g.fillRect(dropHint.x - 1, TRACK_Y - 3, 3, TRACK + 6)
    }

    // audio lane
    g.fillStyle = '#0b0d11'
    g.fillRect(0, AUDIO_Y, width, AUDIO)
    if (peaks && peaks.length && audioDuration > 0) {
      const mid = AUDIO_Y + AUDIO / 2
      g.fillStyle = '#3f7d8c'
      const perPx = peaks.length / (audioDuration * zoom)
      for (let x = 0; x < width; x++) {
        const t = tOf(x)
        if (t < 0 || t > audioDuration) continue
        const i0 = Math.floor(t / audioDuration * peaks.length)
        let v = 0
        for (let k = i0; k < Math.min(peaks.length, i0 + Math.max(1, Math.ceil(perPx))); k++) v = Math.max(v, peaks[k])
        const h = v * (AUDIO / 2 - 3)
        g.fillRect(x, mid - h, 1, h * 2)
      }
      g.fillStyle = '#94a3b8'
      g.fillText('♪ music', 6, AUDIO_Y + 9)
    }
    const endX = tx(doc.duration)
    if (endX < width) {
      g.fillStyle = 'rgba(244,63,94,0.5)'
      g.fillRect(endX, TRACK_Y, 1, TRACK)
    }

    // playhead
    const px = tx(playhead)
    g.fillStyle = '#f43f5e'
    g.fillRect(Math.round(px), 0, 2, HEIGHT)
    g.beginPath()
    g.moveTo(px - 5, 0)
    g.lineTo(px + 7, 0)
    g.lineTo(px + 1, 8)
    g.fill()
  }, [width, zoom, scrollX, doc, beats, downbeats, peaks, audioDuration, playhead, selectedId, preview, mediaIndex, mediaNames,
    thumb, imgTick, tx, tOf, dropHint])

  // ---------------------------------------------------------------- pointer interaction
  const hit = (x: number, y: number): { clip: Clip; edge: 'start' | 'end' | null } | null => {
    if (y < TRACK_Y || y > TRACK_Y + TRACK) return null
    const t = tOf(x)
    const i = clipIndexAt(clips, t)
    const c = clips[i]
    if (!c || t > c.start + c.duration) return null
    const x0 = tx(c.start)
    const x1 = tx(c.start + c.duration)
    if (x1 - x < EDGE && x1 - x0 > 3 * EDGE) return { clip: c, edge: 'end' }
    if (x - x0 < EDGE && x1 - x0 > 3 * EDGE) return { clip: c, edge: 'start' }
    return { clip: c, edge: null }
  }

  const local = (e: React.PointerEvent | React.DragEvent) => {
    const r = canvas.current!.getBoundingClientRect()
    return { x: e.clientX - r.left, y: e.clientY - r.top }
  }

  function onPointerDown(e: React.PointerEvent) {
    const { x, y } = local(e)
    canvas.current?.setPointerCapture(e.pointerId)
    const h = hit(x, y)
    const st = useTimeline.getState()
    if (!h) {
      if (y < TRACK_Y || y > TRACK_Y + TRACK) {
        onSeek(snapTo(Math.max(0, tOf(x))))
        setDrag({ kind: 'scrub' })
      } else st.select(null)
      return
    }
    st.select(h.clip.id)
    if (h.edge === 'end') setDrag({ kind: 'trimEnd', clip: h.clip, x0: x, x })
    else if (h.edge === 'start') setDrag({ kind: 'trimStart', clip: h.clip, x0: x, x })
    else setDrag({ kind: 'move', clip: h.clip, x0: x, x, active: false })
  }

  function onPointerMove(e: React.PointerEvent) {
    const { x, y } = local(e)
    const el = canvas.current!
    if (!drag) {
      const h = hit(x, y)
      el.style.cursor = h?.edge ? 'ew-resize' : h ? 'grab' : y < TRACK_Y ? 'text' : 'default'
      return
    }
    if (drag.kind === 'scrub') {
      onSeek(snapTo(Math.max(0, tOf(x))))
      return
    }
    if (drag.kind === 'move') {
      setDrag({ ...drag, x, active: drag.active || Math.abs(x - drag.x0) > 4 })
      el.style.cursor = 'grabbing'
      return
    }
    setDrag({ ...drag, x })
  }

  function onPointerUp() {
    const st = useTimeline.getState()
    const d = drag
    setDrag(null)
    if (!d || d.kind === 'scrub') return
    const dx = d.x - d.x0
    if (d.kind === 'move') {
      if (!d.active) {
        onSeek(Math.max(0, tOf(d.x0)))
        return
      }
      const t = tOf(d.x)
      const others = clips.filter((c) => c.id !== d.clip.id)
      let idx = others.findIndex((c) => c.start + c.duration / 2 > t)
      if (idx < 0) idx = others.length
      const cur = clips.findIndex((c) => c.id === d.clip.id)
      if (idx !== cur) st.apply({ type: 'move', clip_id: d.clip.id, to_index: idx })
      return
    }
    if (Math.abs(dx) < 2) return
    const c = d.clip
    if (d.kind === 'trimEnd') {
      const end = Math.max(c.start + MIN_CLIP, snapTo(c.start + c.duration + dx / zoom, c.id))
      st.apply({ type: 'trim_end_to', clip_id: c.id, end_time: end })
    } else {
      let nd = Math.max(MIN_CLIP, c.duration - dx / zoom)
      const snappedEnd = snapTo(c.start + nd, c.id)
      nd = Math.max(MIN_CLIP, snappedEnd - c.start)
      const newIn = Math.max(0, c.src_out - nd * c.speed)
      st.apply({ type: 'trim', clip_id: c.id, src_in: newIn })
    }
  }

  function onWheel(e: React.WheelEvent) {
    if (e.ctrlKey || e.metaKey) {
      const { x } = local(e as unknown as React.PointerEvent)
      const tAt = tOf(x)
      const nz = Math.max(8, Math.min(400, zoom * (e.deltaY < 0 ? 1.15 : 1 / 1.15)))
      useTimeline.getState().setZoom(nz)
      setScrollX(Math.max(0, tAt * nz - x))
      return
    }
    const delta = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY
    setScrollX((s) => Math.max(0, Math.min(contentW - width, s + delta)))
  }

  // drag & drop from the media library
  function dropTarget(e: React.DragEvent) {
    const { x, y } = local(e)
    if (y < TRACK_Y - 10 || y > TRACK_Y + TRACK + 10) return null
    const t = tOf(x)
    if (!clips.length) return { x: tx(0), mode: 'insert' as const, index: 0 }
    const i = clipIndexAt(clips, t)
    const c = clips[i]
    if (t > c.start + c.duration) return { x: tx(c.start + c.duration), mode: 'insert' as const, index: clips.length }
    const f = (t - c.start) / c.duration
    if (f > 0.25 && f < 0.75) return { x, mode: 'replace' as const, index: i }
    const idx = f <= 0.25 ? i : i + 1
    return { x: tx(f <= 0.25 ? c.start : c.start + c.duration), mode: 'insert' as const, index: idx }
  }

  function onDragOver(e: React.DragEvent) {
    if (!e.dataTransfer.types.includes(MEDIA_DRAG_TYPE)) return
    e.preventDefault()
    e.dataTransfer.dropEffect = 'copy'
    setDropHint(dropTarget(e))
  }

  function onDrop(e: React.DragEvent) {
    setDropHint(null)
    const raw = e.dataTransfer.getData(MEDIA_DRAG_TYPE)
    if (!raw) return
    e.preventDefault()
    const data = JSON.parse(raw) as { media_id: string; src_in: number; src_out: number }
    const target = dropTarget(e)
    if (!target) return
    const st = useTimeline.getState()
    if (target.mode === 'replace') {
      st.apply({ type: 'replace', clip_id: clips[target.index].id, media_id: data.media_id, src_in: data.src_in })
    } else {
      const period = beats.length > 1 ? (beats[beats.length - 1] - beats[0]) / (beats.length - 1) : 1
      const len = Math.min(data.src_out - data.src_in, Math.max(MIN_CLIP, period * 2))
      st.apply({ type: 'insert', index: target.index, media_id: data.media_id, src_in: data.src_in, src_out: data.src_in + len })
    }
  }

  return (
    <div ref={wrap} className="relative w-full select-none" onWheel={onWheel}>
      <canvas ref={canvas} style={{ width: '100%', height: HEIGHT, touchAction: 'none' }}
        onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp} onPointerCancel={() => setDrag(null)}
        onDragOver={onDragOver} onDragLeave={() => setDropHint(null)} onDrop={onDrop} aria-label="Timeline" role="application" />
      <input type="range" className="mt-1 w-full" min={0} max={Math.max(0, contentW - width)} value={Math.min(scrollX, Math.max(0, contentW - width))}
        onChange={(e) => setScrollX(Number(e.target.value))} aria-label="Scroll timeline" />
    </div>
  )
}
