import { useCallback, useEffect, useMemo, useRef } from 'react'
import { urls } from '../services/api'
import type { Clip, TimelineDoc } from '../services/types'
import { clipIndexAt } from './ops'
import { fmtTime } from '../services/format'

export type PreviewQuality = 'auto' | 360 | 720

export function resolveQuality(q: PreviewQuality): 360 | 720 {
  if (q !== 'auto') return q
  const small = typeof window !== 'undefined' && (window.innerWidth < 900 || /Mobi|Android|iPhone/i.test(navigator.userAgent))
  return small ? 360 : 720
}

interface Props {
  doc: TimelineDoc
  musicId: string | null
  time: number
  playing: boolean
  onTime: (t: number) => void
  onPlaying: (p: boolean) => void
  quality: PreviewQuality
  className?: string
}

const DRIFT = 0.15

/**
 * Real-time timeline playback from low-res proxies.
 * The music <audio> element is the master clock; two <video> elements are
 * double-buffered so the next clip is preloaded before each beat cut.
 * Transitions are approximated (exact output: use "Render preview").
 */
export function PreviewPlayer({ doc, musicId, time, playing, onTime, onPlaying, quality, className = '' }: Props) {
  const audio = useRef<HTMLAudioElement>(null)
  const vids = [useRef<HTMLVideoElement>(null), useRef<HTMLVideoElement>(null)]
  const overlay = useRef<HTMLDivElement>(null)
  const active = useRef(0)
  const loaded = useRef<[string | null, string | null]>([null, null]) // clip id per element
  const raf = useRef<number | null>(null)
  const clock = useRef({ t0: 0, perf0: 0 })
  const lastT = useRef(time)
  const q = resolveQuality(quality)
  const clips: Clip[] = doc.tracks[0].clips
  const mix = doc.audio?.source_audio_mix ?? 0
  const offset = doc.audio?.offset ?? 0
  const hasMusic = !!musicId

  const desiredSrcTime = (c: Clip, t: number) => Math.min(c.src_out, c.src_in + Math.max(0, t - c.start) * c.speed)

  const load = useCallback((slot: number, c: Clip, t: number, seek = true) => {
    const el = vids[slot].current
    if (!el) return
    const src = urls.proxy(c.media_id, q)
    if (el.dataset.src !== src) {
      el.dataset.src = src
      el.src = src
    }
    loaded.current[slot] = c.id
    el.playbackRate = Math.max(0.25, Math.min(4, c.speed))
    const want = desiredSrcTime(c, t)
    if (seek && Math.abs(el.currentTime - want) > 0.04) {
      try {
        el.currentTime = want
      } catch {
        /* not yet seekable – metadata pending */
      }
    }
  }, [q]) // eslint-disable-line react-hooks/exhaustive-deps

  const applyVisuals = useCallback((t: number, i: number) => {
    const c = clips[i]
    const a = vids[active.current].current
    const b = vids[1 - active.current].current
    if (!c || !a || !b) return
    a.style.zIndex = '2'
    b.style.zIndex = '1'
    const local = t - c.start
    const tr = c.transition_in
    a.style.opacity = tr.type === 'crossfade' && local < tr.duration ? String(Math.max(0, local / tr.duration)) : '1'
    let black = 0
    let white = 0
    if (tr.type === 'fade_black') {
      const half = i === 0 ? tr.duration : tr.duration / 2
      if (local < half) black = 1 - local / half
    }
    if (tr.type === 'flash' && local < tr.duration) white = 1 - local / tr.duration
    const next = clips[i + 1]
    if (next && next.transition_in.type === 'fade_black') {
      const half = next.transition_in.duration / 2
      const remain = c.start + c.duration - t
      if (remain < half) black = Math.max(black, 1 - remain / half)
    }
    if (i === clips.length - 1 && doc.outro_fade > 0) {
      const remain = doc.duration - t
      if (remain < doc.outro_fade) black = Math.max(black, 1 - remain / doc.outro_fade)
    }
    const o = overlay.current
    if (o) {
      o.style.background = white > black ? '#fff' : '#000'
      o.style.opacity = String(Math.max(black, white))
    }
  }, [clips, doc.duration, doc.outro_fade]) // eslint-disable-line react-hooks/exhaustive-deps

  /** Show the frame for time t on the active element (and preload the next clip). */
  const present = useCallback((t: number, isPlaying: boolean) => {
    const i = clipIndexAt(clips, t)
    if (i < 0) return
    const c = clips[i]
    if (loaded.current[active.current] !== c.id) {
      if (loaded.current[1 - active.current] === c.id) {
        active.current = 1 - active.current // swap to the preloaded buffer
        vids[1 - active.current].current?.pause()
      }
      load(active.current, c, t, true)
    }
    const el = vids[active.current].current
    if (el) {
      const want = desiredSrcTime(c, t)
      if (Math.abs(el.currentTime - want) > (isPlaying ? DRIFT : 0.04)) {
        try {
          el.currentTime = want
        } catch {
          /* ignore */
        }
      }
      el.muted = mix <= 0
      el.volume = Math.max(0, Math.min(1, mix))
      if (isPlaying && el.paused) void el.play().catch(() => undefined)
      if (!isPlaying && !el.paused) el.pause()
    }
    const n = clips[i + 1]
    if (n && loaded.current[1 - active.current] !== n.id) {
      load(1 - active.current, n, n.start, true)
      vids[1 - active.current].current?.pause()
    }
    applyVisuals(t, i)
  }, [clips, load, applyVisuals, mix]) // eslint-disable-line react-hooks/exhaustive-deps

  const now = useCallback((): number => {
    const au = audio.current
    if (hasMusic && au && !au.paused) return au.currentTime - offset
    return clock.current.t0 + (performance.now() - clock.current.perf0) / 1000
  }, [hasMusic, offset])

  // playback loop
  useEffect(() => {
    if (!playing) {
      if (raf.current) cancelAnimationFrame(raf.current)
      audio.current?.pause()
      vids.forEach((v) => v.current?.pause())
      return
    }
    const au = audio.current
    let start = time >= doc.duration - 0.05 ? 0 : time
    clock.current = { t0: start, perf0: performance.now() }
    if (hasMusic && au) {
      au.currentTime = start + offset
      au.volume = Math.max(0, Math.min(1, (doc.audio?.gain ?? 1) * (1 - mix)))
      void au.play().catch(() => undefined)
    }
    const tick = () => {
      const t = now()
      if (t >= doc.duration) {
        onTime(doc.duration)
        onPlaying(false)
        return
      }
      lastT.current = t
      onTime(t)
      present(t, true)
      raf.current = requestAnimationFrame(tick)
    }
    start = 0
    raf.current = requestAnimationFrame(tick)
    return () => {
      if (raf.current) cancelAnimationFrame(raf.current)
    }
  }, [playing, doc, hasMusic]) // eslint-disable-line react-hooks/exhaustive-deps

  // external seeks (scrubbing / clicking the timeline)
  useEffect(() => {
    if (Math.abs(time - lastT.current) < 0.02) return
    lastT.current = time
    if (playing) {
      clock.current = { t0: time, perf0: performance.now() }
      if (audio.current && hasMusic) audio.current.currentTime = time + offset
    }
    present(time, playing)
  }, [time]) // eslint-disable-line react-hooks/exhaustive-deps

  // reload when quality or document changes
  useEffect(() => {
    loaded.current = [null, null]
    present(time, playing)
  }, [q, doc]) // eslint-disable-line react-hooks/exhaustive-deps

  const aspect = useMemo(() => `${doc.canvas[0]} / ${doc.canvas[1]}`, [doc.canvas])
  const fit = doc.fit === 'crop' ? 'cover' : 'contain'

  return (
    <div className={`relative w-full overflow-hidden rounded-md bg-black ${className}`} style={{ aspectRatio: aspect }}>
      {vids.map((v, i) => (
        <video key={i} ref={v} className="absolute inset-0 h-full w-full" style={{ objectFit: fit }} playsInline preload="auto" muted
          onLoadedMetadata={() => present(lastT.current, playing)} />
      ))}
      <div ref={overlay} className="pointer-events-none absolute inset-0 z-[3]" style={{ opacity: 0 }} />
      {hasMusic && <audio ref={audio} src={urls.audio(musicId!)} preload="auto" />}
      <div className="absolute bottom-1 right-2 z-[4] rounded bg-black/50 px-1.5 font-mono text-[11px] text-slate-200">
        {fmtTime(time)} / {fmtTime(doc.duration)} · {q}p
      </div>
    </div>
  )
}
