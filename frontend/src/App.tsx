import { useEffect, useState } from 'react'
import { BrowserRouter, Link, Navigate, NavLink, Outlet, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { api, setUnauthorizedHandler } from './services/api'
import { events } from './services/ws'
import { errMsg } from './services/format'
import { useAuth } from './store/authStore'
import { toast } from './store/toastStore'
import { Modal, Spinner, Toasts } from './components/ui'
import { LoginPage } from './pages/LoginPage'
import { DashboardPage } from './pages/DashboardPage'
import { ProjectLayout } from './pages/ProjectLayout'
import { UploadPage } from './pages/UploadPage'
import { ExtractPage } from './pages/ExtractPage'
import { AnalysisPage } from './pages/AnalysisPage'
import { ComparePage } from './pages/ComparePage'
import { EditorPage } from './pages/EditorPage'
import { AdminPage } from './pages/AdminPage'

function RequireAuth({ admin }: { admin?: boolean }) {
  const { user, checked } = useAuth()
  const loc = useLocation()
  if (!checked) return <div className="flex h-full items-center justify-center"><Spinner /></div>
  if (!user) return <Navigate to="/login" replace state={{ from: loc.pathname }} />
  if (admin && user.role !== 'admin') return <Navigate to="/" replace />
  return <Outlet />
}

function PasswordDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [cur, setCur] = useState('')
  const [next, setNext] = useState('')
  return (
    <Modal open={open} onClose={onClose} title="Change password">
      <form className="space-y-3" onSubmit={async (e) => {
        e.preventDefault()
        try {
          await api.changePassword(cur, next)
          toast.ok('Password changed')
          setCur(''); setNext(''); onClose()
        } catch (err) { toast.err(errMsg(err)) }
      }}>
        <input className="input" type="password" placeholder="Current password" value={cur} onChange={(e) => setCur(e.target.value)} autoComplete="current-password" />
        <input className="input" type="password" placeholder="New password (min 6)" value={next} onChange={(e) => setNext(e.target.value)} minLength={6} autoComplete="new-password" />
        <div className="flex justify-end"><button className="btn-primary" disabled={!cur || next.length < 6}>Save</button></div>
      </form>
    </Modal>
  )
}

function Shell() {
  const { user, logout } = useAuth()
  const nav = useNavigate()
  const [pw, setPw] = useState(false)
  const [online, setOnline] = useState(events.connected)
  useEffect(() => {
    events.start()
    const off = events.onStatus(setOnline)
    return () => { off() }
  }, [])
  return (
    <div className="flex h-full flex-col">
      <header className="flex h-11 shrink-0 items-center gap-4 border-b border-ink-700 bg-ink-900 px-3">
        <Link to="/" className="flex items-center gap-2 font-semibold text-slate-100">
          <span className="flex h-6 w-6 items-center justify-center rounded bg-accent text-xs">♪</span>
          <span className="hidden sm:inline">BeatSync</span>
        </Link>
        <nav className="flex gap-1 text-sm">
          <NavLink to="/" end className={({ isActive }) => `rounded px-2 py-1 ${isActive ? 'bg-ink-700 text-white' : 'text-slate-400 hover:text-white'}`}>Projects</NavLink>
          {user?.role === 'admin' && (
            <NavLink to="/admin" className={({ isActive }) => `rounded px-2 py-1 ${isActive ? 'bg-ink-700 text-white' : 'text-slate-400 hover:text-white'}`}>Admin</NavLink>
          )}
        </nav>
        <div className="ml-auto flex items-center gap-3 text-xs">
          <span className={`flex items-center gap-1 ${online ? 'text-emerald-400' : 'text-slate-500'}`} title="Live updates connection">
            <span className={`h-2 w-2 rounded-full ${online ? 'bg-emerald-400' : 'bg-slate-500'}`} /> {online ? 'live' : 'offline'}
          </span>
          <button className="text-slate-300 hover:text-white" onClick={() => setPw(true)}>{user?.username}</button>
          <button className="btn-ghost btn-sm" onClick={async () => { await logout(); events.stop(); nav('/login') }}>Sign out</button>
        </div>
      </header>
      <main className="min-h-0 flex-1 overflow-auto"><Outlet /></main>
      <PasswordDialog open={pw} onClose={() => setPw(false)} />
    </div>
  )
}

export default function App() {
  const check = useAuth((s) => s.check)
  useEffect(() => {
    setUnauthorizedHandler(() => useAuth.getState().clear())
    void check()
  }, [check])
  return (
    <BrowserRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route element={<RequireAuth />}>
          <Route element={<Shell />}>
            <Route path="/" element={<DashboardPage />} />
            <Route path="/projects/:projectId" element={<ProjectLayout />}>
              <Route index element={<Navigate to="upload" replace />} />
              <Route path="upload" element={<UploadPage />} />
              <Route path="extract" element={<ExtractPage />} />
              <Route path="analysis" element={<AnalysisPage />} />
              <Route path="compare" element={<ComparePage />} />
              <Route path="editor" element={<EditorPage />} />
            </Route>
            <Route element={<RequireAuth admin />}>
              <Route path="/admin" element={<AdminPage />} />
            </Route>
          </Route>
        </Route>
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
      <Toasts />
    </BrowserRouter>
  )
}
