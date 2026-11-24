import type {
  ExtractClip, ExtractRun, ExtractSettings, ExtractState,
  AiOptions, AudioAnalysis, EditOptions, EditPlan, Candidate, FeedbackItem, FitMode, FormatCatalog, Insights, Job, MediaItem, Preset, Project, Ratings, Render,
  SubjectTrack, TimelineDoc, UploadSession, User, Version,
} from './types'

export class ApiError extends Error {
  status: number
  detail: unknown
  constructor(status: number, message: string, detail?: unknown) {
    super(message)
    this.status = status
    this.detail = detail
  }
}

let onUnauthorized: (() => void) | null = null
export function setUnauthorizedHandler(fn: () => void) {
  onUnauthorized = fn
}

function messageOf(detail: unknown, fallback: string): string {
  if (!detail) return fallback
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    return detail.map((d) => (d && typeof d === 'object' && 'msg' in d ? `${(d as { loc?: unknown[] }).loc?.slice(-1)}: ${(d as { msg: string }).msg}` : String(d))).join('; ')
  }
  if (typeof detail === 'object' && detail && 'message' in detail) return String((detail as { message: unknown }).message)
  return fallback
}

export async function request<T>(method: string, url: string, body?: unknown, opts: { raw?: BodyInit; signal?: AbortSignal } = {}): Promise<T> {
  const headers: Record<string, string> = { 'X-BeatSync': '1' }
  let payload: BodyInit | undefined
  if (opts.raw !== undefined) {
    payload = opts.raw
    headers['Content-Type'] = 'application/octet-stream'
  } else if (body !== undefined) {
    payload = JSON.stringify(body)
    headers['Content-Type'] = 'application/json'
  }
  let res: Response
  try {
    res = await fetch(url, { method, headers, body: payload, credentials: 'same-origin', signal: opts.signal })
  } catch (e) {
    if ((e as Error).name === 'AbortError') throw e
    throw new ApiError(0, 'Network error – is the BeatSync server reachable?')
  }
  if (res.status === 401 && !url.endsWith('/auth/login') && onUnauthorized) onUnauthorized()
  const text = await res.text()
  let data: unknown = null
  if (text) {
    try {
      data = JSON.parse(text)
    } catch {
      data = text
    }
  }
  if (!res.ok) {
    const detail = data && typeof data === 'object' && 'detail' in (data as object) ? (data as { detail: unknown }).detail : data
    throw new ApiError(res.status, messageOf(detail, `${res.status} ${res.statusText}`), detail)
  }
  return data as T
}

const get = <T>(u: string) => request<T>('GET', u)
const post = <T>(u: string, b?: unknown) => request<T>('POST', u, b ?? {})
const put = <T>(u: string, b?: unknown) => request<T>('PUT', u, b)
const patch = <T>(u: string, b?: unknown) => request<T>('PATCH', u, b)
const del = <T>(u: string) => request<T>('DELETE', u)

