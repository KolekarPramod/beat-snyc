export type Role = 'admin' | 'tester'

export interface User {
  id: string
  username: string
  role: Role
  is_active: boolean
  storage_quota_bytes: number
  storage_used_bytes: number
  created_at: string | null
  last_login: string | null
  projects?: number
}

export interface ProjectSummary {
  videos: number
  music: number
  videos_analyzed: number
  bpm: number | null
  active_jobs: number
}

export interface Project {
  id: string
  name: string
  status: string
  settings: Record<string, unknown>
  selected_candidate_id: string | null
  has_thumb: boolean
  created_at: string
  updated_at: string
  summary: ProjectSummary | null
}

export interface Scene {
  index: number
  start: number
  end: number
  duration: number
  motion_mean: number
  motion_peak: number
  motion_curve: number[]
  sharpness: number
  brightness: number
  quality: number
  flags: { blurry: boolean; dark: boolean; shaky: boolean }
  thumb?: string
}

export interface MediaItem {
  id: string
  project_id: string
  kind: 'video' | 'audio'
  role?: MediaRole // 'source': long video imported only for the clip extractor
  extracted_from?: { source_media_id: string; source_name: string; start: number; end: number; clip_id: string; run_id: string }
  filename: string
  size_bytes: number
  status: string
  error: string | null
  duration: number | null
  width: number | null
  height: number | null
  fps: number | null
  codec: string | null
  rotation: number | null
  has_audio: boolean | null
  still?: boolean // a photo, used as a still clip
  has_proxy: boolean
  has_thumb: boolean
  has_waveform: boolean
  sort_index: number
  created_at: string
  analysis?: {
    status: string
    error: string | null
    summary: {
      scene_count: number
      motion_mean: number
      quality_mean: number
      usable_seconds: number
      flags: Record<string, number>
    } | null
  }
}

export interface Section {
  start: number
  end: number
  label: string
  energy: number
}

export interface AudioResult {
  duration: number
  bpm: number
  bpm_confidence: number
  beats: number[]
  beat_strength: number[]
  downbeats: number[]
  downbeat_phase: number
  energy_rate: number
  energy: number[]
  sections: Section[]
  bpm_override: number | null
}

export interface AudioAnalysis {
  id: string
  media_id: string
  status: string
  error: string | null
  bpm: number | null
  bpm_override: number | null
  result: AudioResult
}

export type TransitionType = 'cut' | 'crossfade' | 'fade_black' | 'flash'
export type FitMode = 'blur' | 'pad' | 'crop' | 'smart'
export type ReframeMode = 'auto' | 'center' | 'manual'

export interface Reframe {
  mode: ReframeMode
  x: number
  y: number
  zoom: number
}

export interface Clip {
  id: string
  media_id: string
  src_in: number
  src_out: number
  start: number
  duration: number
  speed: number
  locked: boolean
  edited: boolean
  transition_in: { type: TransitionType; duration: number }
  fit?: FitMode
  reframe?: Reframe
  beat_index?: number
  scene_index?: number
  score?: number
}

export interface TimelineDoc {
  schema: number
  fps: number
  canvas: [number, number]
  fit: FitMode
  preset?: string
  duration: number
  outro_fade: number
  audio: { media_id: string; offset: number; gain: number; source_audio_mix: number; loop?: boolean }
  tracks: { id: string; kind: string; clips: Clip[] }[]
  beats?: { bpm: number; analysis_id: string }
  metrics?: Metrics
  generator?: Record<string, unknown>
  ai?: {
    scene_selection: { scenes_total: number; scenes_kept: number; excluded: number; seconds_total: number; seconds_kept: number } | null
    music_trim: { lead: number; trail: number } | null
    features: Record<string, number | boolean>
  }
  edit?: { duration_mode: DurationMode; dedupe: boolean; coverage: Coverage; messages: PlanMessage[] }
}

export interface Metrics {
  cuts: number
  clips: number
  avg_shot: number
  min_shot: number
  max_shot: number
  unique_sources: number
  source_coverage: number
  repeated_segments: number
  adjacent_same_source: number
  sync_score: number
  mean_cut_error_ms: number
  motion_energy_corr: number | null
  transitions: number
  duration: number
  highlights_used?: number
  silent_seconds?: number
  mean_clip_rank?: number
  reused_seconds?: number
  clips_missing?: number
}

export interface Candidate {
  id: string
  generation_id: string
  variant: 'cinematic' | 'balanced' | 'energetic'
  metrics: Metrics
  preview_render_id: string | null
  created_at: string
  document: TimelineDoc
}

export interface Job {
  id: string
  project_id: string | null
  queue: string
  kind: string
  status: 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled'
  progress: number
  message: string
  error: string | null
  attempts: number
  max_attempts: number
  ref_id: string | null
  created_at: number
  started_at: number | null
  finished_at: number | null
  username?: string
}

export interface RenderOutputInfo {
  id: string
  size_bytes: number
  probe: { width: number; height: number; codec: string; fps: number; frames: number; duration: number; has_audio: boolean }
}

export interface Render {
  id: string
  project_id: string
  kind: 'final' | 'preview'
  candidate_id: string | null
  timeline_version_id: string | null
  settings: { width: number; height: number; fps: number; codec: string; encoder: string; preview_quality: number; resolution: string; saved_as?: string; save_result?: boolean }
  status: string
  progress: number
  message: string
  error: string | null
  job_id: string | null
  encoder_used: string | null
  created_at: string
  output: RenderOutputInfo | null
}

export interface Version {
  id: string
  number: number
  source: string
  label: string
  created_at: string
  clips: number
  duration: number
  document?: TimelineDoc
}

export interface Ratings {
  auto_quality: number
  beat_sync: number
  clip_selection: number
  transitions: number
  overall: number
}

