import { useEffect, useState } from 'react'
import { api } from '../services/api'
import type { AiOptions, EditOptions, FitMode, FormatCatalog } from '../services/types'
import { errMsg } from '../services/format'
import { DEFAULT_AI, DEFAULT_EDIT } from '../store/projectStore'
import { EditModeFields } from '../editor/EditOptions'
import { toast } from '../store/toastStore'
import { Modal, Spinner } from './ui'

const AI_LABELS: [keyof AiOptions, string, string][] = [
  ['scene_selection', 'Scene selection', 'Keep only the best-ranked scenes'],
  ['highlights', 'Highlight detection', 'Put action peaks on drops and strong beats'],
  ['ranking', 'Smart clip ranking', 'Favour the strongest clips'],
  ['intensity', 'Beat-intensity matching', 'Intense shots on intense beats'],
  ['remove_silence', 'Silence removal', 'Skip dead air in clip audio'],
  ['trim_music_silence', 'Trim song silence', 'Start on the first sound of the song'],
]

/** Small rectangle preview of an aspect ratio. */
function AspectShape({ ratio, active }: { ratio: [number, number]; active: boolean }) {
  const max = 44
  const r = ratio[0] / ratio[1]
  const w = r >= 1 ? max : max * r
  const h = r >= 1 ? max / r : max
  return (
    <div className="flex h-12 items-center justify-center">
      <div className={`rounded-sm border-2 ${active ? 'border-accent bg-accent/20' : 'border-slate-500'}`} style={{ width: w, height: h }} />
    </div>
  )
}