export const api = {
  // auth
  login: (username: string, password: string) => post<{ user: User }>('/api/auth/login', { username, password }),
  logout: () => post<{ ok: boolean }>('/api/auth/logout'),
  me: () => get<{ user: User }>('/api/auth/me'),
  changePassword: (current_password: string, new_password: string) => post('/api/auth/password', { current_password, new_password }),
  access: () => get<{ urls: { local: string; lan: string[] } }>('/api/system/access'),
  encoders: () => get<{ capabilities: { h264_nvenc: boolean; hevc_nvenc: boolean } }>('/api/system/encoders'),

  // projects
  projects: () => get<{ projects: Project[] }>('/api/projects'),
  formats: () => get<FormatCatalog>('/api/formats'),
  createProject: (name: string, format: { aspect?: string; resolution?: string; fps?: number; fit?: FitMode; ai?: AiOptions; edit?: EditOptions } = {}) =>
    post<{ project: Project }>('/api/projects', { name, ...format }),
  project: (id: string) => get<{ project: Project }>(`/api/projects/${id}`),
  updateProject: (id: string, b: { name?: string; settings?: Record<string, unknown> }) => patch<{ project: Project }>(`/api/projects/${id}`, b),
  deleteProject: (id: string) => del(`/api/projects/${id}`),

  // uploads
  initUpload: (pid: string, b: { filename: string; size: number; kind: string; client_key: string; role?: string }) =>
    post<{ upload: UploadSession }>(`/api/projects/${pid}/uploads`, b),
  putChunk: (uid: string, n: number, blob: Blob, signal?: AbortSignal) =>
    request<{ received: number; total_chunks: number }>('PUT', `/api/uploads/${uid}/chunks/${n}`, undefined, { raw: blob, signal }),
  completeUpload: (uid: string) => post<{ media: MediaItem; upload: UploadSession }>(`/api/uploads/${uid}/complete`),
  incompleteUploads: (pid: string) => get<{ uploads: UploadSession[] }>(`/api/projects/${pid}/uploads?status=incomplete`),
  abortUpload: (uid: string) => del(`/api/uploads/${uid}`),

  // media + analysis
  media: (pid: string) => get<{ media: MediaItem[] }>(`/api/projects/${pid}/media`),
  deleteMedia: (mid: string) => del(`/api/media/${mid}`),
  analyze: (pid: string, force = false) => post<{ queued: number }>(`/api/projects/${pid}/analyze`, { force }),
  audioAnalysis: (pid: string) => get<{ music_media_id: string; analysis: AudioAnalysis | null }>(`/api/projects/${pid}/audio-analysis`),
  correctBpm: (pid: string, bpm: number | null) => patch(`/api/projects/${pid}/audio-analysis`, { bpm }),
  videoAnalyses: (pid: string) => get<{ analyses: { media_id: string; status: string; result: { scenes: import('./types').Scene[]; summary: unknown } }[] }>(`/api/projects/${pid}/video-analyses`),
  waveform: (mid: string) => get<{ duration: number; peaks: number[] }>(`/api/media/${mid}/waveform`),

  // editing
  presets: () => get<{ presets: Preset[] }>('/api/presets'),
  generate: (pid: string, b: { preset: string; fps?: number; preserve_locked: boolean; preserve_edited: boolean; params?: Record<string, unknown>; ai?: AiOptions; edit?: EditOptions }) =>
    post<{ job: Job }>(`/api/projects/${pid}/timeline/generate`, b),
  generateCandidates: (pid: string, b: { fps?: number; preserve_locked: boolean; preserve_edited: boolean; ai?: AiOptions; edit?: EditOptions }) =>
    post<{ job: Job }>(`/api/projects/${pid}/candidates/generate`, b),
  editPlan: (pid: string, o?: Partial<EditOptions>) => {
    const q = new URLSearchParams()
    if (o?.duration_mode) q.set('duration_mode', o.duration_mode)
    if (o?.dedupe !== undefined) q.set('dedupe', String(o.dedupe))
    const qs = q.toString()
    return get<{ ready: boolean; message: string; edit: EditOptions; plan: EditPlan | null }>(`/api/projects/${pid}/edit/plan${qs ? `?${qs}` : ''}`)
  },

  // AI editing + auto reframe
  insights: (pid: string) => get<{ insights: Insights; settings: { ai: AiOptions; excluded_scenes: string[] } }>(`/api/projects/${pid}/ai/insights`),
  tracks: (pid: string) => get<{ tracks: Record<string, SubjectTrack> }>(`/api/projects/${pid}/ai/tracks`),
  convertAspect: (pid: string, b: { aspect: string; resolution?: string; reframe: boolean; base_revision: number }) =>
    post<{ revision: number; version: Version; settings: Record<string, unknown> }>(`/api/projects/${pid}/ai/convert`, b),
  removeSilence: (pid: string, base_revision: number, threshold = 0.25) =>
    post<{ changed: number; revision: number; version: Version }>(`/api/projects/${pid}/ai/remove-silence`, { base_revision, threshold }),
  candidates: (pid: string) => get<{ candidates: Candidate[]; selected_candidate_id: string | null; pending_job: Job | null }>(`/api/projects/${pid}/candidates`),
  selectCandidate: (cid: string) => post<{ version: Version; revision: number }>(`/api/candidates/${cid}/select`),
  candidatePreview: (cid: string, preview_quality: number) => post<{ render: Render }>(`/api/candidates/${cid}/preview-render`, { preview_quality }),
  timeline: (pid: string) =>
    get<{ timeline: { id: string; revision: number; version: Version; document: TimelineDoc } | null }>(`/api/projects/${pid}/timeline`),
  saveTimeline: (pid: string, document: TimelineDoc, base_revision: number, autosave = true, label = '') =>
    put<{ revision: number; version: Version; document: TimelineDoc }>(`/api/projects/${pid}/timeline`, { document, base_revision, autosave, label }),
  versions: (pid: string) => get<{ versions: Version[]; current_version_id: string | null }>(`/api/projects/${pid}/timeline/versions`),
  restoreVersion: (pid: string, n: number) => post<{ revision: number; version: Version }>(`/api/projects/${pid}/timeline/versions/${n}/restore`),

  // renders
  renders: (pid: string) => get<{ renders: Render[] }>(`/api/projects/${pid}/renders`),
  render: (rid: string) => get<{ render: Render }>(`/api/renders/${rid}`),
  createRender: (pid: string, b: Record<string, unknown>) => post<{ render: Render }>(`/api/projects/${pid}/renders`, b),
  cancelRender: (rid: string) => post<{ render: Render }>(`/api/renders/${rid}/cancel`),
  deleteRender: (rid: string) => del(`/api/renders/${rid}`),
  saveRender: (rid: string) => post<{ saved_as: string; folder: string; already: boolean; render: Render }>(`/api/renders/${rid}/save`),

  // jobs + feedback
  jobs: (pid: string, active = false) => get<{ jobs: Job[] }>(`/api/projects/${pid}/jobs${active ? '?active=true' : ''}`),
  retryJob: (jid: string) => post(`/api/jobs/${jid}/retry`),
  cancelJob: (jid: string) => post(`/api/jobs/${jid}/cancel`),
  feedback: (pid: string) => get<{ feedback: FeedbackItem[] }>(`/api/projects/${pid}/feedback`),
  sendFeedback: (pid: string, b: Ratings & { comment: string; candidate_id?: string | null; timeline_version_id?: string | null }) =>
    post<{ feedback: FeedbackItem }>(`/api/projects/${pid}/feedback`, b),

  // AI Smart Clip Extractor
  extractState: (pid: string) => get<ExtractState>(`/api/projects/${pid}/extract`),
  startExtract: (pid: string, b: ExtractSettings & { source_ids: string[] }) =>
    post<{ run: ExtractRun; job: Job }>(`/api/projects/${pid}/extract/runs`, b),
  cancelExtract: (rid: string) => post<{ run: ExtractRun }>(`/api/extract/runs/${rid}/cancel`),
  updateClip: (cid: string, b: { status?: ExtractClip['status']; start?: number; end?: number; reset?: boolean }) =>
    patch<{ clip: ExtractClip }>(`/api/extract/clips/${cid}`, b),
  bulkClipStatus: (pid: string, clip_ids: string[], status: ExtractClip['status']) =>
    post<{ updated: number }>(`/api/projects/${pid}/extract/clips/status`, { clip_ids, status }),
  deleteClip: (cid: string) => del(`/api/extract/clips/${cid}`),
  youtubeInfo: () => get<{ available: boolean; max_minutes: number }>('/api/music/youtube'),
  importYouTube: (pid: string, url: string) => post<{ job: Job; video_id: string }>(`/api/projects/${pid}/music/youtube`, { url }),
  saveAllClips: (pid: string, clip_ids?: string[]) =>
    post<{ job: Job; queued: number; to_export: number; folder: string }>(`/api/projects/${pid}/extract/save-all`, clip_ids ? { clip_ids } : {}),
  exportClips: (pid: string, clip_ids: string[]) => post<{ job: Job; queued: number }>(`/api/projects/${pid}/extract/export`, { clip_ids }),

  // admin
  adminUsers: () => get<{ users: User[] }>('/api/admin/users'),
  adminCreateUser: (b: { username: string; password: string; role: string; storage_quota_gb?: number }) => post<{ user: User }>('/api/admin/users', b),
  adminUpdateUser: (id: string, b: Record<string, unknown>) => patch<{ user: User }>(`/api/admin/users/${id}`, b),
  adminDeleteUser: (id: string, username: string) => del(`/api/admin/users/${id}?confirm=${encodeURIComponent(username)}`),
  adminJobs: (status: string) => get<{ jobs: Job[]; queues: Record<string, Record<string, number>> }>(`/api/admin/jobs?status=${status}`),
  adminRetry: (id: string) => post(`/api/admin/jobs/${id}/retry`),
  adminCancel: (id: string) => post(`/api/admin/jobs/${id}/cancel`),
  adminSystem: (hours = 6) => get<AdminSystem>(`/api/admin/system?hours=${hours}`),
  adminStorage: () => get<{ users: { user_id: string; username: string; used_bytes: number; quota_bytes: number }[]; tmp_bytes: number; uploads_bytes: number; disk_free_gb: number }>('/api/admin/storage'),
  adminJanitor: () => post('/api/admin/janitor'),
  adminFeedback: () => get<AdminFeedback>('/api/admin/feedback'),
}

