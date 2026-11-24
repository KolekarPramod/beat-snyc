import { useCallback, useEffect, useMemo, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { api, urls } from '../services/api'
import type { Candidate, Job, Render } from '../services/types'
import { isEditClip } from '../services/types'
import { errMsg, fmtTime, pct, VARIANT_LABEL } from '../services/format'
import { events } from '../services/ws'
import { projectAi, projectEdit, useProject } from '../store/projectStore'
import { useTimeline } from '../store/timelineStore'
import { toast } from '../store/toastStore'
import { MiniTimeline } from '../components/AudioViews'
import { FeedbackForm } from '../components/FeedbackForm'
import { Empty, ProgressBar, Spinner } from '../components/ui'
import { PreviewPlayer, type PreviewQuality } from '../editor/PreviewPlayer'
import { AiSwitches } from '../editor/AiPanel'
import { CoverageNote, EditOptionsPanel } from '../editor/EditOptions'

const DESCRIPTIONS: Record<string, string> = {
  cinematic: 'Long smooth shots, crossfades on phrase changes, calmer footage.',
  balanced: 'Cuts every 2–4 beats following the music energy.',
  energetic: 'Fast cuts on the beat, action shots on strong beats, flashes on drops.',
}

export function ComparePage() {
  const { projectId } = useParams()
  const nav = useNavigate()
  const { media, musicId, jobProgress, tracks, project } = useProject()
  const [cands, setCands] = useState<Candidate[]>([])
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [pending, setPending] = useState<Job | null>(null)
  const [active, setActive] = useState<string | null>(null)
  const [time, setTime] = useState(0)
  const [playing, setPlaying] = useState(false)
  const [quality, setQuality] = useState<PreviewQuality>('auto')
  const [renders, setRenders] = useState<Record<string, Render>>({})
  const [preserve, setPreserve] = useState(true)
  const [loading, setLoading] = useState(true)
  const mediaIndex = useMemo(() => Object.fromEntries(media.filter(isEditClip).map((m, i) => [m.id, i])), [media])

  const load = useCallback(async () => {
    if (!projectId) return
    const r = await api.candidates(projectId)
    setCands(r.candidates)
    setSelectedId(r.selected_candidate_id)
    setPending(r.pending_job)
    setLoading(false)
    if (!active && r.candidates.length) setActive(r.candidates[1]?.id ?? r.candidates[0].id)
    const rr = await api.renders(projectId)
    const map: Record<string, Render> = {}
    for (const x of rr.renders) if (x.candidate_id && !map[x.candidate_id]) map[x.candidate_id] = x
    setRenders(map)
  }, [projectId, active])

  useEffect(() => { void load().catch((e) => toast.err(errMsg(e))) }, [projectId]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => events.on((ev) => {
    if (ev.project_id !== projectId) return
    if (ev.type === 'candidates' || (ev.type === 'job' && ev.kind === 'editor.candidates' && ev.status !== 'running')) void load()
    if (ev.type === 'render' || (ev.type === 'job' && ev.kind === 'render.preview' && ev.status !== 'running')) void load()
  }), [projectId, load])

  async function generate() {
    if (!projectId) return
    try {
      const fps = Number((project?.settings as { fps?: number } | undefined)?.fps) || 30
      const p = useProject.getState().project
      const r = await api.generateCandidates(projectId, { fps, preserve_locked: preserve, preserve_edited: preserve, ai: projectAi(p), edit: projectEdit(p) })
      setPending(r.job)
      toast.info('Generating three alternative edits…')
    } catch (e) {
      toast.err(errMsg(e))
    }
  }

  async function choose(c: Candidate) {
    try {
      const r = await api.selectCandidate(c.id)
      useTimeline.getState().replaceFromServer(r.version.document!, r.revision, r.version.number)
      toast.ok(`${VARIANT_LABEL[c.variant]} edit selected`)
      nav('../editor')
    } catch (e) {
      toast.err(errMsg(e))
    }
  }

  async function renderPreview(c: Candidate) {
    try {
      const r = await api.candidatePreview(c.id, 360)
      setRenders({ ...renders, [c.id]: r.render })
    } catch (e) {
      toast.err(errMsg(e))
    }
  }

  const pendingLive = pending ? jobProgress[pending.id] : undefined
  const best = (key: 'sync_score' | 'source_coverage') => Math.max(...cands.map((c) => c.metrics[key] ?? 0))

  return (
    <div className="mx-auto max-w-7xl space-y-4 p-4 sm:p-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold text-white">Compare automatic edits</h1>
          <p className="text-sm text-slate-400">Three alternatives from the same analysis. Preview them, rate them, then pick one to refine in the editor.</p>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <label className="flex items-center gap-1.5 text-xs text-slate-300">
            <input type="checkbox" checked={preserve} onChange={(e) => setPreserve(e.target.checked)} /> keep locked & edited clips
          </label>
          <select className="input w-28" value={String(quality)} onChange={(e) => setQuality(e.target.value === 'auto' ? 'auto' : (Number(e.target.value) as 360 | 720))}>
            <option value="auto">Auto quality</option><option value="360">360p</option><option value="720">720p</option>
          </select>
          <button className="btn-primary" onClick={generate} disabled={!!pending}>{cands.length ? 'Regenerate alternatives' : 'Generate alternatives'}</button>
        </div>
      </div>

      <section className="panel space-y-2 p-3">
        <div className="text-sm text-slate-200">🎬 Video length & duplicates <span className="text-xs text-slate-500">– saved with the project, used for every generated edit</span></div>
        <EditOptionsPanel />
      </section>

      <details className="panel p-3">
        <summary className="cursor-pointer text-sm text-slate-200">✨ AI editing options <span className="text-xs text-slate-500">– scene selection, highlights, ranking, beat intensity, silence removal</span></summary>
        <div className="mt-3"><AiSwitches compact /></div>
      </details>

      {pending && (
        <div className="panel space-y-1 p-3">
          <div className="flex items-center gap-2 text-sm text-slate-200"><Spinner /> {pendingLive?.message || 'Queued…'}</div>
          <ProgressBar value={pendingLive?.progress ?? 0} />
        </div>
      )}

      {loading ? <Spinner /> : cands.length === 0 && !pending ? (
        <Empty title="No alternatives yet">Once all clips and the music are analyzed, generate Cinematic, Balanced and Energetic edits.</Empty>
      ) : (
        <div className="grid gap-4 lg:grid-cols-3">
          {cands.map((c) => {
            const m = c.metrics
            const isActive = active === c.id
            const rnd = renders[c.id]
            const rLive = rnd?.job_id ? jobProgress[rnd.job_id] : undefined
            return (
              <div key={c.id} className={`panel flex flex-col overflow-hidden ${isActive ? 'ring-2 ring-accent' : ''}`}>
                <div className="flex items-center justify-between border-b border-ink-700 px-3 py-2">
                  <div>
                    <div className="font-semibold text-white">{VARIANT_LABEL[c.variant]} {selectedId === c.id && <span className="chip ml-1 bg-accent/20 text-accent-soft">in editor</span>}</div>
                    <div className="text-xs text-slate-400">{DESCRIPTIONS[c.variant]}</div>
                  </div>
                </div>
                <div className="space-y-3 p-3">
                  {isActive ? (
                    <PreviewPlayer doc={c.document} musicId={musicId} time={time} playing={playing} onTime={setTime} onPlaying={setPlaying} quality={quality} tracks={tracks} />
                  ) : (
                    <button className="flex w-full items-center justify-center rounded-md bg-black text-sm text-slate-300 hover:text-white"
                      style={{ aspectRatio: `${c.document.canvas[0]} / ${c.document.canvas[1]}`, maxHeight: '50vh' }}
                      onClick={() => { setPlaying(false); setTime(0); setActive(c.id) }}>▶ Preview this edit</button>
                  )}
                  {isActive && (
                    <div className="flex items-center gap-2">
                      <button className="btn-ghost btn-sm" onClick={() => setPlaying(!playing)}>{playing ? '❚❚ Pause' : '▶ Play'}</button>
                      <input type="range" className="flex-1" min={0} max={c.document.duration} step={0.01} value={time}
                        onChange={(e) => setTime(Number(e.target.value))} aria-label="Seek" />
                    </div>
                  )}
                  <MiniTimeline clips={c.document.tracks[0].clips} duration={c.document.duration} mediaIndex={mediaIndex} playhead={isActive ? time : undefined} />
                  <dl className="grid grid-cols-3 gap-2 text-center">
                    {[
                      ['Cuts', String(m.cuts)], ['Avg shot', `${m.avg_shot.toFixed(2)}s`], ['On beat', pct(m.sync_score), m.sync_score === best('sync_score')],
                      ['Clips used', `${m.unique_sources}`, m.source_coverage === best('source_coverage')], ['Reused bits', String(m.repeated_segments)],
                      ['Motion ↔ energy', m.motion_energy_corr == null ? '–' : m.motion_energy_corr.toFixed(2)],
                    ].map(([k, v, hi]) => (
                      <div key={String(k)} className="rounded bg-ink-900 px-1 py-1.5">
                        <dt className="text-[10px] uppercase tracking-wide text-slate-500">{k}</dt>
                        <dd className={`text-sm font-semibold ${hi ? 'text-emerald-300' : 'text-slate-100'}`}>{v}</dd>
                      </div>
                    ))}
                  </dl>
                  <div className="text-[11px] text-slate-500">{m.transitions} transitions · shots {m.min_shot.toFixed(2)}–{m.max_shot.toFixed(2)}s · {fmtTime(m.duration)}
                    {m.highlights_used !== undefined && ` · ★ ${m.highlights_used} highlights · ${m.silent_seconds?.toFixed(1)}s silent audio`}
                    {c.document.ai?.scene_selection && ` · ${c.document.ai.scene_selection.scenes_kept}/${c.document.ai.scene_selection.scenes_total} scenes`}</div>
                  <CoverageNote doc={c.document} />

                  <div className="rounded-md bg-ink-900 p-2">
                    {!rnd ? (
                      <button className="btn-ghost btn-sm w-full" onClick={() => renderPreview(c)}>Render exact low-res preview (360p)</button>
                    ) : rnd.status === 'done' ? (
                      <video src={urls.renderFile(rnd.id)} controls className="w-full rounded" preload="metadata" />
                    ) : rnd.status === 'failed' ? (
                      <div className="text-xs text-rose-300">Preview failed: {rnd.error} <button className="underline" onClick={() => renderPreview(c)}>retry</button></div>
                    ) : (
                      <div className="space-y-1"><div className="text-xs text-slate-400">{rLive?.message || 'Rendering preview…'}</div><ProgressBar value={rLive?.progress ?? rnd.progress} /></div>
                    )}
                  </div>

                  <button className="btn-primary w-full" onClick={() => choose(c)}>Use this edit →</button>
                  <details className="rounded-md bg-ink-900 p-2">
                    <summary className="cursor-pointer text-xs text-slate-300">Rate this edit</summary>
                    <div className="mt-2">{projectId && <FeedbackForm projectId={projectId} candidateId={c.id} compact />}</div>
                  </details>
                </div>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
