import { useState } from 'react'
import { api } from '../services/api'
import type { Ratings } from '../services/types'
import { errMsg } from '../services/format'
import { toast } from '../store/toastStore'
import { Stars } from './ui'

const DIMS: { key: keyof Ratings; label: string }[] = [
  { key: 'auto_quality', label: 'Automatic editing quality' },
  { key: 'beat_sync', label: 'Beat synchronization' },
  { key: 'clip_selection', label: 'Clip selection' },
  { key: 'transitions', label: 'Transitions' },
  { key: 'overall', label: 'Overall result' },
]

export function FeedbackForm({ projectId, candidateId, timelineVersionId, onDone, compact }: {
  projectId: string; candidateId?: string | null; timelineVersionId?: string | null; onDone?: () => void; compact?: boolean
}) {
  const [r, setR] = useState<Ratings>({ auto_quality: 0, beat_sync: 0, clip_selection: 0, transitions: 0, overall: 0 })
  const [comment, setComment] = useState('')
  const [busy, setBusy] = useState(false)
  const [sent, setSent] = useState(false)
  const complete = DIMS.every((d) => r[d.key] > 0)

  async function submit() {
    setBusy(true)
    try {
      await api.sendFeedback(projectId, { ...r, comment, candidate_id: candidateId ?? null, timeline_version_id: timelineVersionId ?? null })
      setSent(true)
      toast.ok('Thanks – feedback saved')
      onDone?.()
    } catch (e) {
      toast.err(errMsg(e))
    } finally {
      setBusy(false)
    }
  }

  if (sent && compact) return <div className="rounded-md bg-emerald-500/10 p-3 text-sm text-emerald-300">Feedback recorded for this edit.</div>
  return (
    <div className="space-y-2">
      {DIMS.map((d) => (
        <Stars key={d.key} label={d.label} value={r[d.key]} onChange={(v) => setR({ ...r, [d.key]: v })} />
      ))}
      <textarea className="input min-h-[60px]" placeholder="What worked, what didn't? (optional)" value={comment} maxLength={4000}
        onChange={(e) => setComment(e.target.value)} />
      <div className="flex justify-end">
        <button className="btn-primary" disabled={!complete || busy} onClick={submit}>{busy ? 'Saving…' : 'Submit feedback'}</button>
      </div>
    </div>
  )
}
