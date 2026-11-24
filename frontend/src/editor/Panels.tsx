import { useEffect, useState } from 'react'
import { api, urls } from '../services/api'
import type { Clip, FitMode, MediaItem, Render, Scene, TransitionType, Version } from '../services/types'
import { isEditClip } from '../services/types'
import { colorFor, errMsg, fmtBytes, fmtDate, fmtTime } from '../services/format'
import { useTimeline } from '../store/timelineStore'
import { useProject } from '../store/projectStore'
import { toast } from '../store/toastStore'
import { ProgressBar, StatusBadge } from '../components/ui'
import { MEDIA_DRAG_TYPE } from './TimelineCanvas'
import { MAX_SPEED, MAX_ZOOM, MIN_SPEED, MIN_ZOOM } from './ops'
import { aspectLabel, clipFit, scaleToTier } from './reframe'

const FIT_LABEL: Record<FitMode, string> = {
  smart: 'AI auto reframe (track subject)', blur: 'Fit + blurred background', pad: 'Letterbox (black bars)', crop: 'Center crop',
}
const ASPECTS = ['16:9', '9:16', '1:1', '4:5', '4:3', '21:9']

// ------------------------------------------------------------------ reframe (per clip)
function ReframeControls({ clip }: { clip: Clip }) {
  const { doc, apply } = useTimeline()
  const tracks = useProject((s) => s.tracks)
  if (!doc) return null
  const fit = clipFit(doc, clip)
  const rf = clip.reframe ?? { mode: 'auto' as const, x: 0.5, y: 0.5, zoom: 1 }
  const hasTrack = !!tracks[clip.media_id]?.t.length
  return (
    <div className="space-y-2">
      <span className="label">Framing</span>
      <select className="input" value={clip.fit ?? ''} onChange={(e) => apply({ type: 'set_reframe', clip_id: clip.id, fit: (e.target.value || null) as FitMode | null })}>
        <option value="">Project default ({FIT_LABEL[doc.fit]})</option>
        {(Object.keys(FIT_LABEL) as FitMode[]).map((f) => <option key={f} value={f}>{FIT_LABEL[f]}</option>)}
      </select>
      {fit === 'smart' && (
        <div className="space-y-2 rounded-md border border-ink-700 p-2">
          <div className="grid grid-cols-3 gap-1">
            {(['auto', 'center', 'manual'] as const).map((m) => (
              <button key={m} className={`btn-sm rounded ${rf.mode === m ? 'bg-accent text-white' : 'btn-ghost'}`}
                onClick={() => apply({ type: 'set_reframe', clip_id: clip.id, mode: m })}>
                {m === 'auto' ? 'Track' : m === 'center' ? 'Center' : 'Manual'}
              </button>
            ))}
          </div>
          {rf.mode === 'auto' && <div className="text-[11px] text-slate-400">{hasTrack ? 'Follows the detected subject (faces, people, motion).' : 'No subject track for this clip yet – re-run analysis. Centered for now.'}</div>}
          {rf.mode === 'manual' && (
            <>
              <label className="block text-xs text-slate-400">Horizontal {Math.round(rf.x * 100)}%
                <input type="range" className="w-full" min={0} max={1} step={0.01} value={rf.x} onChange={(e) => apply({ type: 'set_reframe', clip_id: clip.id, x: Number(e.target.value) })} />
              </label>
              <label className="block text-xs text-slate-400">Vertical {Math.round(rf.y * 100)}%
                <input type="range" className="w-full" min={0} max={1} step={0.01} value={rf.y} onChange={(e) => apply({ type: 'set_reframe', clip_id: clip.id, y: Number(e.target.value) })} />
              </label>
            </>
          )}
          <label className="block text-xs text-slate-400">Zoom {rf.zoom.toFixed(2)}×
            <input type="range" className="w-full" min={MIN_ZOOM} max={MAX_ZOOM} step={0.05} value={rf.zoom} onChange={(e) => apply({ type: 'set_reframe', clip_id: clip.id, zoom: Number(e.target.value) })} />
          </label>
        </div>
      )}
    </div>
  )
}

