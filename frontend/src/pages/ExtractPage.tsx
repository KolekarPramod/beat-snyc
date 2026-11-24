import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useParams } from 'react-router-dom'
import { api, urls } from '../services/api'
import { events } from '../services/ws'
import { errMsg, fmtBytes, fmtTime } from '../services/format'
import { useUploads } from '../services/uploader'
import { useProject } from '../store/projectStore'
import { toast } from '../store/toastStore'
import { Empty, Modal, ProgressBar, Spinner, StatusBadge } from '../components/ui'
import { DropZone } from './UploadPage'
import {
  COUNTS, DEFAULT_SETTINGS, DURATIONS, FULL_SCENE, MODE_INFO, clampRange, fmtLen, exportable, filterClips, fmtStamp, type ClipFilter,
} from '../services/extract'
import type { ExtractClip, ExtractMode, ExtractRun, ExtractSettings, ExtractState, MediaItem } from '../services/types'

const SOURCE_ACCEPT = '.mp4,.mov,.m4v,.mkv,.webm,.avi,.mts,.m2ts,.3gp,.mpeg,.mpg,.wmv,.ts,video/*'
const PREFS_KEY = 'bs.extract.settings'

function loadPrefs(): ExtractSettings {
  try {
    const raw = localStorage.getItem(PREFS_KEY)
    if (raw) return { ...DEFAULT_SETTINGS, ...(JSON.parse(raw) as Partial<ExtractSettings>) }
  } catch {
    /* storage unavailable */
  }
  return { ...DEFAULT_SETTINGS }
}

function savePrefs(s: ExtractSettings) {
  try {
    localStorage.setItem(PREFS_KEY, JSON.stringify(s))
  } catch {
    /* storage unavailable */
  }
}

function Seg<T extends string | number | null>({ value, options, onChange, label }: {
  value: T; options: { v: T; label: string; title?: string }[]; onChange: (v: T) => void; label?: string
}) {
  return (
    <div className="flex flex-wrap gap-1" role="radiogroup" aria-label={label}>
      {options.map((o) => (
        <button key={String(o.v)} type="button" role="radio" aria-checked={o.v === value} title={o.title}
          className={`rounded px-2 py-1 text-xs font-medium ${o.v === value ? 'bg-accent text-white' : 'bg-ink-700 text-slate-300 hover:bg-ink-600'}`}
          onClick={() => onChange(o.v)}>{o.label}</button>
      ))}
    </div>
  )
}

function SourceCard({ m, checked, onToggle, onRemove }: { m: MediaItem; checked: boolean; onToggle: () => void; onRemove?: () => void }) {
  const ready = m.status === 'analyzed'
  return (
    <label className={`panel flex cursor-pointer gap-3 overflow-hidden p-2 ${checked && ready ? 'border-accent/60' : ''}`}>
      <input type="checkbox" className="mt-1" checked={checked && ready} disabled={!ready} onChange={onToggle} />
      <div className="relative h-16 w-28 shrink-0 overflow-hidden rounded bg-black">
        {m.has_thumb ? <img src={urls.thumb(m.id)} alt="" className="h-full w-full object-cover" loading="lazy" /> : (
          <div className="flex h-full items-center justify-center text-[10px] text-slate-500">{m.status === 'failed' ? 'unreadable' : 'processing…'}</div>
        )}
      </div>
      <div className="min-w-0 flex-1 space-y-0.5 text-[11px]">
        <div className="truncate text-xs text-slate-100" title={m.filename}>{m.filename}</div>
        <div className="text-slate-400">
          {fmtTime(m.duration, false)} · {m.width && m.height ? `${m.width}×${m.height}` : '–'} · {m.fps ? `${Math.round(m.fps)} fps` : '–'} · {fmtBytes(m.size_bytes)}
        </div>
        <div className="flex items-center gap-2">
          <StatusBadge status={m.status} />
          {m.analysis?.summary && <span className="text-slate-500">{m.analysis.summary.scene_count} scenes</span>}
          {onRemove && <button type="button" className="ml-auto text-slate-500 hover:text-rose-300" onClick={(e) => { e.preventDefault(); onRemove() }}>Remove</button>}
        </div>
        {m.error && <div className="line-clamp-2 text-rose-300" title={m.error}>{m.error}</div>}
      </div>
    </label>
  )
}

