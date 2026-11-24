import { useEffect, useState } from 'react'
import { api } from '../services/api'
import { errMsg } from '../services/format'
import { activeJobs, useProject } from '../store/projectStore'
import { toast } from '../store/toastStore'
import { ProgressBar } from './ui'

let infoCache: { available: boolean; max_minutes: number } | null = null

/** "Import the song from YouTube": the server downloads the audio with yt-dlp and makes it the project's music. */
export function YouTubeImport({ projectId, compact = false }: { projectId: string; compact?: boolean }) {
  const state = useProject()
  const job = activeJobs(state).find((j) => j.kind === 'music.youtube')
  const [info, setInfo] = useState(infoCache)
  const [url, setUrl] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    if (!infoCache) api.youtubeInfo().then((r) => { infoCache = r; setInfo(r) }).catch(() => undefined)
  }, [])

  if (!info?.available) return null

  async function submit() {
    if (!url.trim()) return
    setBusy(true)
    try {
      await api.importYouTube(projectId, url.trim())
      toast.info('Importing the song from YouTube…')
      setUrl('')
      void state.refreshJobs()
    } catch (e) {
      toast.err(errMsg(e))
    } finally {
      setBusy(false)
    }
  }

  if (job) {
    return (
      <div className="space-y-1 rounded-md border border-ink-600 p-3 text-sm text-slate-300">
        <div>▶ YouTube: {job.message || 'Queued'}…</div>
        <ProgressBar value={job.progress} />
      </div>
    )
  }
  return (
    <div className={`space-y-1 ${compact ? '' : 'rounded-md border border-ink-600 p-3'}`}>
      {!compact && <div className="text-sm font-medium text-slate-100">…or import the song from YouTube</div>}
      <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); void submit() }} onClick={(e) => e.stopPropagation()}>
        <input className="input flex-1" type="url" inputMode="url" placeholder="https://www.youtube.com/watch?v=…  or  https://youtu.be/…"
          value={url} onChange={(e) => setUrl(e.target.value)} aria-label="YouTube link" maxLength={500} />
        <button className="btn-primary whitespace-nowrap" disabled={busy || !url.trim()} type="submit">{busy ? '…' : '▶ Import audio'}</button>
      </form>
      <div className="text-[11px] text-slate-500">
        Audio only, up to {info.max_minutes} min – it replaces the current music track. Only use songs you have the rights to use.
      </div>
    </div>
  )
}
