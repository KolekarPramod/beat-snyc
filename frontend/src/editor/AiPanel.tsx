import { useCallback, useEffect, useState } from 'react'
import { api, urls } from '../services/api'
import type { AiOptions, Insights } from '../services/types'
import { errMsg, fmtTime } from '../services/format'
import { projectAi, useProject } from '../store/projectStore'
import { useTimeline } from '../store/timelineStore'
import { toast } from '../store/toastStore'
import { Spinner } from '../components/ui'
import { CoverageNote, EditOptionsPanel } from './EditOptions'

const SWITCHES: [keyof AiOptions, string, string][] = [
  ['scene_selection', 'Scene selection', 'Keep only the best-ranked scenes (and never the ones you switch off below)'],
  ['highlights', 'Highlight detection', 'Land action peaks right after drops and strong beats'],
  ['ranking', 'Smart clip ranking', 'Favour clips with sharp, well-exposed footage, subjects and highlights'],
  ['intensity', 'Beat-intensity matching', 'Match shot intensity to each beat’s intensity'],
  ['remove_silence', 'Silence removal', 'Avoid dead-air moments of clip audio'],
  ['trim_music_silence', 'Trim song silence', 'Start the edit on the first sound of the song'],
]

function Bar({ value, tone = 'bg-accent' }: { value: number; tone?: string }) {
  return <div className="h-1.5 w-16 overflow-hidden rounded bg-ink-700"><div className={`h-full ${tone}`} style={{ width: `${Math.round(Math.max(0, Math.min(1, value)) * 100)}%` }} /></div>
}

/** AI switches (saved per project) – shared by the editor and the alternatives page. */
export function AiSwitches({ compact = false }: { compact?: boolean }) {
  const { project, refreshProject } = useProject()
  const [opts, setOpts] = useState<AiOptions>(projectAi(project))
  useEffect(() => setOpts(projectAi(project)), [project])

  async function update(next: AiOptions) {
    setOpts(next)
    if (!project) return
    try {
      await api.updateProject(project.id, { settings: { ai: next } })
      void refreshProject()
    } catch (e) {
      toast.err(errMsg(e))
    }
  }

  return (
    <div className={compact ? 'flex flex-wrap gap-x-4 gap-y-1' : 'space-y-2'}>
      {SWITCHES.map(([k, label, desc]) => (
        <label key={k} className="flex items-start gap-2 text-sm" title={desc}>
          <input type="checkbox" className="mt-1" checked={!!opts[k]} onChange={(e) => void update({ ...opts, [k]: e.target.checked })} />
          <span>
            <span className="text-slate-200">{label}</span>
            {!compact && <span className="block text-[11px] text-slate-500">{desc}</span>}
          </span>
        </label>
      ))}
      {opts.scene_selection && (
        <label className={`flex items-center gap-2 text-xs text-slate-400 ${compact ? '' : 'pl-6'}`}>
          Keep best
          <input type="range" min={0.3} max={1} step={0.05} value={opts.scene_keep ?? 0.75}
            onChange={(e) => setOpts({ ...opts, scene_keep: Number(e.target.value) })}
            onMouseUp={() => void update(opts)} onTouchEnd={() => void update(opts)} onKeyUp={() => void update(opts)} />
          <span className="w-10 font-mono">{Math.round((opts.scene_keep ?? 0.75) * 100)}%</span>
        </label>
      )}
    </div>
  )
}

