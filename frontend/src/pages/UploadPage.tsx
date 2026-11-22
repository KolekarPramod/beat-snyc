import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api, urls } from '../services/api'
import type { MediaItem, UploadSession } from '../services/types'
import { errMsg, fmtBytes, fmtTime } from '../services/format'
import { useUploads } from '../services/uploader'
import { useProject } from '../store/projectStore'
import { toast } from '../store/toastStore'
import { Empty, ProgressBar, StatusBadge } from '../components/ui'

const VIDEO_ACCEPT = '.mp4,.mov,.m4v,.mkv,.webm,.avi,.mts,.m2ts,.3gp,.mpeg,.mpg,.wmv,.ts,video/*'
const AUDIO_ACCEPT = '.mp3,.wav,.m4a,.aac,.flac,.ogg,.opus,.mpeg,.mpga,.mp2,.wma,.aif,.aiff,audio/*'

function DropZone({ label, hint, accept, multiple, onFiles }: { label: string; hint: string; accept: string; multiple: boolean; onFiles: (f: File[]) => void }) {
  const input = useRef<HTMLInputElement>(null)
  const [over, setOver] = useState(false)
  return (
    <div onDragOver={(e) => { e.preventDefault(); setOver(true) }} onDragLeave={() => setOver(false)}
      onDrop={(e) => { e.preventDefault(); setOver(false); onFiles(Array.from(e.dataTransfer.files)) }}
      onClick={() => input.current?.click()}
      className={`flex cursor-pointer flex-col items-center justify-center rounded-lg border-2 border-dashed p-6 text-center transition-colors ${over ? 'border-accent bg-accent/10' : 'border-ink-600 hover:border-ink-500'}`}>
      <div className="text-sm font-medium text-slate-100">{label}</div>
      <div className="mt-1 text-xs text-slate-400">{hint}</div>
      <input ref={input} type="file" hidden accept={accept} multiple={multiple}
        onChange={(e) => { onFiles(Array.from(e.target.files || [])); e.target.value = '' }} />
    </div>
  )
}

