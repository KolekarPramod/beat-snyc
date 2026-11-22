import { create } from 'zustand'
import { api } from '../services/api'
import type { User } from '../services/types'

interface AuthState {
  user: User | null
  checked: boolean
  check: () => Promise<void>
  login: (u: string, p: string) => Promise<void>
  logout: () => Promise<void>
  clear: () => void
}

export const useAuth = create<AuthState>((set) => ({
  user: null,
  checked: false,
  async check() {
    try {
      const { user } = await api.me()
      set({ user, checked: true })
    } catch {
      set({ user: null, checked: true })
    }
  },
  async login(u, p) {
    const { user } = await api.login(u, p)
    set({ user, checked: true })
  },
  async logout() {
    try {
      await api.logout()
    } finally {
      set({ user: null })
    }
  },
  clear() {
    set({ user: null, checked: true })
  },
}))