/** Ranked clips, highlights, silence, subject coverage + scene exclusion + timeline actions. */
export function AiPanel({ projectId, onRegenerate }: { projectId: string; onRegenerate?: () => void }) {
  const { refreshProject } = useProject()
  const [data, setData] = useState<Insights | null>(null)
  const [excluded, setExcluded] = useState<Set<string>>(new Set())
  const [open, setOpen] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const tl = useTimeline()

  const load = useCallback(() => {
    api.insights(projectId).then((r) => { setData(r.insights); setExcluded(new Set(r.settings.excluded_scenes)) })
      .catch((e) => toast.err(errMsg(e)))
  }, [projectId])
  useEffect(() => { load() }, [load])

  async function toggleScene(key: string) {
    const next = new Set(excluded)
    if (next.has(key)) next.delete(key)
    else next.add(key)
    setExcluded(next)
    try {
      await api.updateProject(projectId, { settings: { excluded_scenes: [...next] } })
      void refreshProject()
    } catch (e) {
      toast.err(errMsg(e))
    }
  }

  async function removeSilence() {
    setBusy(true)
    try {
      await tl.save({ autosave: false, label: 'Before silence removal' })
      const r = await api.removeSilence(projectId, useTimeline.getState().revision)
      if (r.changed && r.version.document) {
        tl.replaceFromServer(r.version.document, r.revision, r.version.number)
        toast.ok(`Moved ${r.changed} clip(s) off silent audio – cuts stay on the beat`)
      } else toast.info('No clips use silent audio')
    } catch (e) {
      toast.err(errMsg(e))
    } finally {
      setBusy(false)
    }
  }

  async function reanalyze() {
    try {
      const r = await api.analyze(projectId, true)
      toast.info(`Re-analyzing ${r.queued} file(s) for subject tracking and clip audio…`)
    } catch (e) {
      toast.err(errMsg(e))
    }
  }

  return (
    <div className="space-y-4">
      <section className="space-y-2">
        <div className="label">Video length & duplicates for the next generation</div>
        <EditOptionsPanel />
      </section>

      <section className="space-y-2 border-t border-ink-700 pt-3">
        <div className="label">AI editing for the next generation</div>
        <AiSwitches />
        {onRegenerate && <button className="btn-primary btn-sm" onClick={onRegenerate}>⟳ Regenerate with these settings</button>}
      </section>

      {tl.doc && (
        <section className="space-y-2 border-t border-ink-700 pt-3">
          <div className="label">Apply to the current edit</div>
          <div className="flex flex-wrap gap-2">
            <button className="btn-ghost btn-sm" disabled={busy} onClick={removeSilence}>🔇 Remove silent moments</button>
          </div>
          <CoverageNote doc={tl.doc} />
          {tl.doc.ai?.music_trim && <div className="text-xs text-slate-400">Song silence trimmed: {tl.doc.ai.music_trim.lead.toFixed(2)}s at the start, {tl.doc.ai.music_trim.trail.toFixed(2)}s at the end.</div>}
          {tl.doc.metrics?.highlights_used !== undefined && (
            <div className="text-xs text-slate-400">This edit uses {tl.doc.metrics.highlights_used} highlight(s); {tl.doc.metrics.silent_seconds?.toFixed(1)}s of silent clip audio.</div>
          )}
        </section>
      )}

      <section className="space-y-2 border-t border-ink-700 pt-3">
        <div className="flex items-center justify-between">
          <div className="label">Smart clip ranking</div>
          <button className="text-xs text-slate-400 hover:text-white" onClick={load}>Refresh</button>
        </div>
        {!data ? <Spinner /> : (
          <>
            {data.needs_reanalysis > 0 && (
              <div className="flex flex-wrap items-center gap-2 rounded bg-amber-500/10 p-2 text-xs text-amber-200">
                {data.needs_reanalysis} clip(s) were analyzed before subject tracking existed – they use centered framing.
                <button className="btn-ghost btn-sm" onClick={reanalyze}>Re-analyze</button>
              </div>
            )}
            {data.music && (data.music.lead_silence > 0 || data.music.trail_silence > 0) && (
              <div className="text-xs text-slate-400">Song: {data.music.lead_silence.toFixed(1)}s silence at the start, {data.music.trail_silence.toFixed(1)}s at the end · {data.music.intense_beats.length} peak-intensity beats</div>
            )}
            <div className="max-h-[45vh] space-y-1 overflow-y-auto pr-1">
              {data.clips.map((c) => (
                <div key={c.media_id} className="rounded border border-ink-700 bg-ink-900">
                  <button className="flex w-full items-center gap-2 p-1.5 text-left" onClick={() => setOpen(open === c.media_id ? null : c.media_id)}>
                    <span className="w-6 text-right font-mono text-xs text-slate-400">#{c.rank}</span>
                    <img src={urls.thumb(c.media_id)} className="h-8 w-12 rounded object-cover" alt="" loading="lazy" />
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-xs text-slate-200">{c.filename}</span>
                      <span className="flex flex-wrap gap-1 text-[10px] text-slate-500">
                        {c.highlights.length > 0 && <span className="text-amber-300">★ {c.highlights.length} highlight{c.highlights.length > 1 ? 's' : ''}</span>}
                        {(c.face_ratio ?? 0) > 0.2 && <span className="text-cyan-300">faces</span>}
                        {c.silent_ratio !== null && c.silent_ratio > 0.05 && <span>{Math.round(c.silent_ratio * 100)}% silent</span>}
                        {!c.has_subject_track && <span>no tracking</span>}
                      </span>
                    </span>
                    <Bar value={c.score} />
                  </button>
                  {open === c.media_id && (
                    <div className="grid grid-cols-3 gap-1 border-t border-ink-700 p-1.5">
                      {c.scenes.map((s) => {
                        const key = `${c.media_id}:${s.index}`
                        const off = excluded.has(key)
                        return (
                          <button key={s.index} onClick={() => void toggleScene(key)} title={off ? 'Excluded – click to include' : 'Click to exclude this scene'}
                            className={`overflow-hidden rounded border text-left ${off ? 'border-rose-500/60 opacity-40' : 'border-transparent'}`}>
                            <img src={urls.sceneThumb(c.media_id, s.index)} className="aspect-video w-full bg-black object-cover" alt="" loading="lazy" />
                            <span className="flex justify-between px-0.5 text-[10px] text-slate-400">
                              <span>{fmtTime(s.start)}</span>
                              <span>{off ? 'off' : `${Math.round(s.score * 100)}${s.highlight > 0.5 ? ' ★' : ''}`}</span>
                            </span>
                          </button>
                        )
                      })}
                    </div>
                  )}
                </div>
              ))}
              {!data.clips.length && <div className="text-xs text-slate-500">No analyzed clips yet.</div>}
            </div>
            <div className="text-[11px] text-slate-500">Excluded scenes are never used by the generator · {excluded.size} excluded.</div>
          </>
        )}
      </section>
    </div>
  )
}