function ScoreBar({ label, v }: { label: string; v: number | undefined }) {
  return (
    <div className="flex items-center gap-2 text-[11px]">
      <span className="w-20 shrink-0 text-slate-400">{label}</span>
      <ProgressBar value={v ?? 0} className="flex-1" />
      <span className="w-8 text-right tabular-nums text-slate-300">{Math.round((v ?? 0) * 100)}</span>
    </div>
  )
}

function ClipCard({ c, sourceName, onOpen, onStatus, onDelete }: {
  c: ExtractClip; sourceName: string; onOpen: () => void; onStatus: (s: ExtractClip['status']) => void; onDelete: () => void
}) {
  const [hover, setHover] = useState(false)
  const vid = useRef<HTMLVideoElement>(null)
  const border = c.status === 'selected' ? 'border-emerald-500/70' : c.status === 'rejected' ? 'border-ink-700 opacity-50' : ''
  return (
    <div className={`panel flex flex-col overflow-hidden ${border}`}>
      <button type="button" className="relative aspect-video bg-black" onClick={onOpen} onMouseEnter={() => setHover(true)} onMouseLeave={() => setHover(false)}
        aria-label={`Preview clip ${c.rank}`}>
        {c.has_thumb && <img src={urls.clipThumb(c.id)} alt="" className="absolute inset-0 h-full w-full object-cover" loading="lazy" />}
        {hover && (
          <video ref={vid} className="absolute inset-0 h-full w-full object-cover" muted playsInline autoPlay preload="auto"
            src={`${urls.proxy(c.source_media_id, 360)}#t=${c.start.toFixed(2)},${c.end.toFixed(2)}`}
            onTimeUpdate={(e) => { const v = e.currentTarget; if (v.currentTime >= c.end) v.currentTime = c.start }} />
        )}
        <span className="chip absolute left-1 top-1 bg-black/70 text-slate-100">#{c.rank}</span>
        <span className="chip absolute right-1 top-1 bg-black/70 tabular-nums text-slate-100">{fmtLen(c.duration)}</span>
        <span className="chip absolute bottom-1 left-1 bg-black/70 tabular-nums text-slate-200">{fmtStamp(c.start)} → {fmtStamp(c.end)}</span>
        <span className="chip absolute bottom-1 right-1 bg-accent/90 tabular-nums text-white" title="AI score for the chosen mode">{Math.round(c.score * 100)}</span>
      </button>
      <div className="flex flex-1 flex-col gap-1.5 p-2 text-[11px]">
        <div className="truncate text-slate-400" title={sourceName}>{sourceName}</div>
        <div className="line-clamp-2 text-slate-200" title={c.description}>{c.description}</div>
        <div className="flex flex-wrap gap-1">
          {c.tags.slice(0, 6).map((t) => <span key={t} className="chip bg-ink-700 text-slate-300">{t}</span>)}
          {c.tags.length > 6 && <span className="chip bg-ink-800 text-slate-500" title={c.tags.slice(6).join(', ')}>+{c.tags.length - 6}</span>}
        </div>
        <div className="mt-auto flex items-center gap-1 pt-1">
          <button type="button" className={`btn-sm btn ${c.status === 'selected' ? 'bg-emerald-600 text-white' : 'bg-ink-700 text-slate-200 hover:bg-ink-600'}`}
            onClick={() => onStatus(c.status === 'selected' ? 'candidate' : 'selected')} aria-pressed={c.status === 'selected'}>✓ Select</button>
          <button type="button" className={`btn-sm btn ${c.status === 'rejected' ? 'bg-rose-700 text-white' : 'bg-ink-700 text-slate-200 hover:bg-ink-600'}`}
            onClick={() => onStatus(c.status === 'rejected' ? 'candidate' : 'rejected')} aria-pressed={c.status === 'rejected'}>✕ Reject</button>
          <button type="button" className="btn-sm btn-ghost ml-auto" onClick={onDelete} title="Delete this suggestion" aria-label="Delete clip">🗑</button>
        </div>
        {c.export_status !== 'none' && (
          <div className="flex items-center gap-2">
            {c.export_status === 'done' ? (
              <>
                <span className="chip bg-emerald-500/15 text-emerald-300">in clip library</span>
                <a className="text-accent-soft hover:underline" href={urls.clipDownload(c.id)}>Download</a>
              </>
            ) : <StatusBadge status={c.export_status === 'running' ? 'running' : c.export_status} />}
            {c.export_error && <span className="truncate text-rose-300" title={c.export_error}>{c.export_error}</span>}
          </div>
        )}
      </div>
    </div>
  )
}

