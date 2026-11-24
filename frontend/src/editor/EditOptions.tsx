import { useEffect, useState } from 'react'
import { api } from '../services/api'
import type { DurationMode, EditOptions, EditPlan, PlanMessage, TimelineDoc } from '../services/types'
import { errMsg, fmtTime } from '../services/format'
import { projectEdit, useProject } from '../store/projectStore'
import { toast } from '../store/toastStore'
import { Spinner } from '../components/ui'

const MODES: [DurationMode, string, string][] = [
  ['audio', 'Use complete audio', 'The video lasts the whole song. Clips are selected, trimmed and arranged to cover it – and reused only if the footage runs out.'],
  ['videos', 'Use all videos', 'Every selected clip and photo appears. The video is as long as your footage; the song is cut on a beat (or looped if the footage is longer).'],
]

const DEDUPE_DESC = 'Compares clip content – colours, motion, scene timing and recording time, not file names – and shows repeated footage only once. Off: duplicates may be used and no clip is removed.'

/** Duration mode + duplicate detection inputs (controlled; used by the wizard and the panel below). */
export function EditModeFields({ value, onChange, compact = false }: { value: EditOptions; onChange: (v: EditOptions) => void; compact?: boolean }) {
  return (
    <div className="space-y-2">
      <div role="radiogroup" aria-label="Video duration" className="grid grid-cols-1 gap-2 sm:grid-cols-2">
        {MODES.map(([id, label, desc]) => (
          <label key={id} className={`flex cursor-pointer gap-2 rounded-md border p-2 ${value.duration_mode === id ? 'border-accent bg-accent/10' : 'border-ink-600 hover:border-ink-500'}`}>
            <input type="radio" name="duration_mode" className="mt-1" checked={value.duration_mode === id}
              onChange={() => onChange({ ...value, duration_mode: id })} />
            <span>
              <span className="block text-sm text-slate-100">{label}</span>
              {!compact && <span className="block text-[11px] text-slate-400">{desc}</span>}
            </span>
          </label>
        ))}
      </div>
      <label className="flex items-start gap-2 text-sm" title={DEDUPE_DESC}>
        <input type="checkbox" className="mt-1" checked={value.dedupe} onChange={(e) => onChange({ ...value, dedupe: e.target.checked })} />
        <span>
          <span className="text-slate-200">Detect duplicate videos</span>
          {!compact && <span className="block text-[11px] text-slate-500">{DEDUPE_DESC}</span>}
        </span>
      </label>
    </div>
  )
}

export function PlanMessages({ messages, className = '' }: { messages: PlanMessage[]; className?: string }) {
  if (!messages.length) return null
  return (
    <ul className={`space-y-1 ${className}`}>
      {messages.map((m, i) => (
        <li key={i} className={`rounded px-2 py-1 text-xs ${m.level === 'warn' ? 'bg-amber-500/10 text-amber-200' : 'bg-ink-900 text-slate-300'}`}>
          {m.level === 'warn' ? '⚠ ' : 'ℹ '}{m.text}
        </li>
      ))}
    </ul>
  )
}

function PlanStats({ plan }: { plan: EditPlan }) {
  const music = plan.music === 'looped' ? `looped ${plan.music_loops}×` : plan.music === 'trimmed' ? `cut by ${fmtTime(plan.music_cut_seconds)}` : 'complete'
  const items: [string, string][] = [
    ['Song', fmtTime(plan.music_seconds)],
    [plan.dedupe ? 'Unique footage' : 'Footage', fmtTime(plan.footage_seconds)],
    ['Video ≈', fmtTime(plan.edit_seconds)],
    ['Clips', `${plan.clips_used}/${plan.clips_total}${plan.photos ? ` (${plan.photos} photo${plan.photos > 1 ? 's' : ''})` : ''}`],
    ['Music', music],
  ]
  return (
    <dl className="flex flex-wrap gap-x-4 gap-y-1 text-xs">
      {items.map(([k, v]) => (
        <div key={k} className="flex gap-1"><dt className="text-slate-500">{k}</dt><dd className="font-mono text-slate-200">{v}</dd></div>
      ))}
    </dl>
  )
}

/**
 * Edit length & duplicate options saved with the project, plus a live estimate of how the
 * choice covers the music (warns before generating when footage would have to be reused).
 */
export function EditOptionsPanel({ compact = false }: { compact?: boolean }) {
  const { project, refreshProject, media } = useProject()
  const [opts, setOpts] = useState<EditOptions>(projectEdit(project))
  const [plan, setPlan] = useState<EditPlan | null>(null)
  const [notReady, setNotReady] = useState('')
  const [loading, setLoading] = useState(false)
  useEffect(() => setOpts(projectEdit(project)), [project])

  const pid = project?.id
  const analyzed = media.filter((m) => m.status === 'analyzed').length
  useEffect(() => {
    if (!pid) return
    let live = true
    setLoading(true)
    const t = window.setTimeout(() => {
      api.editPlan(pid, opts)
        .then((r) => { if (!live) return; setPlan(r.plan); setNotReady(r.ready ? '' : r.message) })
        .catch((e) => live && setNotReady(errMsg(e)))
        .finally(() => live && setLoading(false))
    }, 150)
    return () => { live = false; window.clearTimeout(t) }
  }, [pid, opts.duration_mode, opts.dedupe, analyzed]) // eslint-disable-line react-hooks/exhaustive-deps

  async function update(next: EditOptions) {
    setOpts(next)
    if (!pid) return
    try {
      await api.updateProject(pid, { settings: { edit: next } })
      void refreshProject()
    } catch (e) {
      toast.err(errMsg(e))
    }
  }

  return (
    <div className="space-y-2">
      <EditModeFields value={opts} onChange={(v) => void update(v)} compact={compact} />
      <div className="space-y-1.5 rounded-md border border-ink-700 p-2">
        <div className="flex items-center gap-2 text-[11px] uppercase tracking-wide text-slate-500">Before generating {loading && <Spinner />}</div>
        {notReady ? <div className="text-xs text-slate-400">{notReady}</div> : plan ? (
          <>
            <PlanStats plan={plan} />
            <PlanMessages messages={plan.messages} />
          </>
        ) : null}
      </div>
    </div>
  )
}

/** What a generated edit did with the music / footage / duplicates (candidate cards, editor). */
export function CoverageNote({ doc, className = '' }: { doc: TimelineDoc; className?: string }) {
  const e = doc.edit
  if (!e) return null
  const c = e.coverage
  const bits = [
    e.duration_mode === 'videos' ? 'All videos' : 'Complete audio',
    c.music === 'looped' ? `music looped ${c.music_loops}×` : c.music === 'trimmed' ? `music cut at ${fmtTime(c.edit_seconds)}` : null,
    (c.reused_seconds ?? 0) >= 0.5 ? `${(c.reused_seconds ?? 0).toFixed(1)}s footage reused` : null,
    e.dedupe ? `duplicates: ${c.duplicates?.clips.length ?? 0} clip(s) skipped` : 'duplicates allowed',
  ].filter(Boolean)
  const warn = e.messages.filter((m) => m.level === 'warn')
  return (
    <div className={`space-y-1 ${className}`} title={e.messages.map((m) => m.text).join('\n')}>
      <div className="text-[11px] text-slate-500">{bits.join(' · ')}</div>
      <PlanMessages messages={warn} />
    </div>
  )
}
