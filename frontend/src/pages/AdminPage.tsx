import { useCallback, useEffect, useState } from 'react'
import { api, urls, type AdminFeedback, type AdminSystem } from '../services/api'
import type { Job, User } from '../services/types'
import { errMsg, fmtBytes, fmtDate, VARIANT_LABEL } from '../services/format'
import { toast } from '../store/toastStore'
import { useAuth } from '../store/authStore'
import { LineChart, ProgressBar, QR, Spinner, StatusBadge } from '../components/ui'

type Tab = 'testers' | 'jobs' | 'system' | 'storage' | 'feedback'

function Testers() {
  const me = useAuth((s) => s.user)
  const [users, setUsers] = useState<User[]>([])
  const [form, setForm] = useState({ username: '', password: '', role: 'tester', quota: 50 })
  const load = useCallback(() => api.adminUsers().then((r) => setUsers(r.users)).catch((e) => toast.err(errMsg(e))), [])
  useEffect(() => { void load() }, [load])

  async function create(e: React.FormEvent) {
    e.preventDefault()
    try {
      await api.adminCreateUser({ username: form.username.trim().toLowerCase(), password: form.password, role: form.role, storage_quota_gb: form.quota })
      toast.ok(`Account ${form.username} created`)
      setForm({ ...form, username: '', password: '' })
      void load()
    } catch (ex) { toast.err(errMsg(ex)) }
  }
  async function upd(u: User, b: Record<string, unknown>, msg: string) {
    try { await api.adminUpdateUser(u.id, b); toast.ok(msg); void load() } catch (e) { toast.err(errMsg(e)) }
  }

  return (
    <div className="space-y-4">
      <form onSubmit={create} className="panel grid gap-2 p-3 sm:grid-cols-5">
        <input className="input" placeholder="username (a-z, 0-9, . _ -)" value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} pattern="[a-zA-Z0-9][a-zA-Z0-9_.\-]{1,31}" required />
        <input className="input" placeholder="initial password (min 6)" type="text" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} minLength={6} required />
        <select className="input" value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value })}><option value="tester">Tester</option><option value="admin">Admin</option></select>
        <label className="flex items-center gap-2 text-xs text-slate-400">Quota <input className="input" type="number" min={1} value={form.quota} onChange={(e) => setForm({ ...form, quota: Number(e.target.value) })} /> GB</label>
        <button className="btn-primary">Create account</button>
      </form>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[760px] text-left text-sm">
          <thead className="text-xs text-slate-400"><tr className="border-b border-ink-700"><th className="py-2">User</th><th>Role</th><th>Status</th><th>Projects</th><th>Storage</th><th>Last login</th><th /></tr></thead>
          <tbody>
            {users.map((u) => (
              <tr key={u.id} className="border-b border-ink-800">
                <td className="py-2 text-slate-100">{u.username}</td>
                <td>{u.role}</td>
                <td><StatusBadge status={u.is_active ? 'ready' : 'cancelled'} /></td>
                <td>{u.projects}</td>
                <td className="w-48"><div className="text-xs text-slate-400">{fmtBytes(u.storage_used_bytes)} / {fmtBytes(u.storage_quota_bytes)}</div>
                  <ProgressBar value={u.storage_used_bytes / Math.max(1, u.storage_quota_bytes)} /></td>
                <td className="text-xs text-slate-400">{fmtDate(u.last_login)}</td>
                <td className="space-x-1 whitespace-nowrap text-right">
                  <button className="btn-ghost btn-sm" onClick={() => { const p = prompt(`New password for ${u.username} (min 6)`); if (p) void upd(u, { password: p }, 'Password reset – existing sessions signed out') }}>Reset password</button>
                  <button className="btn-ghost btn-sm" onClick={() => { const q = prompt('Storage quota in GB', String(Math.round(u.storage_quota_bytes / 1024 ** 3))); if (q) void upd(u, { storage_quota_gb: Number(q) }, 'Quota updated') }}>Quota</button>
                  {u.id !== me?.id && <button className="btn-ghost btn-sm" onClick={() => upd(u, { is_active: !u.is_active }, u.is_active ? 'Account disabled' : 'Account enabled')}>{u.is_active ? 'Disable' : 'Enable'}</button>}
                  {u.id !== me?.id && <button className="btn-danger btn-sm" onClick={async () => {
                    const c = prompt(`Type ${u.username} to permanently delete the account and ALL its projects and files`)
                    if (c !== u.username) return
                    try { await api.adminDeleteUser(u.id, u.username); toast.ok('Account deleted'); void load() } catch (e) { toast.err(errMsg(e)) }
                  }}>Delete</button>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

function Jobs() {
  const [status, setStatus] = useState('failed')
  const [data, setData] = useState<{ jobs: Job[]; queues: Record<string, Record<string, number>> } | null>(null)
  const load = useCallback(() => api.adminJobs(status).then(setData).catch((e) => toast.err(errMsg(e))), [status])
  useEffect(() => { void load(); const t = setInterval(load, 5000); return () => clearInterval(t) }, [load])
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-2">
        {data && Object.entries(data.queues).map(([q, c]) => (
          <div key={q} className="panel px-3 py-2 text-xs"><div className="label">{q}</div><div className="text-slate-200">{c.running ?? 0} running · {c.queued ?? 0} queued</div></div>
        ))}
        <select className="input ml-auto w-40" value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="failed">Failed</option><option value="running,queued">Active</option><option value="cancelled">Cancelled</option><option value="all">All (latest)</option>
        </select>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[760px] text-left text-xs">
          <thead className="text-slate-400"><tr className="border-b border-ink-700"><th className="py-2">When</th><th>Tester</th><th>Kind</th><th>Status</th><th>Attempts</th><th>Error / message</th><th /></tr></thead>
          <tbody>
            {data?.jobs.map((j) => (
              <tr key={j.id} className="border-b border-ink-800 align-top">
                <td className="py-1.5 whitespace-nowrap">{new Date(j.created_at * 1000).toLocaleString()}</td>
                <td>{j.username}</td><td>{j.kind}</td><td><StatusBadge status={j.status} /></td><td>{j.attempts}/{j.max_attempts}</td>
                <td className="max-w-md break-words text-slate-400">{j.error || j.message}</td>
                <td className="whitespace-nowrap text-right">
                  {(j.status === 'failed' || j.status === 'cancelled') && <button className="btn-ghost btn-sm" onClick={async () => { await api.adminRetry(j.id); void load() }}>Retry</button>}
                  {(j.status === 'running' || j.status === 'queued') && <button className="btn-ghost btn-sm" onClick={async () => { await api.adminCancel(j.id); void load() }}>Cancel</button>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {data && !data.jobs.length && <div className="p-4 text-sm text-slate-500">No jobs in this state.</div>}
      </div>
    </div>
  )
}

function System() {
  const [s, setS] = useState<AdminSystem | null>(null)
  useEffect(() => {
    const load = () => api.adminSystem(6).then(setS).catch((e) => toast.err(errMsg(e)))
    void load()
    const t = setInterval(load, 5000)
    return () => clearInterval(t)
  }, [])
  if (!s) return <Spinner />
  const c = s.current
  const pts = (k: keyof AdminSystem['samples'][number]) => s.samples.map((x) => [x.ts, (x[k] as number | null) ?? null] as [number, number | null])
  const card = (title: string, value: string, sub: string, frac?: number) => (
    <div className="panel space-y-1 p-3">
      <div className="label">{title}</div><div className="text-xl font-semibold text-white">{value}</div><div className="text-xs text-slate-400">{sub}</div>
      {frac != null && <ProgressBar value={frac} tone={frac > 0.85 ? 'red' : frac > 0.6 ? 'amber' : 'green'} />}
    </div>
  )
  return (
    <div className="space-y-4">
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        {card('CPU', `${c.cpu.toFixed(0)}%`, `${c.cpu_count} cores · load ${c.load_avg.map((x) => x.toFixed(1)).join(' ')}`, c.cpu / 100)}
        {card('RAM', `${c.ram.toFixed(0)}%`, `${c.ram_used_gb} / ${c.ram_total_gb} GB · worker ${c.worker_rss_mb} MB`, c.ram / 100)}
        {card('GPU', c.gpu ? `${c.gpu.util ?? 0}%` : 'n/a', c.gpu ? `${c.gpu.name} · enc ${c.gpu.enc_util ?? 0}% · ${c.gpu.mem_used_mb}/${c.gpu.mem_total_mb} MB · ${c.gpu.temp_c}°C` : 'No NVIDIA GPU detected',
          c.gpu ? (c.gpu.util ?? 0) / 100 : undefined)}
        {card('Disk free', `${c.disk_free_gb.toFixed(0)} GB`, `of ${c.disk_total_gb.toFixed(0)} GB · min ${s.limits.min_free_disk_gb} GB`, 1 - c.disk_free_gb / Math.max(1, c.disk_total_gb))}
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        <div className="panel p-3"><div className="label mb-2">CPU / RAM % (6 h)</div>
          <LineChart yMax={100} unit="%" series={[{ name: 'CPU', color: '#7c5cff', points: pts('cpu') }, { name: 'RAM', color: '#22d3ee', points: pts('ram') }]} /></div>
        <div className="panel p-3"><div className="label mb-2">GPU % (6 h)</div>
          <LineChart yMax={100} unit="%" series={[{ name: 'GPU', color: '#34d399', points: pts('gpu_util') }, { name: 'NVENC', color: '#f5b14c', points: pts('gpu_enc_util') }]} /></div>
      </div>
      <div className="grid gap-4 lg:grid-cols-3">
        <div className="panel space-y-1 p-3 text-sm">
          <div className="label">Encoders</div>
          <div>H.264 NVENC: {s.encoders.h264_nvenc ? '✅ available' : '— CPU fallback'}</div>
          <div>HEVC NVENC: {s.encoders.hevc_nvenc ? '✅ available' : '— CPU fallback'}</div>
          <div className="label pt-2">Limits</div>
          <div className="text-xs text-slate-400">{Object.entries(s.limits).map(([k, v]) => `${k}=${v}`).join(' · ')}</div>
        </div>
        <div className="panel p-3 text-sm">
          <div className="label mb-1">Active FFmpeg processes ({c.ffmpeg.length})</div>
          {c.ffmpeg.map((f) => <div key={f.pid} className="font-mono text-xs text-slate-300">pid {f.pid} · {f.rss_mb} MB · {f.age_s.toFixed(0)}s</div>)}
          {!c.ffmpeg.length && <div className="text-xs text-slate-500">none</div>}
        </div>
        <div className="panel flex gap-3 p-3 text-sm">
          {s.access_urls.lan[0] && <QR text={s.access_urls.lan[0]} size={100} />}
          <div><div className="label mb-1">Tester access URLs</div>
            {s.access_urls.lan.map((u) => <div key={u} className="font-mono text-accent-soft">{u}</div>)}
            <div className="font-mono text-xs text-slate-500">{s.access_urls.local}</div></div>
        </div>
      </div>
    </div>
  )
}

function Storage() {
  const [d, setD] = useState<Awaited<ReturnType<typeof api.adminStorage>> | null>(null)
  const load = useCallback(() => api.adminStorage().then(setD).catch((e) => toast.err(errMsg(e))), [])
  useEffect(() => { void load() }, [load])
  if (!d) return <Spinner />
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-4 text-sm text-slate-300">
        <span>Disk free: <b>{d.disk_free_gb} GB</b></span><span>Temp files: {fmtBytes(d.tmp_bytes)}</span><span>Partial uploads: {fmtBytes(d.uploads_bytes)}</span>
        <button className="btn-ghost btn-sm ml-auto" onClick={async () => { await api.adminJanitor(); toast.info('Cleanup queued'); setTimeout(load, 3000) }}>Run cleanup now</button>
      </div>
      {d.users.map((u) => (
        <div key={u.user_id} className="panel p-3">
          <div className="flex justify-between text-sm"><span className="text-slate-100">{u.username}</span><span className="text-slate-400">{fmtBytes(u.used_bytes)} of {fmtBytes(u.quota_bytes)}</span></div>
          <ProgressBar className="mt-1" value={u.used_bytes / Math.max(1, u.quota_bytes)} tone={u.used_bytes / u.quota_bytes > 0.9 ? 'red' : 'accent'} />
        </div>
      ))}
    </div>
  )
}

function Feedback() {
  const [d, setD] = useState<AdminFeedback | null>(null)
  useEffect(() => { api.adminFeedback().then(setD).catch((e) => toast.err(errMsg(e))) }, [])
  if (!d) return <Spinner />
  const dims = ['auto_quality', 'beat_sync', 'clip_selection', 'transitions', 'overall'] as const
  const row = (name: string, a: AdminFeedback['overall']) => (
    <tr key={name} className="border-b border-ink-800"><td className="py-1.5 text-slate-100">{name}</td><td>{a.count}</td>
      {dims.map((k) => <td key={k} className={a[k] != null && a[k]! >= 4 ? 'text-emerald-300' : a[k] != null && a[k]! < 3 ? 'text-rose-300' : ''}>{a[k]?.toFixed(2) ?? '–'}</td>)}</tr>
  )
  const head = <thead className="text-xs text-slate-400"><tr className="border-b border-ink-700"><th className="py-2" /><th>n</th><th>Auto quality</th><th>Beat sync</th><th>Clip selection</th><th>Transitions</th><th>Overall</th></tr></thead>
  return (
    <div className="space-y-4">
      <div className="flex justify-end"><a className="btn-ghost btn-sm" href={urls.feedbackCsv}>Download CSV</a></div>
      <div className="grid gap-4 lg:grid-cols-2">
        <div className="panel overflow-x-auto p-3"><div className="label mb-2">By edit style</div>
          <table className="w-full text-left text-sm">{head}<tbody>{row('All', d.overall)}{Object.entries(d.by_variant).map(([k, a]) => row(VARIANT_LABEL[k] || k, a))}</tbody></table></div>
        <div className="panel overflow-x-auto p-3"><div className="label mb-2">By tester</div>
          <table className="w-full text-left text-sm">{head}<tbody>{Object.entries(d.by_tester).map(([k, a]) => row(k, a))}</tbody></table></div>
      </div>
      <div className="space-y-2">
        {d.items.map((f) => (
          <div key={f.id} className="panel p-3 text-sm">
            <div className="flex flex-wrap justify-between gap-2 text-xs text-slate-400">
              <span><b className="text-slate-200">{f.username}</b> · {f.project_name} · {f.candidate_variant ? VARIANT_LABEL[f.candidate_variant] : 'edited timeline'}</span>
              <span>{fmtDate(f.created_at)}</span>
            </div>
            <div className="mt-1 flex flex-wrap gap-3 text-xs">{dims.map((k) => <span key={k}>{k.replace('_', ' ')}: <b className="text-beat">{f.ratings[k]}</b></span>)}</div>
            {f.comment && <div className="mt-1 text-slate-300">“{f.comment}”</div>}
          </div>
        ))}
        {!d.items.length && <div className="text-sm text-slate-500">No feedback yet.</div>}
      </div>
    </div>
  )
}

export function AdminPage() {
  const [tab, setTab] = useState<Tab>('testers')
  const tabs: [Tab, string][] = [['testers', 'Tester accounts'], ['jobs', 'Jobs'], ['system', 'Resources'], ['storage', 'Storage'], ['feedback', 'Feedback']]
  return (
    <div className="mx-auto max-w-7xl space-y-4 p-4 sm:p-6">
      <h1 className="text-xl font-semibold text-white">Administration</h1>
      <div className="flex flex-wrap gap-1 border-b border-ink-700">
        {tabs.map(([t, l]) => (
          <button key={t} onClick={() => setTab(t)} className={`-mb-px border-b-2 px-3 py-2 text-sm ${tab === t ? 'border-accent text-white' : 'border-transparent text-slate-400 hover:text-white'}`}>{l}</button>
        ))}
      </div>
      {tab === 'testers' && <Testers />}
      {tab === 'jobs' && <Jobs />}
      {tab === 'system' && <System />}
      {tab === 'storage' && <Storage />}
      {tab === 'feedback' && <Feedback />}
    </div>
  )
}
