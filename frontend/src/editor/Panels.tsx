import { useEffect, useState } from 'react'
import { api, urls } from '../services/api'
import type { Clip, MediaItem, Render, Scene, TransitionType, Version } from '../services/types'
import { colorFor, errMsg, fmtBytes, fmtDate, fmtTime } from '../services/format'
import { useTimeline } from '../store/timelineStore'
import { useProject } from '../store/projectStore'
import { toast } from '../store/toastStore'
import { ProgressBar, StatusBadge } from '../components/ui'
import { MEDIA_DRAG_TYPE } from './TimelineCanvas'
import { MAX_SPEED, MIN_SPEED } from './ops'

// ------------------------------------------------------------------ media library
export function MediaLibrary({ media, scenes, mediaIndex }: { media: MediaItem[]; scenes: Record<string, Scene[]>; mediaIndex: Record<string, number> }) {
  const [open, setOpen] = useState<string | null>(null)
  const { selectedId, doc, playhead, apply } = useTimeline()
  const selected = doc?.tracks[0].clips.find((c) => c.id === selectedId) || null
  const videos = media.filter((m) => m.kind === 'video' && m.status !== 'failed')

  function dragStart(e: React.DragEvent, m: MediaItem, s?: Scene) {
    e.dataTransfer.setData(MEDIA_DRAG_TYPE, JSON.stringify({ media_id: m.id, src_in: s?.start ?? 0, src_out: s?.end ?? m.duration ?? 1 }))
    e.dataTransfer.effectAllowed = 'copy'
  }

  function insertAtPlayhead(m: MediaItem, s?: Scene) {
    if (!doc) return
    const clips = doc.tracks[0].clips
    let idx = clips.findIndex((c) => c.start + c.duration / 2 > playhead)
    if (idx < 0) idx = clips.length
    const a = s?.start ?? 0
    const b = Math.min(s?.end ?? m.duration ?? 1, a + 2)
    apply({ type: 'insert', index: idx, media_id: m.id, src_in: a, src_out: b })
  }

  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center justify-between border-b border-ink-700 px-3 py-2">
        <span className="label">Media library</span>
        <span className="text-[11px] text-slate-500">{videos.length} clips</span>
      </div>
      <div className="flex-1 space-y-1.5 overflow-y-auto p-2">
        {videos.map((m) => (
          <div key={m.id} className="rounded-md border border-ink-700 bg-ink-900">
            <div draggable onDragStart={(e) => dragStart(e, m)} className="flex cursor-grab items-center gap-2 p-1.5" title="Drag onto the timeline">
              <div className="relative h-10 w-14 shrink-0 overflow-hidden rounded bg-black">
                {m.has_thumb && <img src={urls.thumb(m.id)} className="h-full w-full object-cover" alt="" loading="lazy" />}
                <span className="absolute left-0 top-0 h-full w-1" style={{ background: colorFor(m.id, mediaIndex[m.id]) }} />
              </div>
              <div className="min-w-0 flex-1">
                <div className="truncate text-xs text-slate-200">{m.filename}</div>
                <div className="text-[11px] text-slate-500">{fmtTime(m.duration)} · {m.width}×{m.height}</div>
              </div>
              <button className="text-xs text-slate-400 hover:text-white" onClick={() => setOpen(open === m.id ? null : m.id)}
                aria-label="Show scenes">{open === m.id ? '▾' : '▸'}</button>
            </div>
            <div className="flex gap-1 px-1.5 pb-1.5">
              <button className="btn-ghost btn-sm flex-1" onClick={() => insertAtPlayhead(m)}>Insert</button>
              <button className="btn-ghost btn-sm flex-1" disabled={!selected || selected.locked}
                onClick={() => selected && apply({ type: 'replace', clip_id: selected.id, media_id: m.id, src_in: 0 })}>Replace</button>
            </div>
            {open === m.id && (
              <div className="grid grid-cols-2 gap-1 border-t border-ink-700 p-1.5">
                {(scenes[m.id] || []).map((s) => (
                  <div key={s.index} draggable onDragStart={(e) => dragStart(e, m, s)} onDoubleClick={() => insertAtPlayhead(m, s)}
                    className="cursor-grab overflow-hidden rounded bg-black" title={`Scene ${s.index + 1}: ${fmtTime(s.start)}–${fmtTime(s.end)} · drag or double-click`}>
                    {s.thumb ? <img src={urls.sceneThumb(m.id, s.index)} className="aspect-video w-full object-cover" alt="" loading="lazy" />
                      : <div className="aspect-video" />}
                    <div className="flex justify-between px-1 text-[10px] text-slate-400">
                      <span>{s.duration.toFixed(1)}s</span>
                      <span>{s.flags.blurry ? 'blurry' : s.flags.dark ? 'dark' : `q${Math.round(s.quality * 100)}`}</span>
                    </div>
                  </div>
                ))}
                {!(scenes[m.id] || []).length && <div className="col-span-2 text-[11px] text-slate-500">No scene data yet.</div>}
              </div>
            )}
          </div>
        ))}
      </div>
    </div>
  )
}

