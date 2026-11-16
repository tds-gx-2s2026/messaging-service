"""Regla de CA.1 (#135) y los clientes de los servicios dueños de cada dato.

Las rutas internas que usan estos clientes las exponen social-service e identity-service; su
contrato está en `udesa-x/docs/specs/135-mensajes-directos.md`. Si no se puede verificar el
grafo social o las preferencias, se responde 503: nunca se permite un envío sin verificar.
"""

import uuid
from dataclasses import dataclass
from typing import Protocol

import httpx

from app.config import settings


class PermissionsUnavailable(Exception):
    pass


@dataclass(frozen=True)
class Relationship:
    mutual_follow: bool
    blocked: bool


class PermissionChecker(Protocol):
    async def can_send(self, sender_id: uuid.UUID, recipient_id: uuid.UUID) -> bool: ...


class HttpPermissionChecker:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport

    async def can_send(self, sender_id: uuid.UUID, recipient_id: uuid.UUID) -> bool:
        relationship = await self._relationship(sender_id, recipient_id)
        # Un bloqueo en cualquier sentido gana sobre CA.1, aunque el receptor acepte
        # mensajes de cualquiera. Social lo informa sin importar quién bloqueó a quién.
        if relationship.blocked:
            return False
        if relationship.mutual_follow:
            return True
        return await self._allows_dms_from_anyone(recipient_id)

    def _headers(self) -> dict[str, str]:
        if not settings.internal_api_key:
            raise PermissionsUnavailable("Internal service credentials are not configured")
        return {"X-Internal-Api-Key": settings.internal_api_key}

    async def _get(self, url: str, timeout_ms: int) -> httpx.Response:
        headers = self._headers()
        try:
            async with httpx.AsyncClient(
                timeout=timeout_ms / 1000, transport=self._transport
            ) as client:
                return await client.get(url, headers=headers)
        except httpx.RequestError as error:
            raise PermissionsUnavailable(type(error).__name__) from error

    async def _relationship(self, a: uuid.UUID, b: uuid.UUID) -> Relationship:
        response = await self._get(
            f"{settings.social_service_url}/internal/users/{a}/relationship/{b}",
            settings.social_service_timeout_ms,
        )
        if response.status_code != 200:
            raise PermissionsUnavailable(f"social status {response.status_code}")
        try:
            payload = response.json()
            mutual_follow, blocked = payload["mutualFollow"], payload["blocked"]
        except (ValueError, KeyError, TypeError) as error:
            raise PermissionsUnavailable("social invalid response") from error
        if not isinstance(mutual_follow, bool) or not isinstance(blocked, bool):
            raise PermissionsUnavailable("social invalid response")
        return Relationship(mutual_follow=mutual_follow, blocked=blocked)

    async def _allows_dms_from_anyone(self, user_id: uuid.UUID) -> bool:
        response = await self._get(
            f"{settings.identity_service_url}/internal/users/{user_id}/dm-preferences",
            settings.identity_service_timeout_ms,
        )
        # Sin preferencia conocida (cuenta inexistente o #81 sin desplegar) el receptor
        # no optó por recibir mensajes de cualquiera. Lo mismo responde a un id inventado
        # que a uno real, así este 403 no revela qué cuentas existen.
        if response.status_code == 404:
            return False
        if response.status_code != 200:
            raise PermissionsUnavailable(f"identity status {response.status_code}")
        try:
            allowed = response.json()["allowDmsFromAnyone"]
        except (ValueError, KeyError, TypeError) as error:
            raise PermissionsUnavailable("identity invalid response") from error
        if not isinstance(allowed, bool):
            raise PermissionsUnavailable("identity invalid response")
        return allowed


_checker = HttpPermissionChecker()


def get_permission_checker() -> PermissionChecker:
    return _checker
