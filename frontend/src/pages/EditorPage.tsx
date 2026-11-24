import { useCallback, useEffect, useMemo, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api } from '../services/api'
import type { Preset, Render } from '../services/types'
import { isEditClip } from '../services/types'
import { errMsg, fmtTime } from '../services/format'
import { events } from '../services/ws'
import { projectAi, projectEdit, useProject } from '../store/projectStore'
import { setTimelineErrorHandler, useTimeline, type SaveState } from '../store/timelineStore'
import { toast } from '../store/toastStore'
import { Empty, Modal, Spinner } from '../components/ui'
import { FeedbackForm } from '../components/FeedbackForm'
import { PreviewPlayer, type PreviewQuality } from '../editor/PreviewPlayer'
import { TimelineCanvas } from '../editor/TimelineCanvas'
import { ExportForm, HistoryPanel, MediaLibrary, PropertiesPanel, RenderList } from '../editor/Panels'
import { AiPanel } from '../editor/AiPanel'
import { clipIndexAt } from '../editor/ops'
import type { SnapMode } from '../editor/snap'

const SAVE_LABEL: Record<SaveState, string> = {
  idle: '', dirty: 'Unsaved changes', saving: 'Saving…', saved: 'All changes saved', error: 'Save failed', conflict: 'Changed elsewhere', offline: 'Offline – retrying',
}

