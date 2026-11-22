import { create } from 'zustand'

export interface Toast {
  id: number
  kind: 'info' | 'success' | 'error'
  text: string
}

interface ToastState {
  toasts: Toast[]
  push: (kind: Toast['kind'], text: string) => void
  dismiss: (id: number) => void
}

let seq = 1
export const useToasts = create<ToastState>((set, get) => ({
  toasts: [],
  push(kind, text) {
    const id = seq++
    set({ toasts: [...get().toasts.slice(-4), { id, kind, text }] })
    setTimeout(() => get().dismiss(id), kind === 'error' ? 7000 : 3500)
  },
  dismiss(id) {
    set({ toasts: get().toasts.filter((t) => t.id !== id) })
  },
}))

export const toast = {
  info: (t: string) => useToasts.getState().push('info', t),
  ok: (t: string) => useToasts.getState().push('success', t),
  err: (t: string) => useToasts.getState().push('error', t),
}
