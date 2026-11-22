"""WebSocket event hub: tails the ``job_events`` table and fans out per user.

Workers run in other processes, so events travel through SQLite. A single
daemon thread tails the table and delivers each event only to sockets that
are authenticated as the event's owner and subscribed to the event's project.
Sends are scheduled onto the event loop that owns each socket.
"""
from __future__ import annotations

import asyncio
import logging
import threading
from dataclasses import dataclass, field

from fastapi import WebSocket
from sqlalchemy import func, select

from app.core.db import session_scope
from app.models import JobEvent

log = logging.getLogger(__name__)


@dataclass
class Client:
    ws: WebSocket
    user_id: str
    loop: asyncio.AbstractEventLoop
    projects: set[str] = field(default_factory=set)


class EventHub:
    def __init__(self, poll_interval: float = 0.3) -> None:
        self.clients: dict[int, Client] = {}
        self._lock = threading.Lock()
        self.last_id = 0
        self.poll_interval = poll_interval
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    async def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self.last_id = self._max_id()
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="event-hub", daemon=True)
        self._thread.start()

    async def stop(self) -> None:
        """No-op: the tailer is a daemon thread shared by all app instances in the process."""
        return None

    def register(self, ws: WebSocket, user_id: str) -> Client:
        c = Client(ws, user_id, asyncio.get_running_loop())
        with self._lock:
            self.clients[id(ws)] = c
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="event-hub", daemon=True)
            self._thread.start()
        return c

    def unregister(self, ws: WebSocket) -> None:
        with self._lock:
            self.clients.pop(id(ws), None)

    @staticmethod
    def _max_id() -> int:
        with session_scope() as db:
            return int(db.scalar(select(func.coalesce(func.max(JobEvent.id), 0))) or 0)

    @staticmethod
    def _fetch(after: int) -> list[tuple[int, str, str | None, dict]]:
        with session_scope() as db:
            rows = db.scalars(select(JobEvent).where(JobEvent.id > after).order_by(JobEvent.id).limit(1000)).all()
            return [(r.id, r.user_id, r.project_id, r.payload) for r in rows]

    def _run(self) -> None:
        while not self._stop.wait(self.poll_interval):
            try:
                # always advance through events; recipients are resolved at delivery time
                for eid, user_id, project_id, payload in self._fetch(self.last_id):
                    self.last_id = max(self.last_id, eid)
                    self.deliver(user_id, project_id, {**payload, "project_id": project_id, "event_id": eid})
            except Exception:  # noqa: BLE001 - never let the tailer die
                log.exception("event hub iteration failed")

    def deliver(self, user_id: str, project_id: str | None, payload: dict) -> int:
        with self._lock:
            targets = [(k, c) for k, c in self.clients.items()
                       if c.user_id == user_id and (project_id is None or project_id in c.projects)]
        sent = 0
        for key, c in targets:
            try:
                if c.loop.is_closed():
                    raise RuntimeError("loop closed")
                fut = asyncio.run_coroutine_threadsafe(c.ws.send_json(payload), c.loop)
                fut.result(timeout=5)
                sent += 1
            except Exception:  # noqa: BLE001
                with self._lock:
                    self.clients.pop(key, None)
        return sent


hub = EventHub()
