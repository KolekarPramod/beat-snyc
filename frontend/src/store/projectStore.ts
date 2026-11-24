import { create } from 'zustand'
import { api } from '../services/api'
import type { AiOptions, AudioAnalysis, EditOptions, Job, MediaItem, Project, Scene, SubjectTrack } from '../services/types'

/** AI editing switches used when nothing was saved for the project yet (all on). */
export const DEFAULT_AI: AiOptions = {
  scene_selection: true, scene_keep: 0.75, highlights: true, ranking: true, intensity: true, remove_silence: true, trim_music_silence: true,
}

/** Edit length + duplicate handling when nothing was saved (the original behaviour: complete song, duplicates allowed). */
export const DEFAULT_EDIT: EditOptions = { duration_mode: 'audio', dedupe: false }

export function projectEdit(p: Project | null): EditOptions {
  const saved = (p?.settings?.edit as Partial<EditOptions> | undefined) || {}
  return {
    duration_mode: saved.duration_mode === 'videos' ? 'videos' : 'audio',
    dedupe: !!saved.dedupe,
  }
}

export function projectAi(p: Project | null): AiOptions {
  const saved = (p?.settings?.ai as AiOptions | undefined) || null
  return saved && Object.keys(saved).length ? { ...DEFAULT_AI, ...saved } : { ...DEFAULT_AI }
}

interface ProjectState {
  projectId: string | null
  project: Project | null
  media: MediaItem[]
  audio: AudioAnalysis | null
  musicId: string | null
  scenes: Record<string, Scene[]>
  tracks: Record<string, SubjectTrack>
  jobs: Job[]
  jobProgress: Record<string, { progress: number; message: string; status: string; kind: string; ref_id?: string | null }>
  open: (id: string) => Promise<void>
  refreshProject: () => Promise<void>
  refreshMedia: () => Promise<void>
  refreshAudio: () => Promise<void>
  refreshScenes: () => Promise<void>
  refreshTracks: () => Promise<void>
  refreshJobs: () => Promise<void>
  noteJob: (ev: { job_id?: string; progress?: number; message?: string; status?: string; kind?: string; ref_id?: string | null }) => void
  reset: () => void
}

export const useProject = create<ProjectState>((set, get) => ({
  projectId: null,
  project: null,
  media: [],
  audio: null,
  musicId: null,
  scenes: {},
  tracks: {},
  jobs: [],
  jobProgress: {},
  async open(id) {
    if (get().projectId !== id) set({ projectId: id, project: null, media: [], audio: null, musicId: null, scenes: {}, tracks: {}, jobs: [], jobProgress: {} })
    await Promise.all([get().refreshProject(), get().refreshMedia(), get().refreshAudio(), get().refreshJobs()])
  },
  async refreshProject() {
    const id = get().projectId
    if (!id) return
    const { project } = await api.project(id)
    if (get().projectId === id) set({ project })
  },
  async refreshMedia() {
    const id = get().projectId
    if (!id) return
    const { media } = await api.media(id)
    if (get().projectId === id) set({ media })
  },
  async refreshAudio() {
    const id = get().projectId
    if (!id) return
    try {
      const r = await api.audioAnalysis(id)
      if (get().projectId === id) set({ audio: r.analysis, musicId: r.music_media_id })
    } catch {
      if (get().projectId === id) set({ audio: null, musicId: null })
    }
  },
  async refreshScenes() {
    const id = get().projectId
    if (!id) return
    const { analyses } = await api.videoAnalyses(id)
    const scenes: Record<string, Scene[]> = {}
    for (const a of analyses) scenes[a.media_id] = a.result?.scenes || []
    if (get().projectId === id) set({ scenes })
  },
  async refreshTracks() {
    const id = get().projectId
    if (!id) return
    try {
      const { tracks } = await api.tracks(id)
      if (get().projectId === id) set({ tracks })
    } catch {
      /* preview falls back to centered framing */
    }
  },
  async refreshJobs() {
    const id = get().projectId
    if (!id) return
    const { jobs } = await api.jobs(id)
    if (get().projectId === id) set({ jobs })
  },
  noteJob(ev) {
    if (!ev.job_id) return
    const cur = get().jobProgress[ev.job_id]
    set({
      jobProgress: {
        ...get().jobProgress,
        [ev.job_id]: {
          progress: ev.progress ?? cur?.progress ?? 0, message: ev.message ?? cur?.message ?? '', status: ev.status ?? cur?.status ?? 'running',
          kind: ev.kind ?? cur?.kind ?? '', ref_id: ev.ref_id ?? cur?.ref_id,
        },
      },
    })
  },
  reset() {
    set({ projectId: null, project: null, media: [], audio: null, musicId: null, scenes: {}, tracks: {}, jobs: [], jobProgress: {} })
  },
}))

export function activeJobs(s: Pick<ProjectState, 'jobs' | 'jobProgress'>): Job[] {
  return s.jobs
    .map((j) => {
      const p = s.jobProgress[j.id]
      return p ? { ...j, progress: p.progress, message: p.message, status: p.status as Job['status'] } : j
    })
    .filter((j) => j.status === 'queued' || j.status === 'running')
}