export interface Agg {
  count: number
  auto_quality: number | null
  beat_sync: number | null
  clip_selection: number | null
  transitions: number | null
  overall: number | null
}

export interface AdminFeedback {
  overall: Agg
  by_variant: Record<string, Agg>
  by_tester: Record<string, Agg>
  items: import('./types').FeedbackItem[]
}

export interface AdminSystem {
  current: {
    cpu: number; cpu_count: number; load_avg: number[]; ram: number; ram_used_gb: number; ram_total_gb: number
    disk_free_gb: number; disk_total_gb: number; worker_rss_mb: number
    gpu: { util: number | null; enc_util: number | null; mem_used_mb: number | null; mem_total_mb: number | null; temp_c: number | null; name: string } | null
    ffmpeg: { pid: number; rss_mb: number; age_s: number }[]
  }
  samples: { ts: number; cpu: number; ram: number; disk_free_gb: number; gpu_util: number | null; gpu_enc_util: number | null; ffmpeg_procs: number }[]
  encoders: { h264_nvenc: boolean; hevc_nvenc: boolean }
  access_urls: { local: string; lan: string[] }
  queues: Record<string, Record<string, number>>
  limits: Record<string, number>
}

export const urls = {
  proxy: (mid: string, q: number) => `/api/media/${mid}/proxy?q=${q}`,
  thumb: (mid: string) => `/api/media/${mid}/thumb`,
  sceneThumb: (mid: string, n: number) => `/api/media/${mid}/scenes/${n}/thumb`,
  audio: (mid: string) => `/api/media/${mid}/audio`,
  projectThumb: (pid: string, v?: string) => `/api/projects/${pid}/thumb${v ? `?v=${encodeURIComponent(v)}` : ''}`,
  clipThumb: (cid: string) => `/api/extract/clips/${cid}/thumb`,
  clipDownload: (cid: string) => `/api/extract/clips/${cid}/download`,
  renderFile: (rid: string) => `/api/renders/${rid}/file`,
  renderDownload: (rid: string) => `/api/renders/${rid}/download`,
  feedbackCsv: '/api/admin/feedback.csv',
}