export function EditorPage() {
  const { projectId } = useParams()
  const { media, musicId, audio, scenes, refreshScenes, jobProgress, tracks } = useProject()
  const tl = useTimeline()
  const { doc, playhead, playing, selectedId, saveState, draft } = tl
  const [quality, setQuality] = useState<PreviewQuality>('auto')
  const [peaks, setPeaks] = useState<number[] | null>(null)
  const [presets, setPresets] = useState<Preset[]>([])
  const [preset, setPreset] = useState('balanced')
  const [keepLocked, setKeepLocked] = useState(true)
  const [keepEdited, setKeepEdited] = useState(true)
  const [regenJob, setRegenJob] = useState<string | null>(null)
  const [modal, setModal] = useState<null | 'export' | 'history' | 'feedback' | 'help' | 'ai'>(null)
  const [renders, setRenders] = useState<Render[]>([])
  const [previewQ, setPreviewQ] = useState(540)

  const videos = useMemo(() => media.filter(isEditClip), [media])
  const mediaById = useMemo(() => Object.fromEntries(media.map((m) => [m.id, m])), [media])
  const mediaIndex = useMemo(() => Object.fromEntries(videos.map((m, i) => [m.id, i])), [videos])
  const mediaNames = useMemo(() => Object.fromEntries(videos.map((m) => [m.id, m.filename])), [videos])
  // timeline time 0 = music offset (AI "trim song silence" starts the edit on the first sound)
  const offset = doc?.audio?.offset ?? 0
  const beats = useMemo(() => (audio?.result?.beats ?? []).map((b) => b - offset).filter((b) => b >= 0), [audio, offset])
  const downbeats = useMemo(() => (audio?.result?.downbeats ?? []).map((b) => b - offset).filter((b) => b >= 0), [audio, offset])
  const musicDuration = audio?.result?.duration ?? 0
  const shownPeaks = useMemo(() => {
    if (!peaks || !offset || !musicDuration) return peaks
    return peaks.slice(Math.floor((offset / musicDuration) * peaks.length))
  }, [peaks, offset, musicDuration])

  const loadRenders = useCallback(() => {
    if (projectId) api.renders(projectId).then((r) => setRenders(r.renders)).catch(() => undefined)
  }, [projectId])

  useEffect(() => {
    if (!projectId) return
    setTimelineErrorHandler((m) => toast.err(m))
    if (useTimeline.getState().projectId !== projectId || !useTimeline.getState().doc) void tl.load(projectId).catch((e) => toast.err(errMsg(e)))
    api.presets().then((r) => setPresets(r.presets)).catch(() => undefined)
    loadRenders()
    void refreshScenes()
  }, [projectId]) // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    tl.setMediaDurations(Object.fromEntries(videos.map((m) => [m.id, m.duration ?? 0])))
  }, [videos]) // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (musicId) api.waveform(musicId).then((w) => setPeaks(w.peaks)).catch(() => setPeaks(null))
  }, [musicId])

  useEffect(() => { if (doc?.preset && presets.some((p) => p.name === doc.preset)) setPreset(doc.preset) }, [doc?.preset, presets])

  // live updates: regeneration finished, renders progressed
  useEffect(() => events.on((ev) => {
    if (ev.project_id !== projectId) return
    if (ev.type === 'job' && ev.job_id === regenJob && ev.status && ev.status !== 'running' && ev.status !== 'queued') {
      setRegenJob(null)
      if (ev.status === 'succeeded') {
        void useTimeline.getState().load(projectId!)
        toast.ok('New beat-synced edit generated')
      }
    }
    if (ev.type === 'render' || (ev.type === 'job' && ev.kind?.startsWith('render') && ev.status !== 'running')) loadRenders()
    if (ev.type === 'render' && ev.status === 'done' && ev.saved_as) toast.ok(`Export finished and saved to result/${ev.saved_as}`)
    if (ev.type === 'timeline' && ev.reason === 'music') {
      void useTimeline.getState().load(projectId!)
      toast.info('The music was replaced – the edit now plays the new song. Regenerate to cut on its beats.')
    }
  }), [projectId, regenJob, loadRenders])

  // warn before leaving with unsaved changes
  useEffect(() => {
    const h = (e: BeforeUnloadEvent) => {
      if (['dirty', 'saving', 'offline'].includes(useTimeline.getState().saveState)) {
        void useTimeline.getState().save()
        e.preventDefault()
      }
    }
    window.addEventListener('beforeunload', h)
    return () => window.removeEventListener('beforeunload', h)
  }, [])

  // keyboard shortcuts
  useEffect(() => {
    const h = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement)?.tagName
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || modal) return
      const st = useTimeline.getState()
      const d = st.doc
      if (!d) return
      const clips = d.tracks[0].clips
      const sel = clips.find((c) => c.id === st.selectedId)
      const mod = e.ctrlKey || e.metaKey
      if (mod && e.key.toLowerCase() === 'z') { e.preventDefault(); if (e.shiftKey) st.redo(); else st.undo(); return }
      if (mod && e.key.toLowerCase() === 'y') { e.preventDefault(); st.redo(); return }
      if (mod && e.key.toLowerCase() === 'd') { e.preventDefault(); if (sel) st.apply({ type: 'duplicate', clip_id: sel.id }); return }
      if (mod && e.key.toLowerCase() === 's') { e.preventDefault(); void st.save({ autosave: false, label: 'Saved' }); return }
      if (mod) return
      const period = beats.length > 1 ? (beats[beats.length - 1] - beats[0]) / (beats.length - 1) : 0.5
      switch (e.key) {
        case ' ': case 'k': case 'K': e.preventDefault(); st.setPlaying(e.key === ' ' ? !st.playing : false); break
        case 'l': case 'L': st.setPlaying(true); break
        case 'j': case 'J': st.setPlaying(false); st.setPlayhead(st.playhead - period); break
        case 's': case 'S': {
          const i = clipIndexAt(clips, st.playhead)
          if (i >= 0) st.apply({ type: 'split', clip_id: clips[i].id, time: st.playhead })
          break
        }
        case 'Delete': case 'Backspace': if (sel) { e.preventDefault(); st.apply({ type: 'delete', clip_id: sel.id }); st.select(null) } break
        case 'ArrowLeft': e.preventDefault(); st.setPlayhead(st.playhead - (e.shiftKey ? 1 : 1 / d.fps)); break
        case 'ArrowRight': e.preventDefault(); st.setPlayhead(st.playhead + (e.shiftKey ? 1 : 1 / d.fps)); break
        case 'ArrowUp': { e.preventDefault(); const prev = [...clips].reverse().find((c) => c.start < st.playhead - 0.01); st.setPlayhead(prev ? prev.start : 0); break }
        case 'ArrowDown': { e.preventDefault(); const next = clips.find((c) => c.start > st.playhead + 0.01); if (next) st.setPlayhead(next.start); break }
        case 'Home': st.setPlayhead(0); break
        case 'End': st.setPlayhead(d.duration); break
        case '?': setModal('help'); break
      }
    }
    window.addEventListener('keydown', h)
    return () => window.removeEventListener('keydown', h)
  }, [beats, modal])

  async function regenerate() {
    if (!projectId) return
    try {
      await tl.save({ autosave: false, label: 'Before regenerate' })
      const p = useProject.getState().project
      const r = await api.generate(projectId, { preset, fps: doc?.fps ?? 30, preserve_locked: keepLocked, preserve_edited: keepEdited, ai: projectAi(p), edit: projectEdit(p) })
      setRegenJob(r.job.id)
      toast.info(`Regenerating (${preset})${keepLocked || keepEdited ? ' – keeping your locked/edited clips' : ''}…`)
    } catch (e) {
      toast.err(errMsg(e))
    }
  }

  async function renderPreview() {
    if (!projectId) return
    try {
      await tl.save({ autosave: false, label: 'Before preview render' })
      await api.createRender(projectId, { kind: 'preview', preview_quality: previewQ, fps: doc?.fps ?? 30, codec: 'h264', encoder: 'auto' })
      loadRenders()
      setModal('export')
    } catch (e) {
      toast.err(errMsg(e))
    }
  }

  if (!projectId) return null
  if (tl.loading) return <div className="p-6"><Spinner /></div>
  if (!doc) {
    return (
      <div className="mx-auto max-w-xl p-6">
        <Empty title="No edit yet">
          Generate the automatic alternatives and pick one to start editing.
          <div className="mt-3"><Link to="../compare" className="btn-primary">Go to auto edits</Link></div>
        </Empty>
      </div>
    )
  }

  const regenLive = regenJob ? jobProgress[regenJob] : undefined
  const activeRenders = renders.filter((r) => r.status === 'queued' || r.status === 'running').length

  return (
    <div className="flex h-full min-h-[640px] flex-col">
      {draft && (
        <div className="flex flex-wrap items-center gap-3 border-b border-amber-500/30 bg-amber-500/10 px-3 py-2 text-sm text-amber-100">
          Unsaved edits from {new Date(draft.ts).toLocaleTimeString()} were found in this browser.
          <button className="btn-primary btn-sm" onClick={tl.restoreDraft}>Restore them</button>
          <button className="btn-ghost btn-sm" onClick={tl.discardDraft}>Discard</button>
        </div>
      )}
      {saveState === 'conflict' && (
        <div className="flex items-center gap-3 border-b border-rose-500/30 bg-rose-500/10 px-3 py-2 text-sm text-rose-100">
          This timeline was changed in another tab or device. Your latest change is kept in this browser as a draft.
          <button className="btn-primary btn-sm" onClick={() => void tl.load(projectId)}>Reload latest</button>
        </div>
      )}

      <div className="grid min-h-0 flex-1 grid-cols-1 gap-px bg-ink-700 lg:grid-cols-[260px_minmax(0,1fr)_290px]">
        <aside className="hidden min-h-0 bg-ink-850 lg:block"><MediaLibrary media={media} scenes={scenes} mediaIndex={mediaIndex} /></aside>
        <section className="flex min-h-0 flex-col items-center justify-center gap-2 bg-ink-950 p-3">
          <div className="w-full max-w-4xl" style={{ maxHeight: '100%' }}>
            <PreviewPlayer doc={doc} musicId={musicId} time={playhead} playing={playing} onTime={tl.setPlayhead} onPlaying={tl.setPlaying} quality={quality}
              className="mx-auto max-h-[48vh]" tracks={tracks} />
          </div>
          <div className="flex w-full max-w-4xl flex-wrap items-center gap-2">
            <button className="btn-ghost btn-sm" onClick={() => tl.setPlayhead(0)} title="Start (Home)">⏮</button>
            <button className="btn-primary btn-sm w-20" onClick={() => tl.setPlaying(!playing)} title="Play/Pause (Space)">{playing ? '❚❚ Pause' : '▶ Play'}</button>
            <span className="font-mono text-xs text-slate-300">{fmtTime(playhead)} / {fmtTime(doc.duration)}</span>
            <span className="text-xs text-slate-500">{doc.tracks[0].clips.length} clips · {doc.canvas[0]}×{doc.canvas[1]} · {doc.fps} fps</span>
            <select className="input ml-auto w-28 py-1 text-xs" value={String(quality)} title="Preview quality"
              onChange={(e) => setQuality(e.target.value === 'auto' ? 'auto' : (Number(e.target.value) as 360 | 720))}>
              <option value="auto">Auto</option><option value="360">360p proxy</option><option value="720">720p proxy</option>
            </select>
          </div>
        </section>
        <aside className="min-h-0 bg-ink-850 lg:block"><PropertiesPanel mediaById={mediaById} /></aside>
      </div>

      {/* toolbar */}
      <div className="flex shrink-0 flex-wrap items-center gap-2 border-t border-ink-700 bg-ink-900 px-3 py-1.5">
        <button className="btn-ghost btn-sm" onClick={tl.undo} disabled={!tl.past.length} title="Undo (Ctrl+Z)">↶ Undo</button>
        <button className="btn-ghost btn-sm" onClick={tl.redo} disabled={!tl.future.length} title="Redo (Ctrl+Shift+Z)">↷ Redo</button>
        <span className="mx-1 h-5 w-px bg-ink-600" />
        <button className="btn-ghost btn-sm" disabled={!selectedId} onClick={() => {
          const i = clipIndexAt(doc.tracks[0].clips, playhead)
          if (i >= 0) tl.apply({ type: 'split', clip_id: doc.tracks[0].clips[i].id, time: playhead })
        }} title="Split at playhead (S)">✂ Split</button>
        <label className="flex items-center gap-1 text-xs text-slate-400">Snap
          <select className="input w-28 py-1 text-xs" value={tl.snap} onChange={(e) => tl.setSnap(e.target.value as SnapMode)}>
            <option value="beats">Beats</option><option value="downbeats">Downbeats</option><option value="edges">Clip edges</option><option value="off">Off</option>
          </select>
        </label>
        <button className="btn-ghost btn-sm" onClick={() => tl.setZoom(tl.zoom / 1.4)} title="Zoom out (Ctrl+wheel)">−</button>
        <button className="btn-ghost btn-sm" onClick={() => tl.setZoom(tl.zoom * 1.4)} title="Zoom in">+</button>
        <span className="mx-1 h-5 w-px bg-ink-600" />
        <select className="input w-36 py-1 text-xs" value={preset} onChange={(e) => setPreset(e.target.value)} title={presets.find((p) => p.name === preset)?.description}>
          {presets.map((p) => <option key={p.name} value={p.name}>{p.label}</option>)}
        </select>
        <label className="flex items-center gap-1 text-xs text-slate-400"><input type="checkbox" checked={keepLocked} onChange={(e) => setKeepLocked(e.target.checked)} />keep locked</label>
        <label className="flex items-center gap-1 text-xs text-slate-400"><input type="checkbox" checked={keepEdited} onChange={(e) => setKeepEdited(e.target.checked)} />keep edited</label>
        <button className="btn-ghost btn-sm" onClick={regenerate} disabled={!!regenJob}>
          {regenJob ? <><Spinner className="h-3 w-3" /> {Math.round((regenLive?.progress ?? 0) * 100)}%</> : '⟳ Regenerate'}
        </button>
        <button className="btn-ghost btn-sm text-accent-soft" onClick={() => setModal('ai')} title="AI editing, ranking, highlights, silence removal">✨ AI</button>
        <Link to="../compare" className="btn-ghost btn-sm">Alternatives</Link>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <span className={`text-xs ${saveState === 'saved' ? 'text-emerald-400' : saveState === 'error' || saveState === 'conflict' ? 'text-rose-300' : 'text-slate-400'}`}
            title={tl.saveError || ''}>{SAVE_LABEL[saveState]}{tl.versionNumber ? ` · v${tl.versionNumber}` : ''}</span>
          <button className="btn-ghost btn-sm" onClick={() => setModal('history')}>History</button>
          <button className="btn-ghost btn-sm" onClick={() => setModal('feedback')}>Feedback</button>
          <select className="input w-20 py-1 text-xs" value={previewQ} onChange={(e) => setPreviewQ(Number(e.target.value))} title="Preview render quality">
            <option value={360}>360p</option><option value={540}>540p</option><option value={720}>720p</option>
          </select>
          <button className="btn-ghost btn-sm" onClick={renderPreview}>Render preview</button>
          <button className="btn-primary btn-sm" onClick={() => { loadRenders(); setModal('export') }}>
            Export{activeRenders ? ` (${activeRenders})` : ''}
          </button>
          <button className="btn-ghost btn-sm" onClick={() => setModal('help')} title="Keyboard shortcuts">?</button>
        </div>
      </div>

      <div className="shrink-0 border-t border-ink-700 bg-ink-900 px-2 pb-1 pt-1">
        <TimelineCanvas doc={doc} beats={beats} downbeats={downbeats} peaks={shownPeaks} audioDuration={musicDuration ? musicDuration - offset : doc.duration}
          mediaIndex={mediaIndex} mediaNames={mediaNames} onSeek={(t) => tl.setPlayhead(t)} />
      </div>

      <div className="block border-t border-ink-700 bg-ink-850 lg:hidden"><MediaLibrary media={media} scenes={scenes} mediaIndex={mediaIndex} /></div>

      <Modal open={modal === 'export'} onClose={() => setModal(null)} title="Export & renders" wide>
        <div className="space-y-4">
          <ExportForm projectId={projectId} onStarted={loadRenders} />
          <div className="border-t border-ink-700 pt-3"><RenderList projectId={projectId} renders={renders} onChange={loadRenders} /></div>
        </div>
      </Modal>
      <Modal open={modal === 'ai'} onClose={() => setModal(null)} title="AI editing, video length & duplicates" wide>
        <AiPanel projectId={projectId} onRegenerate={() => { setModal(null); void regenerate() }} />
      </Modal>
      <Modal open={modal === 'history'} onClose={() => setModal(null)} title="Timeline history">
        <HistoryPanel projectId={projectId} onRestored={() => { void tl.load(projectId); setModal(null) }} />
      </Modal>
      <Modal open={modal === 'feedback'} onClose={() => setModal(null)} title="Rate this edit">
        <FeedbackForm projectId={projectId} onDone={() => setModal(null)} />
      </Modal>
      <Modal open={modal === 'help'} onClose={() => setModal(null)} title="Keyboard shortcuts">
        <div className="grid grid-cols-2 gap-x-6 gap-y-1 text-sm">
          {[['Space', 'Play / pause'], ['J / K / L', 'Back a beat / stop / play'], ['← →', 'Step one frame (Shift: 1 s)'], ['↑ ↓', 'Previous / next cut'],
            ['S', 'Split at playhead'], ['Delete', 'Delete selected clip'], ['Ctrl+D', 'Duplicate clip'], ['Ctrl+Z / Ctrl+Shift+Z', 'Undo / redo'],
            ['Ctrl+S', 'Save a version now'], ['Ctrl+wheel', 'Zoom timeline'], ['Drag clip', 'Reorder'], ['Drag clip edge', 'Trim (snaps to beats)'],
            ['Drag from library', 'Insert (edges) or replace (middle)']].map(([k, v]) => (
            <div key={k} className="contents"><span className="font-mono text-accent-soft">{k}</span><span className="text-slate-300">{v}</span></div>
          ))}
        </div>
      </Modal>
    </div>
  )
}