export function UploadPage() {
  const { projectId } = useParams()
  const { media, refreshMedia, audio } = useProject()
  const uploads = useUploads()
  const [incomplete, setIncomplete] = useState<UploadSession[]>([])
  const mine = useMemo(() => Object.values(uploads.items).filter((i) => i.projectId === projectId), [uploads.items, projectId])
  const videos = media.filter((m) => m.kind === 'video')
  const music = media.find((m) => m.kind === 'audio')

  useEffect(() => {
    if (projectId) api.incompleteUploads(projectId).then((r) => setIncomplete(r.uploads)).catch(() => undefined)
  }, [projectId, mine.length])

  function add(files: File[], kind: 'video' | 'audio') {
    if (!projectId || !files.length) return
    if (kind === 'audio' && files.length > 1) toast.info('Only one music track per project – using the first file')
    uploads.add(projectId, kind === 'audio' ? files.slice(0, 1) : files, kind, () => void refreshMedia())
  }

  async function remove(m: MediaItem) {
    if (!confirm(`Remove ${m.filename}?`)) return
    try {
      await api.deleteMedia(m.id)
      void refreshMedia()
    } catch (e) {
      toast.err(errMsg(e))
    }
  }

  const resumable = incomplete.filter((u) => !mine.some((i) => i.uploadId === u.id && i.status !== 'error' && i.status !== 'cancelled'))
  const ready = videos.filter((v) => v.status === 'analyzed').length
  const canContinue = ready > 0 && audio?.status === 'done'

  return (
    <div className="mx-auto max-w-6xl space-y-5 p-4 sm:p-6">
      <div className="grid gap-4 md:grid-cols-3">
        <div className="md:col-span-2">
          <DropZone label="Drop video clips here or click to browse" hint="30–100 short clips · MP4, MOV, MKV, WebM… · resumable uploads" accept={VIDEO_ACCEPT} multiple
            onFiles={(f) => add(f, 'video')} />
        </div>
        <DropZone label={music ? 'Replace the music track' : 'Add one music track'} hint="MP3, WAV, M4A, FLAC…" accept={AUDIO_ACCEPT} multiple={false}
          onFiles={(f) => add(f, 'audio')} />
      </div>

      {resumable.length > 0 && (
        <div className="rounded-md border border-amber-500/30 bg-amber-500/10 p-3 text-sm text-amber-200">
          {resumable.length} interrupted upload{resumable.length > 1 ? 's' : ''} can be resumed: {resumable.map((u) => u.filename).join(', ')}.
          Select the same file{resumable.length > 1 ? 's' : ''} again – only the missing parts will be sent.
        </div>
      )}

      {mine.length > 0 && (
        <div className="panel p-3">
          <div className="mb-2 flex items-center justify-between">
            <span className="label">Uploads</span>
            <button className="btn-ghost btn-sm" onClick={() => projectId && uploads.clearFinished(projectId)}>Clear finished</button>
          </div>
          <div className="grid gap-2 sm:grid-cols-2">
            {mine.map((u) => (
              <div key={u.key} className="space-y-1 rounded bg-ink-900 p-2">
                <div className="flex items-center justify-between gap-2 text-xs">
                  <span className="truncate text-slate-200">{u.file.name}</span>
                  <span className="shrink-0 text-slate-400">{fmtBytes(u.file.size)} · {u.status === 'uploading' ? `${Math.round(u.progress * 100)}%` : u.status}{u.resumed ? ' (resumed)' : ''}</span>
                </div>
                <ProgressBar value={u.progress} tone={u.status === 'error' ? 'red' : u.status === 'done' ? 'green' : 'accent'} />
                {u.error && <div className="text-[11px] text-rose-300">{u.error}</div>}
                {(u.status === 'uploading' || u.status === 'queued') && (
                  <button className="text-[11px] text-slate-400 hover:text-white" onClick={() => uploads.cancel(u.key)}>Cancel</button>
                )}
                {u.status === 'error' && projectId && (
                  <button className="text-[11px] text-accent-soft" onClick={() => uploads.add(projectId, [u.file], u.kind, () => void refreshMedia())}>Retry</button>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      <div className="panel p-3">
        <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
          <span className="label">Music</span>
        </div>
        {music ? (
          <div className="flex flex-wrap items-center gap-3 text-sm">
            <span className="text-slate-100">{music.filename}</span>
            <span className="text-slate-400">{fmtTime(music.duration)} · {music.codec}</span>
            <StatusBadge status={music.status} />
            {audio?.bpm && <span className="chip bg-beat/20 text-beat">{audio.bpm.toFixed(1)} BPM</span>}
            {music.error && <span className="text-xs text-rose-300">{music.error}</span>}
          </div>
        ) : <div className="text-sm text-slate-500">No music yet.</div>}
      </div>

      <div className="space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="label">Clips ({videos.length}) · {ready} analyzed</div>
          <Link to="../analysis" className={`btn-primary ${canContinue ? '' : 'pointer-events-none opacity-40'}`}>Continue to analysis →</Link>
        </div>
        {videos.length === 0 ? <Empty title="No clips yet">Upload between 30 and 100 short clips for best results (fewer works too).</Empty> : (
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
            {videos.map((m) => (
              <div key={m.id} className="panel overflow-hidden">
                <div className="relative aspect-video bg-black">
                  {m.has_thumb ? <img src={urls.thumb(m.id)} className="h-full w-full object-contain" alt="" loading="lazy" /> : (
                    <div className="flex h-full items-center justify-center text-xs text-slate-500">{m.status === 'failed' ? 'unreadable' : 'processing…'}</div>
                  )}
                  <span className="absolute right-1 top-1"><StatusBadge status={m.status} /></span>
                </div>
                <div className="space-y-0.5 p-2 text-[11px]">
                  <div className="truncate text-xs text-slate-200" title={m.filename}>{m.filename}</div>
                  <div className="text-slate-400">{fmtTime(m.duration)} · {m.width && m.height ? `${m.width}×${m.height}` : '–'} · {m.fps ? `${Math.round(m.fps)} fps` : '–'}</div>
                  {m.error && <div className="line-clamp-2 text-rose-300" title={m.error}>{m.error}</div>}
                  <button className="text-slate-500 hover:text-rose-300" onClick={() => remove(m)}>Remove</button>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