// ------------------------------------------------------------------ properties
const TRANSITION_LABEL: Record<TransitionType, string> = { cut: 'Cut', crossfade: 'Crossfade', fade_black: 'Fade through black', flash: 'Flash (white)' }
const SPEEDS = [0.25, 0.5, 0.75, 1, 1.25, 1.5, 2, 3, 4]

function NumField({ label, value, onCommit, step = 0.01, min, max }: { label: string; value: number; onCommit: (v: number) => void; step?: number; min?: number; max?: number }) {
  const [v, setV] = useState(value.toFixed(3))
  useEffect(() => setV(value.toFixed(3)), [value])
  return (
    <label className="block">
      <span className="label">{label}</span>
      <input className="input mt-1 font-mono" type="number" step={step} min={min} max={max} value={v} onChange={(e) => setV(e.target.value)}
        onBlur={() => { const n = Number(v); if (isFinite(n) && Math.abs(n - value) > 1e-6) onCommit(n); else setV(value.toFixed(3)) }}
        onKeyDown={(e) => e.key === 'Enter' && (e.target as HTMLInputElement).blur()} />
    </label>
  )
}

export function PropertiesPanel({ mediaById }: { mediaById: Record<string, MediaItem> }) {
  const { doc, selectedId, apply, playhead } = useTimeline()
  if (!doc) return null
  const clip: Clip | undefined = doc.tracks[0].clips.find((c) => c.id === selectedId)
  const m = clip ? mediaById[clip.media_id] : undefined
  return (
    <div className="flex h-full flex-col">
      <div className="border-b border-ink-700 px-3 py-2"><span className="label">Properties</span></div>
      <div className="flex-1 space-y-4 overflow-y-auto p-3">
        {clip ? (
          <>
            <div>
              <div className="truncate text-sm font-medium text-slate-100">{m?.filename ?? 'Clip'}</div>
              <div className="text-xs text-slate-400">Starts {fmtTime(clip.start)} · {clip.duration.toFixed(3)}s on timeline</div>
              <div className="mt-1 flex gap-1">
                {clip.locked && <span className="chip bg-amber-500/15 text-amber-300">locked</span>}
                {clip.edited && <span className="chip bg-cyan-500/15 text-cyan-300">edited</span>}
              </div>
            </div>
            <div className="grid grid-cols-2 gap-2">
              <NumField label="Source in" value={clip.src_in} min={0} onCommit={(v) => apply({ type: 'trim', clip_id: clip.id, src_in: v })} />
              <NumField label="Source out" value={clip.src_out} max={m?.duration ?? undefined} onCommit={(v) => apply({ type: 'trim', clip_id: clip.id, src_out: v })} />
            </div>
            <label className="block">
              <span className="label">Speed</span>
              <select className="input mt-1" value={clip.speed} onChange={(e) => apply({ type: 'set_speed', clip_id: clip.id, speed: Number(e.target.value) })}>
                {[...new Set([...SPEEDS, clip.speed])].sort((a, b) => a - b).filter((s) => s >= MIN_SPEED && s <= MAX_SPEED)
                  .map((s) => <option key={s} value={s}>{s}×{s < 1 ? ' (slow motion)' : ''}</option>)}
              </select>
            </label>
            <div>
              <span className="label">Transition in</span>
              <select className="input mt-1" value={clip.transition_in.type}
                onChange={(e) => apply({ type: 'set_transition', clip_id: clip.id, transition: e.target.value as TransitionType, duration: clip.transition_in.duration || 0.3 })}>
                {(Object.keys(TRANSITION_LABEL) as TransitionType[]).map((t) => <option key={t} value={t}>{TRANSITION_LABEL[t]}</option>)}
              </select>
              {clip.transition_in.type !== 'cut' && (
                <div className="mt-2 flex items-center gap-2">
                  <input type="range" min={0.05} max={2} step={0.05} value={clip.transition_in.duration} className="flex-1"
                    onChange={(e) => apply({ type: 'set_transition', clip_id: clip.id, transition: clip.transition_in.type, duration: Number(e.target.value) })} />
                  <span className="w-12 text-right font-mono text-xs">{clip.transition_in.duration.toFixed(2)}s</span>
                </div>
              )}
            </div>
            <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={clip.locked} onChange={(e) => apply({ type: 'set_lock', clip_id: clip.id, locked: e.target.checked })} />
              Lock clip (keep it when regenerating)
            </label>
            <div className="grid grid-cols-2 gap-2">
              <button className="btn-ghost" onClick={() => apply({ type: 'split', clip_id: clip.id, time: playhead })}
                disabled={!(playhead > clip.start + 0.1 && playhead < clip.start + clip.duration - 0.1)}>Split at playhead</button>
              <button className="btn-ghost" onClick={() => apply({ type: 'duplicate', clip_id: clip.id })}>Duplicate</button>
              <button className="btn-danger col-span-2" onClick={() => apply({ type: 'delete', clip_id: clip.id })}>Delete clip</button>
            </div>
          </>
        ) : (
          <div className="text-sm text-slate-400">Select a clip on the timeline to edit it.</div>
        )}
        <div className="space-y-3 border-t border-ink-700 pt-3">
          <div className="label">Project output</div>
          <label className="block">
            <span className="text-xs text-slate-400">Fit clips to frame</span>
            <select className="input mt-1" value={doc.fit} onChange={(e) => apply({ type: 'set_doc', fit: e.target.value as 'blur' | 'pad' | 'crop' })}>
              <option value="blur">Blurred background</option>
              <option value="pad">Letterbox (black bars)</option>
              <option value="crop">Crop to fill</option>
            </select>
          </label>
          <label className="block">
            <span className="text-xs text-slate-400">Clip audio mixed with music: {Math.round(doc.audio.source_audio_mix * 100)}%</span>
            <input type="range" className="w-full" min={0} max={1} step={0.05} value={doc.audio.source_audio_mix}
              onChange={(e) => apply({ type: 'set_doc', source_audio_mix: Number(e.target.value) })} />
          </label>
          <label className="block">
            <span className="text-xs text-slate-400">Fade out at end: {doc.outro_fade.toFixed(1)}s</span>
            <input type="range" className="w-full" min={0} max={5} step={0.1} value={doc.outro_fade}
              onChange={(e) => apply({ type: 'set_doc', outro_fade: Number(e.target.value) })} />
          </label>
        </div>
      </div>
    </div>
  )
}

