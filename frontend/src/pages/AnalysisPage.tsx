import { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api, urls } from '../services/api'
import { errMsg, fmtTime } from '../services/format'
import { useProject } from '../store/projectStore'
import { toast } from '../store/toastStore'
import { BeatWaveform, EnergyGraph } from '../components/AudioViews'
import { Empty, ProgressBar, Spinner, StatusBadge } from '../components/ui'

export function AnalysisPage() {
  const { projectId } = useParams()
  const { media, audio, musicId, scenes, refreshScenes, refreshAudio } = useProject()
  const [peaks, setPeaks] = useState<number[] | null>(null)
  const [bpmInput, setBpmInput] = useState('')
  const [open, setOpen] = useState<string | null>(null)
  const music = media.find((m) => m.kind === 'audio')
  const videos = media.filter((m) => m.kind === 'video')
  const res = audio?.status === 'done' ? audio.result : null

  useEffect(() => { void refreshScenes() }, [media.length]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (musicId && music?.has_waveform) api.waveform(musicId).then((w) => setPeaks(w.peaks)).catch(() => setPeaks(null))
  }, [musicId, music?.has_waveform, audio?.id])
  useEffect(() => { if (res) setBpmInput(res.bpm.toFixed(1)) }, [res])

  async function setBpm(v: number | null) {
    if (!projectId) return
    try {
      await api.correctBpm(projectId, v)
      toast.info(v ? `Re-tracking beats at ${v} BPM…` : 'Re-detecting tempo automatically…')
      void refreshAudio()
    } catch (e) {
      toast.err(errMsg(e))
    }
  }

  async function reanalyze() {
    if (!projectId) return
    try {
      const r = await api.analyze(projectId, false)
      toast.info(r.queued ? `Queued ${r.queued} analysis job(s)` : 'Everything is already analyzed')
    } catch (e) {
      toast.err(errMsg(e))
    }
  }

  const doneCount = videos.filter((v) => v.analysis?.status === 'done').length

  return (
    <div className="mx-auto max-w-6xl space-y-5 p-4 sm:p-6">
      <section className="panel space-y-3 p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-base font-semibold text-white">Music</h2>
            <div className="text-xs text-slate-400">{music ? music.filename : 'No music uploaded'}</div>
          </div>
          {res && (
            <div className="flex flex-wrap items-center gap-2">
              <div className="rounded-md bg-ink-900 px-3 py-1.5 text-center">
                <div className="text-xl font-semibold text-beat">{res.bpm.toFixed(1)}</div>
                <div className="text-[10px] uppercase tracking-wider text-slate-500">BPM {res.bpm_override ? '(manual)' : `· ${Math.round(res.bpm_confidence * 100)}% conf.`}</div>
              </div>
              <div className="text-xs text-slate-400">{res.beats.length} beats · {res.downbeats.length} bars · {res.sections.length} sections · {fmtTime(res.duration)}</div>
            </div>
          )}
        </div>
        {!music ? <Empty title="Upload a music track first" /> : audio?.status !== 'done' ? (
          <div className="flex items-center gap-2 text-sm text-slate-300">
            {audio?.status === 'failed' ? <span className="text-rose-300">Analysis failed: {audio.error}</span> : <><Spinner /> Analyzing tempo, beats, energy and sections…</>}
          </div>
        ) : (
          <>
            {peaks && musicId ? <BeatWaveform audioUrl={urls.audio(musicId)} peaks={peaks} analysis={res!} /> : <Spinner />}
            <div>
              <div className="label mb-1">Energy & sections</div>
              <EnergyGraph analysis={res!} />
            </div>
            <div className="flex flex-wrap items-end gap-2">
              <label className="block">
                <span className="label">Correct BPM</span>
                <input className="input mt-1 w-28 font-mono" type="number" min={40} max={240} step={0.1} value={bpmInput} onChange={(e) => setBpmInput(e.target.value)} />
              </label>
              <button className="btn-primary" onClick={() => setBpm(Number(bpmInput))} disabled={!(Number(bpmInput) >= 40 && Number(bpmInput) <= 240)}>Apply</button>
              <button className="btn-ghost" onClick={() => setBpm(Math.round(res!.bpm / 2 * 10) / 10)} disabled={res!.bpm / 2 < 40}>½ tempo</button>
              <button className="btn-ghost" onClick={() => setBpm(Math.round(res!.bpm * 2 * 10) / 10)} disabled={res!.bpm * 2 > 240}>2× tempo</button>
              {res!.bpm_override && <button className="btn-ghost" onClick={() => setBpm(null)}>Back to auto-detect</button>}
              <span className="text-xs text-slate-500">Use this if the beat markers are off (e.g. detected at half/double speed).</span>
            </div>
          </>
        )}
      </section>

      <section className="panel p-4">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-base font-semibold text-white">Video clips</h2>
            <div className="text-xs text-slate-400">{doneCount}/{videos.length} analyzed · scenes, motion, sharpness and exposure</div>
          </div>
          <div className="flex gap-2">
            <button className="btn-ghost" onClick={reanalyze}>Analyze missing</button>
            <Link to="../compare" className={`btn-primary ${doneCount && res ? '' : 'pointer-events-none opacity-40'}`}>Generate edits →</Link>
          </div>
        </div>
        {videos.length === 0 ? <Empty title="No clips uploaded" /> : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[720px] text-left text-xs">
              <thead className="text-slate-400">
                <tr className="border-b border-ink-700">
                  <th className="py-2 pr-2">Clip</th><th>Duration</th><th>Resolution</th><th>FPS</th><th>Scenes</th><th className="w-32">Motion</th>
                  <th className="w-32">Quality</th><th>Flags</th><th>Status</th>
                </tr>
              </thead>
              <tbody>
                {videos.map((m) => {
                  const s = m.analysis?.summary
                  return [
                    <tr key={m.id} className="cursor-pointer border-b border-ink-800 hover:bg-ink-800/50" onClick={() => setOpen(open === m.id ? null : m.id)}>
                      <td className="py-1.5 pr-2">
                        <div className="flex items-center gap-2">
                          {m.has_thumb && <img src={urls.thumb(m.id)} className="h-8 w-12 rounded object-cover" alt="" loading="lazy" />}
                          <span className="max-w-[12rem] truncate text-slate-200">{m.filename}</span>
                        </div>
                      </td>
                      <td>{fmtTime(m.duration)}</td>
                      <td>{m.width}×{m.height}{m.rotation ? ` ↻${m.rotation}°` : ''}</td>
                      <td>{m.fps ? Math.round(m.fps) : '–'}</td>
                      <td>{s?.scene_count ?? '–'}</td>
                      <td>{s ? <ProgressBar value={Math.min(1, s.motion_mean / 0.4)} tone="amber" /> : '–'}</td>
                      <td>{s ? <ProgressBar value={s.quality_mean} tone="green" /> : '–'}</td>
                      <td className="text-slate-400">{s ? Object.entries(s.flags).filter(([, n]) => n > 0).map(([k, n]) => `${n} ${k}`).join(', ') || '—' : '–'}</td>
                      <td><StatusBadge status={m.analysis?.status === 'done' ? 'analyzed' : m.status} /></td>
                    </tr>,
                    open === m.id ? (
                      <tr key={`${m.id}-scenes`}><td colSpan={9} className="bg-ink-900 p-2">
                        <div className="flex gap-2 overflow-x-auto">
                          {(scenes[m.id] || []).map((sc) => (
                            <div key={sc.index} className="w-40 shrink-0 rounded bg-black/40 p-1">
                              {sc.thumb && <img src={urls.sceneThumb(m.id, sc.index)} className="aspect-video w-full rounded object-cover" alt="" loading="lazy" />}
                              <div className="mt-1 text-[11px] text-slate-300">Scene {sc.index + 1}: {fmtTime(sc.start)}–{fmtTime(sc.end)}</div>
                              <div className="text-[10px] text-slate-500">motion {(sc.motion_mean * 100).toFixed(1)} · sharp {Math.round(sc.sharpness)} · q {Math.round(sc.quality * 100)}%</div>
                              <div className="text-[10px] text-amber-300">{[sc.flags.blurry && 'blurry', sc.flags.dark && 'dark', sc.flags.shaky && 'shaky'].filter(Boolean).join(' · ')}</div>
                            </div>
                          ))}
                          {!(scenes[m.id] || []).length && <span className="text-slate-500">No scenes yet.</span>}
                        </div>
                      </td></tr>
                    ) : null,
                  ]
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  )
}