function PreviewModal({ c, source, onClose, onSaved }: { c: ExtractClip; source: MediaItem | undefined; onClose: () => void; onSaved: (c: ExtractClip) => void }) {
  const vid = useRef<HTMLVideoElement>(null)
  const [start, setStart] = useState(c.start)
  const [end, setEnd] = useState(c.end)
  const [busy, setBusy] = useState(false)
  const [now, setNow] = useState(c.start)
  const dur = source?.duration ?? c.end
  const frame = source?.fps ? 1 / source.fps : 1 / 30
  const range = clampRange(start, end, dur)
  const dirty = Math.abs(start - c.start) > 1e-3 || Math.abs(end - c.end) > 1e-3

  useEffect(() => {
    const v = vid.current
    if (v) v.currentTime = start
  }, [c.id]) // eslint-disable-line react-hooks/exhaustive-deps

  async function save(body: Parameters<typeof api.updateClip>[1]) {
    setBusy(true)
    try {
      const { clip } = await api.updateClip(c.id, body)
      onSaved(clip)
      setStart(clip.start)
      setEnd(clip.end)
      if (body.start !== undefined || body.reset) toast.ok('Clip range saved')
    } catch (e) {
      toast.err(errMsg(e))
    } finally {
      setBusy(false)
    }
  }

  const seek = (t: number) => { const v = vid.current; if (v) v.currentTime = Math.max(0, Math.min(dur, t)) }
  const nudge = (which: 'in' | 'out', d: number) => (which === 'in' ? setStart((s) => Math.max(0, s + d)) : setEnd((e) => Math.min(dur, e + d)))

  return (
    <Modal open onClose={onClose} title={`Clip #${c.rank} · ${source?.filename ?? ''}`} wide>
      <div className="space-y-3">
        <video ref={vid} className="aspect-video w-full rounded bg-black" controls autoPlay playsInline src={urls.proxy(c.source_media_id, 720)}
          onTimeUpdate={(e) => {
            const v = e.currentTarget
            setNow(v.currentTime)
            if (!v.paused && (v.currentTime >= end || v.currentTime < start - 0.5)) v.currentTime = start // loop the clip range
          }} />
        <div className="relative h-2 rounded bg-ink-700" aria-hidden>
          <div className="absolute h-full rounded bg-accent/70" style={{ left: `${(start / dur) * 100}%`, width: `${Math.max(0.3, ((end - start) / dur) * 100)}%` }} />
          <div className="absolute -top-1 h-4 w-0.5 bg-white" style={{ left: `${(now / dur) * 100}%` }} />
        </div>
        <div className="grid gap-3 sm:grid-cols-2">
          {(['in', 'out'] as const).map((which) => (
            <div key={which} className="space-y-1">
              <div className="label">{which === 'in' ? 'Start' : 'End'} · {fmtStamp(which === 'in' ? start : end)}</div>
              <div className="flex flex-wrap items-center gap-1">
                <input className="input w-28 tabular-nums" type="number" step={0.04} min={0} max={dur} aria-label={which === 'in' ? 'Start (seconds)' : 'End (seconds)'}
                  value={Number((which === 'in' ? start : end).toFixed(3))}
                  onChange={(e) => (which === 'in' ? setStart(Number(e.target.value)) : setEnd(Number(e.target.value)))} />
                <button type="button" className="btn-sm btn-ghost" onClick={() => nudge(which, -0.5)}>−0.5s</button>
                <button type="button" className="btn-sm btn-ghost" onClick={() => nudge(which, -frame)}>−1f</button>
                <button type="button" className="btn-sm btn-ghost" onClick={() => nudge(which, frame)}>+1f</button>
                <button type="button" className="btn-sm btn-ghost" onClick={() => nudge(which, 0.5)}>+0.5s</button>
                <button type="button" className="btn-sm btn-ghost" onClick={() => (which === 'in' ? setStart(now) : setEnd(now))}>Set to playhead</button>
                <button type="button" className="btn-sm btn-ghost" onClick={() => seek(which === 'in' ? start : end - 0.5)}>Go</button>
              </div>
            </div>
          ))}
        </div>
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <span className="text-slate-400">Length {Math.max(0, end - start).toFixed(2)} s</span>
          {range.error && <span className="text-rose-300">{range.error}</span>}
          <span className="text-slate-500">AI suggestion {fmtStamp(c.auto_start)} → {fmtStamp(c.auto_end)}</span>
          <div className="ml-auto flex gap-2">
            <button type="button" className="btn-sm btn-ghost" disabled={busy} onClick={() => void save({ reset: true })}>Reset to AI</button>
            <button type="button" className="btn-sm btn-primary" disabled={busy || !dirty || !!range.error} onClick={() => void save({ start: range.start, end: range.end })}>Save range</button>
          </div>
        </div>
        {c.export_status === 'done' && dirty && <div className="text-[11px] text-amber-300">Saving a new range keeps the exported file in the library; export again to add the new version.</div>}
        <div className="grid gap-3 border-t border-ink-700 pt-3 sm:grid-cols-2">
          <div className="space-y-1">
            <div className="text-xs text-slate-200">{c.description}</div>
            <div className="flex flex-wrap gap-1">{c.tags.map((t) => <span key={t} className="chip bg-ink-700 text-slate-300">{t}</span>)}</div>
            <div className="text-[11px] text-slate-500">Tags and description are generated automatically from the measured picture signals and object detection.</div>
          </div>
          <div className="space-y-1">
            {(['quality', 'sharpness', 'lighting', 'stability', 'composition', 'motion', 'cinematic', 'action'] as const).map((k) => (
              <ScoreBar key={k} label={k} v={c.scores[k]} />
            ))}
          </div>
        </div>
        <div className="flex gap-2 border-t border-ink-700 pt-3">
          <button type="button" className={`btn-sm btn ${c.status === 'selected' ? 'bg-emerald-600 text-white' : 'bg-ink-700 text-slate-200'}`} disabled={busy}
            onClick={() => void save({ status: c.status === 'selected' ? 'candidate' : 'selected' })}>✓ {c.status === 'selected' ? 'Selected' : 'Select'}</button>
          <button type="button" className={`btn-sm btn ${c.status === 'rejected' ? 'bg-rose-700 text-white' : 'bg-ink-700 text-slate-200'}`} disabled={busy}
            onClick={() => void save({ status: c.status === 'rejected' ? 'candidate' : 'rejected' })}>✕ {c.status === 'rejected' ? 'Rejected' : 'Reject'}</button>
        </div>
      </div>
    </Modal>
  )
}