// ------------------------------------------------------------------ renders (export + previews)
export function RenderList({ projectId, renders, onChange }: { projectId: string; renders: Render[]; onChange: () => void }) {
  const progress = useProject((s) => s.jobProgress)
  if (!renders.length) return <div className="text-sm text-slate-500">No renders yet.</div>
  return (
    <div className="space-y-2">
      {renders.map((r) => {
        const live = r.job_id ? progress[r.job_id] : undefined
        const p = r.status === 'done' ? 1 : live?.progress ?? r.progress
        const msg = live?.message || r.message
        return (
          <div key={r.id} className="rounded-md border border-ink-700 bg-ink-900 p-2.5">
            <div className="flex items-center justify-between gap-2">
              <div className="text-sm text-slate-200">
                {r.kind === 'final' ? 'Export' : 'Preview'} · {r.settings.width}×{r.settings.height} · {r.settings.fps} fps · {r.settings.codec.toUpperCase()}
                <span className="ml-2 text-xs text-slate-500">{fmtDate(r.created_at)}</span>
              </div>
              <StatusBadge status={r.status} />
            </div>
            {(r.status === 'queued' || r.status === 'running') && (
              <div className="mt-2 space-y-1">
                <ProgressBar value={p} />
                <div className="flex justify-between text-[11px] text-slate-400">
                  <span>{msg}</span>
                  <button className="text-rose-300 hover:text-rose-200" onClick={async () => { await api.cancelRender(r.id); onChange() }}>Cancel</button>
                </div>
              </div>
            )}
            {r.status === 'failed' && <div className="mt-1 text-xs text-rose-300">{r.error}</div>}
            {r.status === 'done' && r.output && (
              <div className="mt-2 space-y-2">
                {r.kind === 'preview' && <video src={urls.renderFile(r.id)} controls className="w-full rounded bg-black" preload="metadata" />}
                <div className="flex flex-wrap items-center gap-2 text-xs text-slate-400">
                  <span>{fmtBytes(r.output.size_bytes)} · {r.output.probe.codec} · {r.output.probe.frames} frames · {r.output.probe.duration.toFixed(2)}s · {r.encoder_used}</span>
                  <a className="btn-primary btn-sm ml-auto" href={urls.renderDownload(r.id)} download>Download MP4</a>
                  <button className="btn-ghost btn-sm" onClick={async () => {
                    try { await api.deleteRender(r.id); onChange() } catch (e) { toast.err(errMsg(e)) }
                  }}>Delete</button>
                </div>
              </div>
            )}
          </div>
        )
      })}
      <div className="hidden">{projectId}</div>
    </div>
  )
}