// ------------------------------------------------------------------ project format (aspect conversion)
function FormatControls() {
  const { doc, save } = useTimeline()
  const { projectId, refreshProject } = useProject()
  const [aspect, setAspect] = useState('')
  const [reframe, setReframe] = useState(true)
  const [busy, setBusy] = useState(false)
  if (!doc || !projectId) return null
  const cur = aspectLabel(doc.canvas[0], doc.canvas[1])

  async function convert() {
    if (!aspect || !projectId) return
    setBusy(true)
    try {
      await save({ autosave: false, label: 'Before aspect conversion' })
      const r = await api.convertAspect(projectId, { aspect, reframe, base_revision: useTimeline.getState().revision })
      if (r.version.document) useTimeline.getState().replaceFromServer(r.version.document, r.revision, r.version.number)
      void refreshProject()
      toast.ok(`Converted to ${aspect === 'original' ? 'the original aspect ratio' : aspect}${reframe ? ' with AI auto reframe' : ''} – the previous format is in History`)
      setAspect('')
    } catch (e) {
      toast.err(errMsg(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="space-y-2">
      <div className="text-xs text-slate-400">Canvas {cur} · {doc.canvas[0]}×{doc.canvas[1]} · {doc.fps} fps</div>
      <div className="flex gap-2">
        <select className="input flex-1" value={aspect} onChange={(e) => setAspect(e.target.value)} aria-label="Convert aspect ratio">
          <option value="">Convert to…</option>
          <option value="original">Original (match the footage)</option>
          {ASPECTS.filter((a) => a !== cur).map((a) => <option key={a} value={a}>{a}</option>)}
        </select>
        <button className="btn-ghost" disabled={!aspect || busy} onClick={convert}>{busy ? '…' : 'Convert'}</button>
      </div>
      <label className="flex items-center gap-2 text-xs text-slate-400">
        <input type="checkbox" checked={reframe} onChange={(e) => setReframe(e.target.checked)} /> Reframe with AI subject tracking
      </label>
    </div>
  )
}

// ------------------------------------------------------------------ media library
export function MediaLibrary({ media, scenes, mediaIndex }: { media: MediaItem[]; scenes: Record<string, Scene[]>; mediaIndex: Record<string, number> }) {
  const [open, setOpen] = useState<string | null>(null)
  const { selectedId, doc, playhead, apply } = useTimeline()
  const selected = doc?.tracks[0].clips.find((c) => c.id === selectedId) || null
  const videos = media.filter((m) => isEditClip(m) && m.status !== 'failed')

  function dragStart(e: React.DragEvent, m: MediaItem, s?: Scene) {
    const end = s?.end ?? m.duration ?? 1
    // a photo is a 10 s still: drop it as one ~3 s shot
    e.dataTransfer.setData(MEDIA_DRAG_TYPE, JSON.stringify({ media_id: m.id, src_in: s?.start ?? 0, src_out: m.still ? Math.min(end, 3) : end }))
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
                <div className="text-[11px] text-slate-500">{m.still ? '📷 photo' : fmtTime(m.duration)} · {m.width}×{m.height}</div>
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
            <ReframeControls clip={clip} />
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
          <FormatControls />
          <label className="block">
            <span className="text-xs text-slate-400">Fit clips to frame</span>
            <select className="input mt-1" value={doc.fit} onChange={(e) => apply({ type: 'set_doc', fit: e.target.value as FitMode })}>
              {(Object.keys(FIT_LABEL) as FitMode[]).map((f) => <option key={f} value={f}>{FIT_LABEL[f]}</option>)}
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
                  {r.kind === 'final' ? (
                    <>
                      <button className="btn-primary btn-sm ml-auto" title="Save the MP4 into the result folder on the server, named with date and time"
                        onClick={async () => {
                          try {
                            const s = await api.saveRender(r.id)
                            if (s.already) toast.info(`Already saved: ${s.folder}/${s.saved_as}`)
                            else toast.ok(`Saved to ${s.folder}/${s.saved_as}`)
                            onChange()
                          } catch (e) { toast.err(errMsg(e)) }
                        }}>💾 {r.settings.saved_as ? 'Saved' : 'Save to result'}</button>
                      <a className="btn-ghost btn-sm" href={urls.renderDownload(r.id)} download title="Download to this device through the browser instead">⬇ Browser</a>
                    </>
                  ) : (
                    <a className="btn-primary btn-sm ml-auto" href={urls.renderDownload(r.id)} download>Download MP4</a>
                  )}
                  <button className="btn-ghost btn-sm" onClick={async () => {
                    try { await api.deleteRender(r.id); onChange() } catch (e) { toast.err(errMsg(e)) }
                  }}>Delete</button>
                </div>
                {r.settings.saved_as && <div className="text-[11px] text-emerald-300/90">Saved on the server as result/{r.settings.saved_as}</div>}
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
  const canvas = useTimeline((s) => s.doc?.canvas) ?? [3840, 2160]
  const [resolution, setResolution] = useState('project')
  const [fps, setFps] = useState(30)
  const [codec, setCodec] = useState('h264')
  const [encoder, setEncoder] = useState('auto')
  const [caps, setCaps] = useState<{ h264_nvenc: boolean; hevc_nvenc: boolean } | null>(null)
  const [busy, setBusy] = useState(false)
  const save = useTimeline((s) => s.save)
  useEffect(() => { api.encoders().then((r) => setCaps(r.capabilities)).catch(() => setCaps(null)) }, [])
  const nvenc = codec === 'h265' ? caps?.hevc_nvenc : caps?.h264_nvenc

  async function start(saveResult: boolean) {
    setBusy(true)
    try {
      await save({ autosave: false, label: 'Before export' })
      await api.createRender(projectId, { kind: 'final', resolution, fps, codec, encoder, save_result: saveResult })
      toast.ok(saveResult ? 'Export queued – it is saved into the result folder when it finishes' : 'Export queued – progress appears below')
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
          {[['project', 'Project size'], ['2160p', '4K UHD'], ['1440p', 'QHD'], ['1080p', 'Full HD'], ['720p', 'HD']].map(([id, label]) => {
            const [w, h] = scaleToTier(canvas as [number, number], id)
            return <option key={id} value={id}>{label} — {w}×{h}</option>
          })}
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
        <button className="btn-primary" disabled={busy} onClick={() => void start(true)}
          title="Render the export, then save the MP4 into the result folder on the server (named with date and time)">
          {busy ? 'Queuing…' : '💾 Export & save'}
        </button>
        <button className="btn-ghost ml-2" disabled={busy} onClick={() => void start(false)}>Export only</button>
        <span className="ml-3 text-xs text-slate-400">Saved as result/&lt;project&gt;_&lt;date&gt;_&lt;time&gt;.mp4. Renders from the original files ({aspectLabel(canvas[0], canvas[1])}). One export runs at a time; others wait in the queue.</span>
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
