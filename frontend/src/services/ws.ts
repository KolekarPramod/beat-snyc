import type { WsEvent } from './types'

type Listener = (e: WsEvent) => void

/** Auto-reconnecting WebSocket for live job/analysis/render events. */
class EventSocket {
  private ws: WebSocket | null = null
  private listeners = new Set<Listener>()
  private subs = new Map<string, number>()
  private retry = 0
  private timer: number | null = null
  private wanted = false
  connected = false
  private statusListeners = new Set<(c: boolean) => void>()

  start() {
    this.wanted = true
    if (!this.ws) this.open()
  }

  stop() {
    this.wanted = false
    if (this.timer) window.clearTimeout(this.timer)
    this.ws?.close()
    this.ws = null
  }

  private open() {
    const proto = location.protocol === 'https:' ? 'wss' : 'ws'
    const ws = new WebSocket(`${proto}://${location.host}/ws`)
    this.ws = ws
    ws.onopen = () => {
      this.retry = 0
      this.setConnected(true)
      for (const pid of this.subs.keys()) ws.send(JSON.stringify({ action: 'subscribe', project_id: pid }))
    }
    ws.onmessage = (m) => {
      try {
        const ev = JSON.parse(m.data) as WsEvent
        this.listeners.forEach((l) => l(ev))
      } catch {
        /* ignore malformed */
      }
    }
    ws.onclose = () => {
      this.ws = null
      this.setConnected(false)
      if (!this.wanted) return
      const delay = Math.min(15000, 500 * 2 ** this.retry++)
      this.timer = window.setTimeout(() => this.open(), delay)
    }
    ws.onerror = () => ws.close()
  }

  private setConnected(c: boolean) {
    this.connected = c
    this.statusListeners.forEach((l) => l(c))
  }

  onStatus(fn: (c: boolean) => void) {
    this.statusListeners.add(fn)
    return () => this.statusListeners.delete(fn)
  }

  subscribe(projectId: string) {
    this.subs.set(projectId, (this.subs.get(projectId) || 0) + 1)
    if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify({ action: 'subscribe', project_id: projectId }))
    return () => {
      const n = (this.subs.get(projectId) || 1) - 1
      if (n <= 0) {
        this.subs.delete(projectId)
        if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify({ action: 'unsubscribe', project_id: projectId }))
      } else this.subs.set(projectId, n)
    }
  }

  on(fn: Listener) {
    this.listeners.add(fn)
    return () => {
      this.listeners.delete(fn)
    }
  }
}

export const events = new EventSocket()
