"""Conexiones WebSocket abiertas en este proceso.

Vive en memoria y sólo sirve con una réplica: con dos, el receptor puede estar conectado
al otro pod y ni le llegaría el evento ni se sabría que está conectado. Para escalar, se
reemplaza esta clase respetando `ConnectionRegistry` (ver ADR 0008).
"""

import asyncio
import uuid
from collections import defaultdict
from dataclasses import dataclass
from typing import Protocol

from app.config import settings

CLOSE_SERVICE_RESTART = 1012
CLOSE_TRY_AGAIN_LATER = 1013
CLOSE_POLICY_VIOLATION = 1008
# Rango 4000-4999: códigos propios del protocolo, ver docs/websocket-mobile.md.
CLOSE_UNAUTHORIZED = 4401
CLOSE_REPLACED = 4409


@dataclass(frozen=True)
class CloseRequest:
    code: int


class Connection:
    """Una conexión abierta con su cola: publicar nunca espera a un cliente lento."""

    def __init__(self, user_id: uuid.UUID, queue_size: int = 100) -> None:
        self.user_id = user_id
        self.queue: asyncio.Queue[dict | CloseRequest] = asyncio.Queue(maxsize=queue_size)
        self._closing = False

    def offer(self, event: dict) -> bool:
        if self._closing:
            return False
        try:
            self.queue.put_nowait(event)
            return True
        except asyncio.QueueFull:
            return False

    def request_close(self, code: int) -> None:
        if self._closing:
            return
        self._closing = True
        # Lo pendiente se descarta: la app lo recupera con el GET al reconectar.
        while not self.queue.empty():
            self.queue.get_nowait()
        self.queue.put_nowait(CloseRequest(code))


class ConnectionRegistry(Protocol):
    def is_connected(self, user_id: uuid.UUID) -> bool: ...

    def publish(self, user_id: uuid.UUID, event: dict) -> None: ...

    def close_user(self, user_id: uuid.UUID, code: int) -> None: ...


class ConnectionHub:
    def __init__(self, max_connections_per_user: int = 5) -> None:
        self._max_per_user = max_connections_per_user
        self._by_user: dict[uuid.UUID, list[Connection]] = defaultdict(list)

    def add(self, connection: Connection) -> None:
        """Registra la conexión; pasado el tope se cierra la más vieja del usuario."""
        connections = self._by_user[connection.user_id]
        connections.append(connection)
        while len(connections) > self._max_per_user:
            connections.pop(0).request_close(CLOSE_REPLACED)

    def remove(self, connection: Connection) -> None:
        connections = self._by_user.get(connection.user_id)
        if connections is None:
            return
        if connection in connections:
            connections.remove(connection)
        if not connections:
            del self._by_user[connection.user_id]

    def close(self, connection: Connection, code: int) -> None:
        self.remove(connection)
        connection.request_close(code)

    def is_connected(self, user_id: uuid.UUID) -> bool:
        return bool(self._by_user.get(user_id))

    def publish(self, user_id: uuid.UUID, event: dict) -> None:
        for connection in list(self._by_user.get(user_id, ())):
            if not connection.offer(event):
                # Cliente demasiado lento: se corta para que reconecte y use el GET.
                self.close(connection, CLOSE_TRY_AGAIN_LATER)

    def close_user(self, user_id: uuid.UUID, code: int) -> None:
        for connection in list(self._by_user.get(user_id, ())):
            self.close(connection, code)

    def close_all(self, code: int) -> None:
        for user_id in list(self._by_user):
            self.close_user(user_id, code)


hub = ConnectionHub(settings.ws_max_connections_per_user)


def get_hub() -> ConnectionHub:
    return hub