export function NewProjectWizard({ open, onClose, onCreated }: { open: boolean; onClose: () => void; onCreated: (id: string) => void }) {
  const [cat, setCat] = useState<FormatCatalog | null>(null)
  const [step, setStep] = useState(0)
  const [name, setName] = useState('')
  const [aspect, setAspect] = useState('16:9')
  const [resolution, setResolution] = useState('2160p')
  const [fps, setFps] = useState(30)
  const [fit, setFit] = useState<FitMode>('smart')
  const [ai, setAi] = useState<AiOptions>({ ...DEFAULT_AI })
  const [edit, setEdit] = useState<EditOptions>({ ...DEFAULT_EDIT })
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    if (!open) return
    setStep(0)
    api.formats().then((c) => {
      setCat(c)
      setAspect(c.defaults.aspect)
      setResolution(c.defaults.resolution)
      setFps(c.defaults.fps)
      setFit(c.defaults.fit)
    }).catch((e) => toast.err(errMsg(e)))
  }, [open])

  const dims = cat?.aspects.find((a) => a.id === aspect)?.dims[resolution]

  async function create() {
    setBusy(true)
    try {
      const { project } = await api.createProject(name.trim() || 'Untitled project', { aspect, resolution, fps, fit, ai, edit })
      onCreated(project.id)
    } catch (e) {
      toast.err(errMsg(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal open={open} onClose={onClose} title={step === 0 ? 'New project · format' : 'New project · output & AI'} wide>
      {!cat ? <Spinner /> : step === 0 ? (
        <div className="space-y-4">
          <label className="block">
            <span className="label">Project name</span>
            <input className="input mt-1" autoFocus placeholder="Summer trip" value={name} maxLength={200} onChange={(e) => setName(e.target.value)}
              onKeyDown={(e) => e.key === 'Enter' && setStep(1)} />
          </label>
          <div>
            <span className="label">Aspect ratio</span>
            <div className="mt-1 grid grid-cols-2 gap-2 sm:grid-cols-3">
              {cat.aspects.map((a) => (
                <button key={a.id} type="button" onClick={() => setAspect(a.id)} aria-pressed={aspect === a.id}
                  className={`rounded-md border p-2 text-left transition ${aspect === a.id ? 'border-accent bg-accent/10' : 'border-ink-600 hover:border-ink-500'}`}>
                  {a.ratio ? <AspectShape ratio={a.ratio} active={aspect === a.id} />
                    : <div className={`flex h-12 items-center justify-center text-2xl ${aspect === a.id ? 'text-accent' : 'text-slate-500'}`}>⤢</div>}
                  <div className="text-sm font-medium text-slate-100">{a.ratio ? a.id : 'Original'}</div>
                  <div className="text-[11px] text-slate-400">{a.label}</div>
                </button>
              ))}
            </div>
          </div>
          <div className="flex justify-end gap-2">
            <button className="btn-ghost" onClick={onClose}>Cancel</button>
            <button className="btn-primary" onClick={() => setStep(1)}>Next</button>
          </div>
        </div>
      ) : (
        <div className="space-y-4">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className="block">
              <span className="label">Resolution</span>
              <select className="input mt-1" value={resolution} onChange={(e) => setResolution(e.target.value)}>
                {cat.resolutions.map((r) => {
                  const d = cat.aspects.find((a) => a.id === aspect)?.dims[r.id]
                  return <option key={r.id} value={r.id}>{r.label}{d ? ` — ${d[0]}×${d[1]}` : aspect === 'original' ? ' — original aspect of your clips' : ''}</option>
                })}
              </select>
            </label>
            <label className="block">
              <span className="label">Frame rate</span>
              <select className="input mt-1" value={fps} onChange={(e) => setFps(Number(e.target.value))}>
                {cat.fps.map((f) => <option key={f} value={f}>{f} fps</option>)}
              </select>
            </label>
          </div>
          <div>
            <span className="label">Framing (clips in a different shape than the canvas)</span>
            <div className="mt-1 grid grid-cols-1 gap-2 sm:grid-cols-2">
              {cat.fits.map((f) => (
                <label key={f.id} className={`flex cursor-pointer gap-2 rounded-md border p-2 ${fit === f.id ? 'border-accent bg-accent/10' : 'border-ink-600'}`}>
                  <input type="radio" name="fit" checked={fit === f.id} onChange={() => setFit(f.id)} className="mt-1" />
                  <span><span className="block text-sm text-slate-100">{f.label}</span><span className="text-[11px] text-slate-400">{f.description}</span></span>
                </label>
              ))}
            </div>
          </div>
          <div>
            <span className="label">Video length & duplicates (can be changed later)</span>
            <div className="mt-1"><EditModeFields value={edit} onChange={setEdit} /></div>
          </div>
          <div>
            <span className="label">AI editing (can be changed later)</span>
            <div className="mt-1 grid grid-cols-1 gap-1.5 sm:grid-cols-2">
              {AI_LABELS.map(([k, label, desc]) => (
                <label key={k} className="flex items-start gap-2 text-sm">
                  <input type="checkbox" className="mt-1" checked={!!ai[k]} onChange={(e) => setAi({ ...ai, [k]: e.target.checked })} />
                  <span><span className="text-slate-200">{label}</span><span className="block text-[11px] text-slate-500">{desc}</span></span>
                </label>
              ))}
            </div>
          </div>
          <div className="rounded-md bg-ink-900 p-2 text-xs text-slate-300">
            {name.trim() || 'Untitled project'} · {aspect} · {dims ? `${dims[0]}×${dims[1]}` : resolution} · {fps} fps · {cat.fits.find((f) => f.id === fit)?.label} · {edit.duration_mode === 'videos' ? 'all videos' : 'complete audio'}{edit.dedupe ? ' · no duplicates' : ''}
          </div>
          <div className="flex justify-between gap-2">
            <button className="btn-ghost" onClick={() => setStep(0)}>Back</button>
            <button className="btn-primary" disabled={busy} onClick={create}>{busy ? 'Creating…' : 'Create project'}</button>
          </div>
        </div>
      )}
    </Modal>
  )
}

/** Project for the AI Smart Clip Extractor: only a name is needed. Extracted clips keep the source's own
 *  resolution, frame rate and shape; output/AI-edit settings only matter for a later beat-synced edit, so the
 *  project starts with "Original" aspect (follows the clips) and the defaults – all changeable later. */
export function ExtractProjectDialog({ open, onClose, onCreated }: { open: boolean; onClose: () => void; onCreated: (id: string) => void }) {
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => { if (open) setName('') }, [open])

  async function create() {
    setBusy(true)
    try {
      const { project } = await api.createProject(name.trim() || 'Extracted clips', { aspect: 'original' })
      onCreated(project.id)
    } catch (e) {
      toast.err(errMsg(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal open={open} onClose={onClose} title="Extract clips from a long video">
      <div className="space-y-4">
        <label className="block">
          <span className="label">Project name</span>
          <input className="input mt-1" autoFocus placeholder="Wedding highlights" value={name} maxLength={200}
            onChange={(e) => setName(e.target.value)} onKeyDown={(e) => e.key === 'Enter' && !busy && create()} />
        </label>
        <p className="text-xs text-slate-400">
          Next you import the long video, and AI finds the best short clips. Clips are exported at the source's original
          quality, resolution, frame rate and aspect ratio – no other settings needed. If you later make a beat-synced
          edit from them, its format can be set then.
        </p>
        <div className="flex justify-end gap-2">
          <button className="btn-ghost" onClick={onClose}>Cancel</button>
          <button className="btn-primary" disabled={busy} onClick={create}>{busy ? 'Creating…' : 'Continue →'}</button>
        </div>
      </div>
    </Modal>
  )
}