export function ExportForm({ projectId, onStarted }: { projectId: string; onStarted: () => void }) {
  const [resolution, setResolution] = useState('2160p')
  const [fps, setFps] = useState(30)
  const [codec, setCodec] = useState('h264')
  const [encoder, setEncoder] = useState('auto')
  const [caps, setCaps] = useState<{ h264_nvenc: boolean; hevc_nvenc: boolean } | null>(null)
  const [busy, setBusy] = useState(false)
  const save = useTimeline((s) => s.save)
  useEffect(() => { api.encoders().then((r) => setCaps(r.capabilities)).catch(() => setCaps(null)) }, [])
  const nvenc = codec === 'h265' ? caps?.hevc_nvenc : caps?.h264_nvenc

  async function start() {
    setBusy(true)
    try {
      await save({ autosave: false, label: 'Before export' })
      await api.createRender(projectId, { kind: 'final', resolution, fps, codec, encoder })
      toast.ok('Export queued – progress appears below')
      onStarted()
    } catch (e) {
      toast.err(errMsg(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
      <label className="block"><span className="label">Resolution</span>
        <select className="input mt-1" value={resolution} onChange={(e) => setResolution(e.target.value)}>
          <option value="2160p">4K UHD (2160p)</option><option value="1080p">Full HD (1080p)</option>
        </select></label>
      <label className="block"><span className="label">Frame rate</span>
        <select className="input mt-1" value={fps} onChange={(e) => setFps(Number(e.target.value))}>
          <option value={30}>30 fps</option><option value={60}>60 fps</option><option value={24}>24 fps</option><option value={25}>25 fps</option><option value={50}>50 fps</option>
        </select></label>
      <label className="block"><span className="label">Codec</span>
        <select className="input mt-1" value={codec} onChange={(e) => setCodec(e.target.value)}>
          <option value="h264">H.264 (most compatible)</option><option value="h265">H.265 / HEVC (smaller)</option>
        </select></label>
      <label className="block"><span className="label">Encoder</span>
        <select className="input mt-1" value={encoder} onChange={(e) => setEncoder(e.target.value)}>
          <option value="auto">Auto {nvenc ? '(NVIDIA GPU)' : '(CPU)'}</option>
          <option value="nvenc" disabled={!nvenc}>NVIDIA NVENC {nvenc ? '' : '– unavailable'}</option>
          <option value="cpu">CPU (x264/x265)</option>
        </select></label>
      <div className="col-span-2 flex items-end sm:col-span-4">
        <button className="btn-primary" disabled={busy} onClick={start}>{busy ? 'Queuing…' : 'Start export'}</button>
        <span className="ml-3 text-xs text-slate-400">Renders from the original files. One 4K export runs at a time; others wait in the queue.</span>
      </div>
    </div>
  )
}

// ------------------------------------------------------------------ version history
export function HistoryPanel({ projectId, onRestored }: { projectId: string; onRestored: (rev: number) => void }) {
  const [versions, setVersions] = useState<Version[]>([])
  const [current, setCurrent] = useState<string | null>(null)
  const versionNumber = useTimeline((s) => s.versionNumber)
  useEffect(() => {
    api.versions(projectId).then((r) => { setVersions(r.versions); setCurrent(r.current_version_id) }).catch(() => undefined)
  }, [projectId, versionNumber])
  return (
    <div className="max-h-[60vh] space-y-1 overflow-y-auto">
      {versions.map((v) => (
        <div key={v.id} className={`flex items-center justify-between rounded px-2 py-1.5 text-sm ${v.id === current ? 'bg-accent/15' : 'hover:bg-ink-800'}`}>
          <div>
            <div className="text-slate-200">v{v.number} · {v.label || v.source}</div>
            <div className="text-[11px] text-slate-500">{fmtDate(v.created_at)} · {v.clips} clips · {fmtTime(v.duration)}</div>
          </div>
          {v.id !== current && (
            <button className="btn-ghost btn-sm" onClick={async () => {
              try {
                const r = await api.restoreVersion(projectId, v.number)
                onRestored(r.revision)
                toast.ok(`Restored version ${v.number}`)
              } catch (e) { toast.err(errMsg(e)) }
            }}>Restore</button>
          )}
        </div>
      ))}
    </div>
  )
}