export interface FeedbackItem {
  id: string
  project_id: string
  timeline_version_id: string | null
  candidate_id: string | null
  candidate_variant: string | null
  ratings: Ratings
  comment: string
  created_at: string
  username?: string
  project_name?: string
}

export interface Preset {
  name: string
  label: string
  description: string
  beats_per_cut: Record<string, number>
  min_shot: number
  max_shot: number
  speed: number
  canvas: [number, number]
  fit: string
}

export interface UploadSession {
  id: string
  project_id: string
  kind: 'video' | 'audio'
  role?: MediaRole
  filename: string
  size: number
  chunk_size: number
  total_chunks: number
  received: number[]
  status: string
  media_id: string | null
  client_key: string
}

export interface WsEvent {
  type: string
  project_id?: string | null
  job_id?: string
  kind?: string
  status?: string
  progress?: number
  message?: string
  error?: string | null
  ref_id?: string | null
  media_id?: string
  render_id?: string
  [k: string]: unknown
}

// ------------------------------------------------------------------ project formats (New Project wizard)
export interface AspectOption {
  id: string // 'original' = keep the footage's own aspect ratio
  ratio: [number, number] | null
  label: string
  dims: Record<string, [number, number]>
}

export interface FormatCatalog {
  aspects: AspectOption[]
  resolutions: { id: string; label: string }[]
  fps: number[]
  fits: { id: FitMode; label: string; description: string }[]
  defaults: { aspect: string; resolution: string; fps: number; fit: FitMode }
}

// ------------------------------------------------------------------ edit length + duplicates
export type DurationMode = 'audio' | 'videos'

/** Saved per project (``settings.edit``): how the edit length is decided and duplicate handling. */
export interface EditOptions {
  duration_mode: DurationMode
  dedupe: boolean
}

export interface PlanMessage {
  level: 'info' | 'warn'
  text: string
}

export interface DuplicateSummary {
  clips: { media_id: string; filename: string; of: string; of_filename: string; score: number; matched: number; aligned: boolean }[]
  scene_pairs: number
  scene_groups: number
  scenes: number
}

export interface Coverage {
  duration_mode: DurationMode
  dedupe: boolean
  music_seconds: number
  footage_seconds: number
  needed_seconds: number
  edit_seconds: number
  reuse_needed: boolean
  music: 'full' | 'trimmed' | 'looped'
  music_loops: number
  music_cut_seconds: number
  capped: boolean
  clips_total: number
  clips_used: number
  clips_missing: string[]
  photos?: number // photos (still clips) in the edit
  duplicates: DuplicateSummary | null
  reused_seconds?: number
}

export interface EditPlan extends Coverage {
  messages: PlanMessage[]
  music_trim: { lead: number; trail: number } | null
}

// ------------------------------------------------------------------ AI editing
export interface AiOptions {
  scene_selection?: boolean
  scene_keep?: number
  highlights?: boolean
  ranking?: boolean
  intensity?: boolean
  remove_silence?: boolean
  trim_music_silence?: boolean
}

export interface Highlight {
  t: number
  start: number
  end: number
  score: number
  scene_index: number
}

export interface ClipInsight {
  media_id: string
  filename: string
  rank: number
  score: number
  rank_score: number
  best_scene: number | null
  highlights: Highlight[]
  silent_ratio: number | null
  has_audio_activity: boolean
  subject_conf: number | null
  face_ratio: number | null
  has_subject_track: boolean
  scenes: { index: number; start: number; end: number; score: number; highlight: number; silent_ratio: number; excluded: boolean }[]
}

export interface Insights {
  clips: ClipInsight[]
  music: { lead_silence: number; trail_silence: number; intense_beats: number[]; duration: number } | null
  needs_reanalysis: number
}

export interface SubjectTrack {
  t: number[]
  x: number[]
  y: number[]
}

// ------------------------------------------------------------------ AI Smart Clip Extractor
export type MediaRole = 'clip' | 'source'
export type ExtractMode = 'cinematic' | 'action' | 'balanced' | 'scene'

/** True for media the editor uses (clips and photos) – long extractor sources are excluded. */
export function isEditClip(m: MediaItem): boolean {
  return m.kind === 'video' && m.role !== 'source'
}

export interface ExtractSettings {
  duration: number
  mode: ExtractMode
  count: number | null // null = all
  min_quality: number // 0..1
  dedupe: boolean
}

export interface ExtractRun {
  id: string
  project_id: string
  source_ids: string[]
  settings: ExtractSettings
  status: 'queued' | 'running' | 'done' | 'failed' | 'cancelled'
  progress: number
  message: string
  error: string | null
  job_id: string | null
  summary: {
    windows?: number
    candidates?: number
    selected?: number
    duplicates?: number
    overlaps?: number
    rejected?: Record<string, number>
    object_detection?: boolean
  }
  created_at: string
  updated_at: string
}

export interface ExtractClip {
  id: string
  run_id: string
  source_media_id: string
  rank: number
  start: number
  end: number
  duration: number
  auto_start: number
  auto_end: number
  score: number
  scores: Record<string, number>
  tags: string[]
  description: string
  info: { shot?: string; camera?: string; scene_index?: number; thumb_t?: number; people?: number; objects?: string[]; source_name?: string }
  status: 'candidate' | 'selected' | 'rejected'
  has_thumb: boolean
  export_status: 'none' | 'queued' | 'running' | 'done' | 'failed'
  export_media_id: string | null
  export_error: string | null
  created_at: string
}

export interface ExtractState {
  runs: ExtractRun[]
  clips: ExtractClip[]
  capabilities: { object_detection: boolean; gpu_export: boolean; save_folder?: string | null }
  modes: ExtractMode[]
}
