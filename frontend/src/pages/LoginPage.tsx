import { useState } from 'react'
import { Navigate, useLocation, useNavigate } from 'react-router-dom'
import { useAuth } from '../store/authStore'
import { errMsg } from '../services/format'

export function LoginPage() {
  const { user, login } = useAuth()
  const nav = useNavigate()
  const loc = useLocation() as { state?: { from?: string } }
  const [u, setU] = useState('')
  const [p, setP] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  if (user) return <Navigate to={loc.state?.from || '/'} replace />
  return (
    <div className="flex min-h-full items-center justify-center p-4">
      <form className="panel w-full max-w-sm space-y-4 p-6" onSubmit={async (e) => {
        e.preventDefault()
        setBusy(true)
        setErr('')
        try {
          await login(u.trim(), p)
          nav(loc.state?.from || '/', { replace: true })
        } catch (ex) {
          setErr(errMsg(ex))
        } finally {
          setBusy(false)
        }
      }}>
        <div className="flex items-center gap-2">
          <span className="flex h-9 w-9 items-center justify-center rounded-lg bg-accent text-lg">♪</span>
          <div>
            <div className="text-lg font-semibold text-white">BeatSync Editor</div>
            <div className="text-xs text-slate-400">Music-synchronized video editing</div>
          </div>
        </div>
        <label className="block"><span className="label">Username</span>
          <input className="input mt-1" value={u} onChange={(e) => setU(e.target.value)} autoComplete="username" autoCapitalize="none" autoFocus /></label>
        <label className="block"><span className="label">Password</span>
          <input className="input mt-1" type="password" value={p} onChange={(e) => setP(e.target.value)} autoComplete="current-password" /></label>
        {err && <div className="rounded bg-rose-500/10 px-3 py-2 text-sm text-rose-300">{err}</div>}
        <button className="btn-primary w-full" disabled={busy || !u || !p}>{busy ? 'Signing in…' : 'Sign in'}</button>
        <p className="text-center text-xs text-slate-500">Accounts are created by the administrator.</p>
      </form>
    </div>
  )
}
