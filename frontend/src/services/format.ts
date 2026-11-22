export function fmtTime(t: number | null | undefined, frac = true): string {
  if (t == null || !isFinite(t)) return '–'
  const neg = t < 0
  t = Math.abs(t)
  const m = Math.floor(t / 60)
  const s = t - m * 60
  const ss = frac ? s.toFixed(2).padStart(5, '0') : Math.floor(s).toString().padStart(2, '0')
  return `${neg ? '-' : ''}${m}:${ss}`
}

export function fmtBytes(n: number | null | undefined): string {
  if (n == null) return '–'
  const u = ['B', 'KB', 'MB', 'GB', 'TB']
  let i = 0
  let v = n
  while (v >= 1024 && i < u.length - 1) {
    v /= 1024
    i++
  }
  return `${v >= 100 || i === 0 ? v.toFixed(0) : v.toFixed(1)} ${u[i]}`
}

export function fmtDate(s: string | null | undefined): string {
  if (!s) return '–'
  const d = new Date(s)
  return d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
}

export function pct(x: number | null | undefined, digits = 0): string {
  if (x == null) return '–'
  return `${(x * 100).toFixed(digits)}%`
}

export const VARIANT_LABEL: Record<string, string> = { cinematic: 'Cinematic', balanced: 'Balanced', energetic: 'Energetic' }

const PALETTE = ['#7c5cff', '#22d3ee', '#f472b6', '#34d399', '#f5b14c', '#60a5fa', '#fb7185', '#a3e635', '#c084fc', '#2dd4bf', '#fbbf24', '#818cf8']
export function colorFor(key: string, index?: number): string {
  if (index != null) return PALETTE[index % PALETTE.length]
  let h = 0
  for (let i = 0; i < key.length; i++) h = (h * 31 + key.charCodeAt(i)) >>> 0
  return PALETTE[h % PALETTE.length]
}

export function errMsg(e: unknown): string {
  return e instanceof Error ? e.message : String(e)
}
