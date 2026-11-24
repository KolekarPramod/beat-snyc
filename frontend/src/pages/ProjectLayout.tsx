import { useEffect, useRef, useState } from 'react'
import { NavLink, Outlet, useParams } from 'react-router-dom'
import { api } from '../services/api'
import { events } from '../services/ws'
import { activeJobs, useProject } from '../store/projectStore'
import { ProgressBar, Spinner, StatusBadge } from '../components/ui'
import { toast } from '../store/toastStore'
import { aspectLabel } from '../editor/reframe'

const KIND_LABEL: Record<string, string> = {
  'media.process': 'Proxy & thumbnails', 'analysis.video': 'Video analysis', 'analysis.audio': 'Music analysis',
  'editor.candidates': 'Generating alternatives', 'editor.generate': 'Generating edit', 'render.final': '4K export', 'render.preview': 'Preview render',
  'extract.run': 'Clip extraction', 'extract.export': 'Exporting extracted clips', 'music.youtube': 'YouTube music import',
}

function JobsIndicator() {
  const state = useProject()
  const [open, setOpen] = useState(false)
  const jobs = activeJobs(state)
  const names = Object.fromEntries(state.media.map((m) => [m.id, m.filename]))
  if (!jobs.length) return <span className="text-xs text-slate-500">idle</span>
  const avg = jobs.reduce((a, j) => a + j.progress, 0) / jobs.length
  return (
    <div className="relative">
      <button className="flex items-center gap-2 rounded bg-ink-800 px-2 py-1 text-xs text-slate-200" onClick={() => setOpen(!open)}>
        <Spinner className="h-3 w-3" /> {jobs.length} job{jobs.length > 1 ? 's' : ''} · {Math.round(avg * 100)}%
      </button>
      {open && (
        <div className="absolute right-0 z-40 mt-1 max-h-80 w-80 space-y-2 overflow-y-auto rounded-md border border-ink-600 bg-ink-850 p-2 shadow-xl">
          {jobs.map((j) => (
            <div key={j.id} className="space-y-1">
              <div className="flex justify-between text-xs">
                <span className="truncate text-slate-200">{KIND_LABEL[j.kind] || j.kind}{j.ref_id && names[j.ref_id] ? ` · ${names[j.ref_id]}` : ''}</span>
                <span className="text-slate-400">{j.status === 'queued' ? 'queued' : `${Math.round(j.progress * 100)}%`}</span>
              </div>
              <ProgressBar value={j.progress} />
              {j.message && <div className="truncate text-[11px] text-slate-500">{j.message}</div>}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

function FormatChip({ project }: { project: import('../services/types').Project }) {
  const st = project.settings as { canvas?: [number, number]; fps?: number; fit?: string }
  const c = st.canvas ?? [3840, 2160]
  return (
    <span className="chip bg-ink-800 text-slate-300" title="Project output format">
      {aspectLabel(c[0], c[1])} · {c[0]}×{c[1]} · {st.fps ?? 30} fps{st.fit === 'smart' ? ' · AI reframe' : ''}
    </span>
  )
}

export function ProjectLayout() {
  const { projectId } = useParams()
  const { project, open, refreshMedia, refreshAudio, refreshJobs, refreshProject, refreshScenes, refreshTracks, noteJob } = useProject()
  const debounce = useRef<Record<string, ReturnType<typeof setTimeout>>>({})

  useEffect(() => {
    if (!projectId) return
    void open(projectId).catch(() => toast.err('Project not found'))
    void refreshScenes()
    void refreshTracks()
    const unsub = events.subscribe(projectId)
    const later = (key: string, fn: () => unknown, ms = 400) => {
      clearTimeout(debounce.current[key])
      debounce.current[key] = setTimeout(() => void fn(), ms)
    }
    const off = events.on((ev) => {
      if (ev.project_id && ev.project_id !== projectId) return
      if (ev.type === 'job') {
        noteJob(ev)
        if (ev.status !== 'running') later('jobs', refreshJobs, 200)
        if (ev.status === 'failed' && ev.error) toast.err(`${KIND_LABEL[ev.kind || ''] || ev.kind}: ${ev.error}`)
      }
      if (ev.type === 'media' || ev.type === 'analysis') {
        later('media', refreshMedia)
        if (ev.type === 'analysis' && ev.kind === 'audio') later('audio', refreshAudio)
        if (ev.type === 'analysis' && ev.kind === 'video') {
          later('scenes', refreshScenes, 1000)
          later('tracks', refreshTracks, 1500)
        }
      }
      if (ev.type === 'project') later('project', refreshProject)
      if (ev.type === 'extract_clip' && ev.status === 'done') later('media', refreshMedia)
      if (ev.type === 'music_import' && ev.status === 'done') {
        toast.ok(`Imported “${ev.title}” from YouTube – analyzing the beats…`)
        later('media', refreshMedia, 100)
        later('audio', refreshAudio)
      }
    })
    // also poll occasionally in case the socket was down
    const poll = setInterval(() => { void refreshJobs() }, 15000)
    return () => {
      unsub()
      off()
      clearInterval(poll)
    }
  }, [projectId]) // eslint-disable-line react-hooks/exhaustive-deps

  if (!projectId) return null
  const tabs = [['upload', '1 · Media'], ['extract', '✂ Clip extractor'], ['analysis', '2 · Analysis'], ['compare', '3 · Auto edits'], ['editor', '4 · Editor']]
  return (
    <div className="flex h-full flex-col">
      <div className="flex shrink-0 flex-wrap items-center gap-3 border-b border-ink-700 bg-ink-900/60 px-3 py-1.5">
        <div className="flex items-center gap-2">
          <span className="max-w-[14rem] truncate text-sm font-medium text-white">{project?.name ?? '…'}</span>
          {project && <StatusBadge status={project.status} />}
          {project && <FormatChip project={project} />}
        </div>
        <nav className="flex gap-1">
          {tabs.map(([to, label]) => (
            <NavLink key={to} to={to} className={({ isActive }) => `rounded px-2.5 py-1 text-xs font-medium ${isActive ? 'bg-accent text-white' : 'text-slate-400 hover:bg-ink-800 hover:text-white'}`}>{label}</NavLink>
          ))}
        </nav>
        <div className="ml-auto"><JobsIndicator /></div>
      </div>
      <div className="min-h-0 flex-1 overflow-auto"><Outlet /></div>
    </div>
  )
}

export async function retryJob(id: string) {
  await api.retryJob(id)
}