export function ExtractPage() {
  const { projectId } = useParams()
  const { media, refreshMedia, jobProgress } = useProject()
  const uploads = useUploads()
  const [state, setState] = useState<ExtractState | null>(null)
  const [settings, setSettings] = useState<ExtractSettings>(loadPrefs)
  const [customDur, setCustomDur] = useState(false)
  const [customCount, setCustomCount] = useState(false)
  const [picked, setPicked] = useState<Record<string, boolean>>({})
  const [filter, setFilter] = useState<ClipFilter>('all')
  const [sort, setSort] = useState<'score' | 'time'>('score')
  const [open, setOpen] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const sources = useMemo(() => media.filter((m) => m.kind === 'video' && m.role === 'source'), [media])
  const projectClips = useMemo(() => media.filter((m) => m.kind === 'video' && m.role !== 'source' && !m.still && !m.extracted_from), [media])
  const byId = useMemo(() => Object.fromEntries(media.map((m) => [m.id, m])), [media])
  const mine = useMemo(() => Object.values(uploads.items).filter((i) => i.projectId === projectId && i.role === 'source' && i.status !== 'done'), [uploads.items, projectId])

  const refresh = useCallback(async () => {
    if (!projectId) return
    try {
      setState(await api.extractState(projectId))
    } catch (e) {
      toast.err(errMsg(e))
    }
  }, [projectId])

  useEffect(() => { void refresh() }, [refresh])
  useEffect(() => savePrefs(settings), [settings])
  useEffect(() => {
    const off = events.on((ev) => {
      if (ev.project_id && ev.project_id !== projectId) return
      if (ev.type === 'extract' || ev.type === 'extract_clip' || (ev.type === 'job' && String(ev.kind || '').startsWith('extract.') && ev.status !== 'running')) void refresh()
      if (ev.type === 'extract' && ev.status === 'done') toast.ok(`Clip extraction finished: ${ev.clips} clips`)
      if (ev.type === 'extract' && ev.status === 'failed') toast.err(`Clip extraction failed: ${ev.error}`)
      if (ev.type === 'extract_saved') {
        const n = Number(ev.saved || 0), already = Number(ev.already || 0)
        const where = Array.isArray(ev.folders) ? (ev.folders as string[]).join(', ') : ''
        toast.ok(`${n} clip${n === 1 ? '' : 's'} saved to ${where}${already ? ` (${already} already there)` : ''}`)
      }
    })
    return () => { off() }
  }, [projectId, refresh])

  const run: ExtractRun | undefined = state?.runs[0]
  const active = run && (run.status === 'queued' || run.status === 'running') ? run : undefined
  const exporting = !!state?.clips.some((c) => c.export_status === 'queued' || c.export_status === 'running')
  useEffect(() => {
    if (!active && !exporting) return
    const t = setInterval(() => void refresh(), 4000)
    return () => clearInterval(t)
  }, [active, exporting, refresh])

  const isPicked = (m: MediaItem) => picked[m.id] ?? m.role === 'source'
  const chosen = [...sources, ...projectClips].filter((m) => isPicked(m) && m.status === 'analyzed')
  const pendingSources = sources.filter((m) => isPicked(m) && m.status !== 'analyzed' && m.status !== 'failed')
  const liveProgress = active?.job_id ? jobProgress[active.job_id] : undefined
  const progress = liveProgress ? Math.max(liveProgress.progress, active?.progress ?? 0) : active?.progress ?? 0
  const message = liveProgress?.message || active?.message

  const clips = useMemo(() => filterClips(state?.clips ?? [], filter, sort), [state, filter, sort])
  const toExport = exportable(state?.clips ?? [])
  const counts = useMemo(() => {
    const all = state?.clips ?? []
    return {
      all: all.length, candidate: all.filter((c) => c.status === 'candidate').length, selected: all.filter((c) => c.status === 'selected').length,
      rejected: all.filter((c) => c.status === 'rejected').length, exported: all.filter((c) => c.export_status === 'done').length,
    }
  }, [state])

  function addSources(files: File[]) {
    if (!projectId || !files.length) return
    uploads.add(projectId, files, 'video', () => void refreshMedia(), 'source')
  }

  async function removeSource(m: MediaItem) {
    if (!confirm(`Remove ${m.filename} and its suggested clips? Clips already exported to the library are kept.`)) return
    try {
      await api.deleteMedia(m.id)
      await Promise.all([refreshMedia(), refresh()])
    } catch (e) {
      toast.err(errMsg(e))
    }
  }

  async function start() {
    if (!projectId || !chosen.length) return
    setBusy(true)
    try {
      await api.startExtract(projectId, { ...settings, source_ids: chosen.map((m) => m.id) })
      toast.info('Clip extraction started')
      setFilter('all')
      await refresh()
    } catch (e) {
      toast.err(errMsg(e))
    } finally {
      setBusy(false)
    }
  }

  function patchClip(c: ExtractClip) {
    setState((s) => (s ? { ...s, clips: s.clips.map((x) => (x.id === c.id ? c : x)) } : s))
  }

  async function setStatus(c: ExtractClip, status: ExtractClip['status']) {
    patchClip({ ...c, status })
    try {
      patchClip((await api.updateClip(c.id, { status })).clip)
    } catch (e) {
      toast.err(errMsg(e))
      void refresh()
    }
  }

  async function bulk(status: ExtractClip['status']) {
    if (!projectId || !clips.length) return
    try {
      await api.bulkClipStatus(projectId, clips.map((c) => c.id), status)
      await refresh()
    } catch (e) {
      toast.err(errMsg(e))
    }
  }

  async function remove(c: ExtractClip) {
    try {
      await api.deleteClip(c.id)
      setState((s) => (s ? { ...s, clips: s.clips.filter((x) => x.id !== c.id) } : s))
    } catch (e) {
      toast.err(errMsg(e))
    }
  }

  async function exportSelected() {
    if (!projectId || !toExport.length) return
    try {
      const r = await api.exportClips(projectId, toExport.map((c) => c.id))
      toast.info(`Exporting ${r.queued} clip${r.queued > 1 ? 's' : ''} at full quality – they appear in the Media tab when ready`)
      await refresh()
    } catch (e) {
      toast.err(errMsg(e))
    }
  }

  const toSave = (state?.clips ?? []).filter((c) => c.status !== 'rejected' && c.export_status !== 'queued' && c.export_status !== 'running')
  const saveFolder = state?.capabilities.save_folder

  async function saveAll() {
    if (!projectId || !toSave.length) return
    try {
      const r = await api.saveAllClips(projectId)
      toast.info(`Saving ${r.queued} clip${r.queued > 1 ? 's' : ''} to ${r.folder}/<video name>/` +
        (r.to_export ? ` – ${r.to_export} exported first at full quality` : ''))
      await refresh()
    } catch (e) {
      toast.err(errMsg(e))
    }
  }

  const openClip = state?.clips.find((c) => c.id === open)
  const sum = run?.summary
  const set = <K extends keyof ExtractSettings>(k: K, v: ExtractSettings[K]) => setSettings((s) => ({ ...s, [k]: v }))

  return (
    <div className="mx-auto max-w-7xl space-y-5 p-4 sm:p-6">
      <div>
        <h1 className="text-base font-semibold text-white">AI Smart Clip Extractor</h1>
        <p className="text-xs text-slate-400">Import long videos and let the AI pick short, high-quality clips. Originals are never modified; exported clips join this project's clip library.</p>
      </div>

      <div className="grid gap-4 lg:grid-cols-[1fr_22rem]">
        <section className="space-y-3" aria-label="Source videos">
          <DropZone label="Drop long videos here or click to browse" hint="MP4, MOV, MKV, AVI… · up to 4 hours each · resumable uploads" accept={SOURCE_ACCEPT} multiple onFiles={addSources} />
          {mine.length > 0 && (
            <div className="grid gap-2 sm:grid-cols-2">
              {mine.map((u) => (
                <div key={u.key} className="space-y-1 rounded bg-ink-900 p-2 text-xs">
                  <div className="flex justify-between gap-2"><span className="truncate text-slate-200">{u.file.name}</span>
                    <span className="shrink-0 text-slate-400">{fmtBytes(u.file.size)} · {u.status === 'uploading' ? `${Math.round(u.progress * 100)}%` : u.status}</span></div>
                  <ProgressBar value={u.progress} tone={u.status === 'error' ? 'red' : 'accent'} />
                  {u.error && <div className="text-[11px] text-rose-300">{u.error}</div>}
                  {(u.status === 'uploading' || u.status === 'queued') && <button className="text-[11px] text-slate-400 hover:text-white" onClick={() => uploads.cancel(u.key)}>Cancel</button>}
                </div>
              ))}
            </div>
          )}
          <div className="label">Source videos ({sources.length})</div>
          {sources.length === 0 ? <Empty title="No source videos yet">Import one or more long videos (weddings, events, travel, drone footage…). They are processed once; analysis results are cached for every later extraction.</Empty> : (
            <div className="grid gap-2 xl:grid-cols-2">
              {sources.map((m) => <SourceCard key={m.id} m={m} checked={isPicked(m)} onToggle={() => setPicked((p) => ({ ...p, [m.id]: !isPicked(m) }))} onRemove={() => void removeSource(m)} />)}
            </div>
          )}
          {projectClips.length > 0 && (
            <details className="panel p-2">
              <summary className="cursor-pointer text-xs text-slate-300">Also extract from existing project clips ({projectClips.filter(isPicked).length} chosen)</summary>
              <div className="mt-2 grid gap-2 xl:grid-cols-2">
                {projectClips.map((m) => <SourceCard key={m.id} m={m} checked={isPicked(m)} onToggle={() => setPicked((p) => ({ ...p, [m.id]: !isPicked(m) }))} />)}
              </div>
            </details>
          )}
        </section>

        <section className="panel h-fit space-y-4 p-3" aria-label="Extraction settings">
          <div className="space-y-1.5">
            <div className="label">Clip duration</div>
            <Seg label="Clip duration" value={customDur ? -1 : settings.duration}
              options={[{ v: FULL_SCENE, label: 'Original' }, ...DURATIONS.map((d) => ({ v: d, label: `${d}s` })), { v: -1, label: 'Custom' }]}
              onChange={(v) => {
                if (v === -1) { setCustomDur(true); if (settings.duration === FULL_SCENE) set('duration', 5) }
                else { setCustomDur(false); set('duration', v) }
              }} />
            {settings.duration === FULL_SCENE && !customDur && (
              <p className="text-[11px] text-slate-400">Each clip is one whole scene, cut exactly where the scene changes – length varies with the footage.</p>
            )}
            {customDur && <input className="input w-32" type="number" min={1} max={120} step={0.5} value={settings.duration} aria-label="Custom duration (seconds)"
              onChange={(e) => set('duration', Math.max(1, Math.min(120, Number(e.target.value) || 1)))} />}
          </div>
          <div className="space-y-1.5">
            <div className="label">Extraction mode</div>
            <div className="grid gap-1">
              {(Object.keys(MODE_INFO) as ExtractMode[]).map((m) => (
                <label key={m} className={`flex cursor-pointer gap-2 rounded p-1.5 text-xs ${settings.mode === m ? 'bg-accent/15 ring-1 ring-accent/50' : 'hover:bg-ink-800'}`}>
                  <input type="radio" name="mode" checked={settings.mode === m} onChange={() => set('mode', m)} className="mt-0.5" />
                  <span><span className="font-medium text-slate-100">{MODE_INFO[m].label}</span><br /><span className="text-slate-400">{MODE_INFO[m].hint}</span></span>
                </label>
              ))}
            </div>
          </div>
          <div className="space-y-1.5">
            <div className="label">Number of clips</div>
            <Seg label="Number of clips" value={customCount ? -1 : settings.count}
              options={[...COUNTS.map((n) => ({ v: n, label: n === null ? 'All' : String(n) })), { v: -1, label: 'Custom' }]}
              onChange={(v) => { if (v === -1) setCustomCount(true); else { setCustomCount(false); set('count', v) } }} />
            {customCount && <input className="input w-32" type="number" min={1} max={1000} value={settings.count ?? 30} aria-label="Custom number of clips"
              onChange={(e) => set('count', Math.max(1, Math.min(1000, Math.round(Number(e.target.value) || 1))))} />}
          </div>
          <div className="space-y-1.5">
            <div className="flex justify-between"><span className="label">Minimum quality</span><span className="text-xs tabular-nums text-slate-300">{Math.round(settings.min_quality * 100)}</span></div>
            <input type="range" min={0} max={0.8} step={0.05} value={settings.min_quality} className="w-full" aria-label="Minimum quality"
              onChange={(e) => set('min_quality', Number(e.target.value))} />
            <div className="text-[11px] text-slate-500">Black frames, blurry shots and transitions are always skipped.</div>
          </div>
          <label className="flex items-center gap-2 text-xs text-slate-200">
            <input type="checkbox" checked={settings.dedupe} onChange={(e) => set('dedupe', e.target.checked)} /> Skip duplicate / near-identical moments
          </label>
          {active ? (
            <div className="space-y-1.5">
              <div className="flex items-center gap-2 text-xs text-slate-200"><Spinner className="h-3 w-3" /> {message || 'Queued'}</div>
              <ProgressBar value={progress} />
              <button className="btn-sm btn-ghost" onClick={() => void api.cancelExtract(active.id).then(refresh).catch((e) => toast.err(errMsg(e)))}>Cancel</button>
            </div>
          ) : (
            <button className="btn-primary w-full" disabled={busy || !chosen.length} onClick={() => void start()}>
              ✨ Extract clips{chosen.length ? ` from ${chosen.length} video${chosen.length > 1 ? 's' : ''}` : ''}
            </button>
          )}
          {!active && !chosen.length && <div className="text-[11px] text-slate-500">{pendingSources.length ? 'Waiting for the source videos to finish processing and analysis…' : 'Import or choose at least one analyzed video.'}</div>}
          {run?.status === 'failed' && <div className="text-[11px] text-rose-300">Last run failed: {run.error}</div>}
          {state && !state.capabilities.object_detection && <div className="text-[11px] text-amber-300/80">Object detection model not installed – vehicle / people tags are limited (run scripts/fetch_models.sh on the server).</div>}
        </section>
      </div>

      <section className="space-y-3" aria-label="Extracted clips">
        <div className="flex flex-wrap items-center gap-2">
          <span className="label">Extracted clips</span>
          {run?.status === 'done' && sum && (
            <span className="text-[11px] text-slate-500">
              {sum.selected} picked from {sum.windows} candidate windows · skipped {Object.entries(sum.rejected || {}).filter(([, n]) => n).map(([k, n]) => `${n} ${k.replace('_', ' ')}`).join(', ') || 'none'}{sum.duplicates ? ` · ${sum.duplicates} duplicates` : ''}
            </span>
          )}
          <div className="ml-auto flex flex-wrap items-center gap-2">
            <Seg label="Filter" value={filter} onChange={setFilter} options={[
              { v: 'all', label: `All ${counts.all}` }, { v: 'candidate', label: `New ${counts.candidate}` }, { v: 'selected', label: `Selected ${counts.selected}` },
              { v: 'rejected', label: `Rejected ${counts.rejected}` }, { v: 'exported', label: `In library ${counts.exported}` }]} />
            <Seg label="Sort" value={sort} onChange={setSort} options={[{ v: 'score', label: 'Best first' }, { v: 'time', label: 'Timeline' }]} />
            <button className="btn-sm btn-ghost" disabled={!clips.length} onClick={() => void bulk('selected')}>Select all shown</button>
            <button className="btn-sm btn-ghost" disabled={!clips.length} onClick={() => void bulk('candidate')}>Clear</button>
            <button className="btn-sm btn-primary" disabled={!toExport.length} onClick={() => void exportSelected()}>
              Export {toExport.length || ''} selected to library
            </button>
            {saveFolder && (
              <button className="btn-sm btn-primary" disabled={!toSave.length} onClick={() => void saveAll()}
                title={`Export every clip that is not rejected and save the files into ${saveFolder}/<video name>/ on the server`}>
                💾 Save all {toSave.length || ''} to {saveFolder}
              </button>
            )}
          </div>
        </div>
        {!state ? <div className="flex justify-center p-6"><Spinner /></div> : clips.length === 0 ? (
          <Empty title={state.clips.length ? 'No clips match this filter' : 'No clips yet'}>
            {state.clips.length ? 'Change the filter above.' : 'Choose source videos and settings, then press “Extract clips”.'}
          </Empty>
        ) : (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
            {clips.map((c) => (
              <ClipCard key={c.id} c={c} sourceName={byId[c.source_media_id]?.filename ?? c.info.source_name ?? ''} onOpen={() => setOpen(c.id)}
                onStatus={(s) => void setStatus(c, s)} onDelete={() => void remove(c)} />
            ))}
          </div>
        )}
      </section>
      {openClip && <PreviewModal c={openClip} source={byId[openClip.source_media_id]} onClose={() => setOpen(null)} onSaved={patchClip} />}
    </div>
  )
}
