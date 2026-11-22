import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api, urls } from '../services/api'
import type { Project } from '../services/types'
import { errMsg, fmtDate } from '../services/format'
import { toast } from '../store/toastStore'
import { useAuth } from '../store/authStore'
import { Empty, QR, Spinner, StatusBadge } from '../components/ui'

function nextStep(p: Project): string {
  if (p.status === 'empty' || p.status === 'needs_media') return 'upload'
  if (p.status === 'processing' || p.status === 'analyzed') return p.status === 'analyzed' ? 'compare' : 'analysis'
  return 'editor'
}

export function DashboardPage() {
  const [projects, setProjects] = useState<Project[] | null>(null)
  const [name, setName] = useState('')
  const [access, setAccess] = useState<{ local: string; lan: string[] } | null>(null)
  const user = useAuth((s) => s.user)
  const nav = useNavigate()

  const load = () => api.projects().then((r) => setProjects(r.projects)).catch((e) => toast.err(errMsg(e)))
  useEffect(() => {
    void load()
    api.access().then((r) => setAccess(r.urls)).catch(() => undefined)
  }, [])

  async function create(e: React.FormEvent) {
    e.preventDefault()
    try {
      const { project } = await api.createProject(name.trim() || 'Untitled project')
      nav(`/projects/${project.id}/upload`)
    } catch (ex) {
      toast.err(errMsg(ex))
    }
  }

  async function rename(p: Project) {
    const n = prompt('Rename project', p.name)
    if (!n || n === p.name) return
    await api.updateProject(p.id, { name: n })
    void load()
  }

  async function remove(p: Project) {
    if (!confirm(`Delete “${p.name}” and all its media, edits and renders? This cannot be undone.`)) return
    try {
      await api.deleteProject(p.id)
      toast.ok('Project deleted')
      void load()
    } catch (e) {
      toast.err(errMsg(e))
    }
  }

  return (
    <div className="mx-auto max-w-6xl space-y-6 p-4 sm:p-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-xl font-semibold text-white">Your projects</h1>
          <p className="text-sm text-slate-400">Signed in as {user?.username}. Your projects are private to your account.</p>
        </div>
        <form onSubmit={create} className="flex gap-2">
          <input className="input w-56" placeholder="New project name" value={name} onChange={(e) => setName(e.target.value)} maxLength={200} />
          <button className="btn-primary">Create</button>
        </form>
      </div>

      {projects === null ? <Spinner /> : projects.length === 0 ? (
        <Empty title="No projects yet">Create a project, upload 30–100 clips and one music track, and BeatSync cuts them to the beat.</Empty>
      ) : (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {projects.map((p) => (
            <div key={p.id} className="panel overflow-hidden">
              <Link to={`/projects/${p.id}/${nextStep(p)}`} className="block aspect-video bg-ink-900">
                {p.has_thumb ? <img src={urls.projectThumb(p.id, p.updated_at)} className="h-full w-full object-cover" alt="" loading="lazy" />
                  : <div className="flex h-full items-center justify-center text-3xl text-ink-500">♪</div>}
              </Link>
              <div className="space-y-2 p-3">
                <div className="flex items-center justify-between gap-2">
                  <Link to={`/projects/${p.id}/${nextStep(p)}`} className="truncate font-medium text-slate-100 hover:text-accent-soft">{p.name}</Link>
                  <StatusBadge status={p.status} />
                </div>
                <div className="text-xs text-slate-400">
                  {p.summary?.videos ?? 0} clips · {p.summary?.music ? 'music ✓' : 'no music'}
                  {p.summary?.bpm ? ` · ${p.summary.bpm.toFixed(1)} BPM` : ''} · updated {fmtDate(p.updated_at)}
                </div>
                <div className="flex gap-2">
                  <Link to={`/projects/${p.id}/${nextStep(p)}`} className="btn-primary btn-sm">Resume</Link>
                  <button className="btn-ghost btn-sm" onClick={() => rename(p)}>Rename</button>
                  <button className="btn-ghost btn-sm ml-auto text-rose-300" onClick={() => remove(p)}>Delete</button>
                </div>
              </div>
            </div>
          ))}
        </div>
      )}

      {access && access.lan.length > 0 && (
        <div className="panel flex flex-wrap items-center gap-4 p-4">
          <QR text={access.lan[0]} size={96} />
          <div className="text-sm">
            <div className="font-medium text-slate-200">Open on another device on this Wi-Fi</div>
            {access.lan.map((u) => <div key={u} className="font-mono text-accent-soft">{u}</div>)}
            <div className="mt-1 text-xs text-slate-500">Only devices on the local network can connect.</div>
          </div>
        </div>
      )}
    </div>
  )
}
