import { useCallback, useEffect, useMemo, useRef } from 'react'
import { urls } from '../services/api'
import type { Clip, SubjectTrack, TimelineDoc } from '../services/types'
import { clipIndexAt } from './ops'
import { clipFit, framingAt, smartBox } from './reframe'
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
  /** AI auto reframe subject tracks (media_id -> path); smart-fit clips follow them */
  tracks?: Record<string, SubjectTrack>
}

const DRIFT = 0.15

/**
 * Real-time timeline playback from low-res proxies.
 * The music <audio> element is the master clock; two <video> elements are
 * double-buffered so the next clip is preloaded before each beat cut.
 * Transitions are approximated (exact output: use "Render preview").
 */
export function PreviewPlayer({ doc, musicId, time, playing, onTime, onPlaying, quality, className = '', tracks }: Props) {
  const box = useRef<HTMLDivElement>(null)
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
  const loop = !!doc.audio?.loop  // music repeats under an edit longer than the song (as in the export)
  const hasMusic = !!musicId
  /** Song position for timeline time ``t`` (wraps when the music loops). */
  const songPos = (t: number): number => {
    const d = audio.current?.duration
    const p = t + offset
    return loop && d && Number.isFinite(d) && d > 0 ? p % d : p
  }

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

  /** Position a video element for its clip's fit mode (smart = subject-tracking crop, like the renderer). */
  const frame = useCallback((el: HTMLVideoElement | null, c: Clip | undefined, t: number) => {
    if (!el || !c) return
    const fit = clipFit(doc, c)
    const W = box.current?.clientWidth ?? 0
    const H = box.current?.clientHeight ?? 0
    if (fit === 'smart' && el.videoWidth && W && H) {
      const f = framingAt(c, tracks?.[c.media_id], desiredSrcTime(c, t))
      const b = smartBox(el.videoWidth, el.videoHeight, W, H, f.x, f.y, f.zoom)
      el.style.objectFit = 'fill'
      el.style.left = `${b.left}px`
      el.style.top = `${b.top}px`
      el.style.width = `${b.width}px`
      el.style.height = `${b.height}px`
    } else {
      el.style.objectFit = fit === 'crop' || fit === 'smart' ? 'cover' : 'contain'
      el.style.left = '0px'
      el.style.top = '0px'
      el.style.width = '100%'
      el.style.height = '100%'
    }
  }, [doc, tracks]) // eslint-disable-line react-hooks/exhaustive-deps

  const applyVisuals = useCallback((t: number, i: number) => {
    const c = clips[i]
    const a = vids[active.current].current
    const b = vids[1 - active.current].current
    if (!c || !a || !b) return
    a.style.zIndex = '2'
    b.style.zIndex = '1'
    frame(a, c, t)
    const nxt = clips[i + 1]
    if (nxt && loaded.current[1 - active.current] === nxt.id) frame(b, nxt, nxt.start)
    else if (i > 0 && loaded.current[1 - active.current] === clips[i - 1].id) frame(b, clips[i - 1], t)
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
  }, [clips, doc.duration, doc.outro_fade, frame]) // eslint-disable-line react-hooks/exhaustive-deps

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
    if (hasMusic && au && !au.paused && !loop) return au.currentTime - offset
    return clock.current.t0 + (performance.now() - clock.current.perf0) / 1000
  }, [hasMusic, offset, loop])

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
      au.currentTime = songPos(start)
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
      if (loop && hasMusic && au && !au.paused && Math.abs(au.currentTime - songPos(t)) > 0.15 &&
          Math.abs(au.currentTime - songPos(t)) < (au.duration || Infinity) - 0.15) au.currentTime = songPos(t)  // keep the looped song in sync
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
      if (audio.current && hasMusic) audio.current.currentTime = songPos(time)
    }
    present(time, playing)
  }, [time]) // eslint-disable-line react-hooks/exhaustive-deps

  // reload when quality or document changes
  useEffect(() => {
    loaded.current = [null, null]
    present(time, playing)
  }, [q, doc]) // eslint-disable-line react-hooks/exhaustive-deps

  // re-frame when tracks arrive or the player is resized (phone rotation, panel resize)
  useEffect(() => {
    present(lastT.current, playing)
    const el = box.current
    if (!el || typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(() => present(lastT.current, playing))
    ro.observe(el)
    return () => ro.disconnect()
  }, [tracks]) // eslint-disable-line react-hooks/exhaustive-deps

  const aspect = useMemo(() => `${doc.canvas[0]} / ${doc.canvas[1]}`, [doc.canvas])

  return (
    <div ref={box} className={`relative w-full overflow-hidden rounded-md bg-black ${className}`} style={{ aspectRatio: aspect }}>
      {vids.map((v, i) => (
        <video key={i} ref={v} className="absolute" style={{ left: 0, top: 0, width: '100%', height: '100%', objectFit: 'contain' }}
          playsInline preload="auto" muted onLoadedMetadata={() => present(lastT.current, playing)} />
      ))}
      <div ref={overlay} className="pointer-events-none absolute inset-0 z-[3]" style={{ opacity: 0 }} />
      {hasMusic && <audio ref={audio} src={urls.audio(musicId!)} preload="auto" loop={loop} />}
      <div className="absolute bottom-1 right-2 z-[4] rounded bg-black/50 px-1.5 font-mono text-[11px] text-slate-200">
        {fmtTime(time)} / {fmtTime(doc.duration)} · {q}p
      </div>
    </div>
  )
}
