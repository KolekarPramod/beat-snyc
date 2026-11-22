import { useEffect, useRef, useState, type ReactNode } from 'react'
import QRCode from 'qrcode'
import { useToasts } from '../store/toastStore'

export function Modal({ open, onClose, title, children, wide }: { open: boolean; onClose: () => void; title: string; children: ReactNode; wide?: boolean }) {
  useEffect(() => {
    if (!open) return
    const h = (e: KeyboardEvent) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', h)
    return () => window.removeEventListener('keydown', h)
  }, [open, onClose])
  if (!open) return null
  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/60 p-4 pt-[8vh]" onMouseDown={onClose}>
      <div className={`panel w-full ${wide ? 'max-w-3xl' : 'max-w-lg'} shadow-2xl`} onMouseDown={(e) => e.stopPropagation()} role="dialog" aria-label={title}>
        <div className="flex items-center justify-between border-b border-ink-700 px-4 py-3">
          <h2 className="text-sm font-semibold text-slate-100">{title}</h2>
          <button className="text-slate-400 hover:text-white" onClick={onClose} aria-label="Close">✕</button>
        </div>
        <div className="p-4">{children}</div>
      </div>
    </div>
  )
}

export function ProgressBar({ value, tone = 'accent', className = '' }: { value: number; tone?: 'accent' | 'green' | 'red' | 'amber'; className?: string }) {
  const color = { accent: 'bg-accent', green: 'bg-emerald-500', red: 'bg-rose-500', amber: 'bg-amber-400' }[tone]
  return (
    <div className={`h-1.5 w-full overflow-hidden rounded bg-ink-700 ${className}`}>
      <div className={`h-full ${color} transition-[width] duration-300`} style={{ width: `${Math.max(0, Math.min(100, value * 100))}%` }} />
    </div>
  )
}

const STATUS_STYLE: Record<string, string> = {
  done: 'bg-emerald-500/15 text-emerald-300', succeeded: 'bg-emerald-500/15 text-emerald-300', analyzed: 'bg-emerald-500/15 text-emerald-300',
  ready: 'bg-sky-500/15 text-sky-300', rendered: 'bg-emerald-500/15 text-emerald-300', editing: 'bg-accent/20 text-accent-soft',
  running: 'bg-amber-500/15 text-amber-300', processing: 'bg-amber-500/15 text-amber-300', analyzing: 'bg-amber-500/15 text-amber-300',
  rendering: 'bg-amber-500/15 text-amber-300', uploading: 'bg-amber-500/15 text-amber-300', queued: 'bg-slate-500/20 text-slate-300',
  uploaded: 'bg-slate-500/20 text-slate-300', failed: 'bg-rose-500/15 text-rose-300', error: 'bg-rose-500/15 text-rose-300',
  cancelled: 'bg-slate-600/30 text-slate-400', empty: 'bg-slate-600/30 text-slate-400', needs_media: 'bg-slate-600/30 text-slate-300',
}
export function StatusBadge({ status }: { status: string }) {
  return <span className={`chip ${STATUS_STYLE[status] || 'bg-ink-700 text-slate-300'}`}>{status.replace('_', ' ')}</span>
}

export function Toasts() {
  const { toasts, dismiss } = useToasts()
  return (
    <div className="pointer-events-none fixed bottom-4 right-4 z-[60] flex w-80 flex-col gap-2">
      {toasts.map((t) => (
        <div key={t.id} onClick={() => dismiss(t.id)}
          className={`pointer-events-auto cursor-pointer rounded-md border px-3 py-2 text-sm shadow-lg ${
            t.kind === 'error' ? 'border-rose-500/40 bg-rose-950/90 text-rose-100' : t.kind === 'success' ? 'border-emerald-500/40 bg-emerald-950/90 text-emerald-100' : 'border-ink-600 bg-ink-800/95 text-slate-100'}`}>
          {t.text}
        </div>
      ))}
    </div>
  )
}

export function QR({ text, size = 120 }: { text: string; size?: number }) {
  const ref = useRef<HTMLCanvasElement>(null)
  useEffect(() => {
    if (ref.current) void QRCode.toCanvas(ref.current, text, { width: size, margin: 1, color: { dark: '#0b0d11', light: '#ffffff' } })
  }, [text, size])
  return <canvas ref={ref} className="rounded" />
}

export function Stars({ value, onChange, label }: { value: number; onChange: (v: number) => void; label: string }) {
  return (
    <div className="flex items-center justify-between gap-3">
      <span className="text-sm text-slate-300">{label}</span>
      <div className="flex gap-0.5" role="radiogroup" aria-label={label}>
        {[1, 2, 3, 4, 5].map((n) => (
          <button key={n} type="button" aria-label={`${n} of 5`} onClick={() => onChange(n)}
            className={`h-7 w-7 rounded text-lg leading-none ${n <= value ? 'text-beat' : 'text-ink-500 hover:text-slate-400'}`}>★</button>
        ))}
      </div>
    </div>
  )
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="flex flex-col items-center justify-center rounded-lg border border-dashed border-ink-600 p-10 text-center">
      <div className="text-sm font-medium text-slate-200">{title}</div>
      {children && <div className="mt-2 text-sm text-slate-400">{children}</div>}
    </div>
  )
}

export function Spinner({ className = '' }: { className?: string }) {
  return <span className={`inline-block h-4 w-4 animate-spin rounded-full border-2 border-slate-500 border-t-accent ${className}`} />
}

/** Simple multi-series SVG line chart (no external chart lib). */
export function LineChart({ series, height = 120, yMax, unit = '' }: {
  series: { name: string; color: string; points: [number, number | null][] }[]; height?: number; yMax?: number; unit?: string
}) {
  const [w, setW] = useState(600)
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const el = ref.current
    if (!el) return
    const ro = new ResizeObserver(() => setW(el.clientWidth))
    ro.observe(el)
    return () => ro.disconnect()
  }, [])
  const all = series.flatMap((s) => s.points)
  const xs = all.map((p) => p[0])
  const x0 = Math.min(...xs)
  const x1 = Math.max(...xs)
  const ymax = yMax ?? Math.max(1, ...all.map((p) => p[1] ?? 0))
  const pad = 4
  const sx = (x: number) => pad + ((x - x0) / Math.max(1e-9, x1 - x0)) * (w - 2 * pad)
  const sy = (y: number) => height - pad - (y / ymax) * (height - 2 * pad)
  return (
    <div ref={ref} className="w-full">
      {all.length < 2 ? (
        <div className="flex items-center justify-center text-xs text-slate-500" style={{ height }}>Collecting samples…</div>
      ) : (
        <svg width={w} height={height} className="block">
          {[0.25, 0.5, 0.75].map((f) => (
            <line key={f} x1={0} x2={w} y1={sy(ymax * f)} y2={sy(ymax * f)} stroke="#232835" strokeDasharray="3 3" />
          ))}
          {series.map((s) => (
            <polyline key={s.name} fill="none" stroke={s.color} strokeWidth={1.6}
              points={s.points.filter((p) => p[1] != null).map((p) => `${sx(p[0])},${sy(p[1] as number)}`).join(' ')} />
          ))}
          <text x={w - 4} y={12} textAnchor="end" className="fill-slate-500 text-[10px]">{ymax.toFixed(0)}{unit}</text>
        </svg>
      )}
      <div className="mt-1 flex flex-wrap gap-3 text-[11px] text-slate-400">
        {series.map((s) => (
          <span key={s.name} className="flex items-center gap-1"><span className="h-2 w-2 rounded-full" style={{ background: s.color }} />{s.name}</span>
        ))}
      </div>
    </div>
  )
}
