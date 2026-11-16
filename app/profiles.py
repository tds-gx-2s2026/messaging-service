"""Datos públicos del otro participante, para que la app muestre la bandeja sin pedir perfiles.

Se resuelven en lote con `POST /internal/users/profiles` de identity, la misma ruta que usa
el outbox para el username del push. Identity omite las cuentas suspendidas o eliminadas.
"""

import uuid
from typing import Protocol

import httpx
from pydantic import BaseModel

from app.config import settings


class ProfilesUnavailable(Exception):
    pass


class UserSummary(BaseModel):
    id: uuid.UUID
    username: str
    displayName: str | None
    avatarUrl: str | None


class ProfileResolver(Protocol):
    async def resolve(self, user_ids: list[uuid.UUID]) -> dict[uuid.UUID, UserSummary]: ...


class HttpProfileResolver:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport

    async def resolve(self, user_ids: list[uuid.UUID]) -> dict[uuid.UUID, UserSummary]:
        unique_ids = list(dict.fromkeys(user_ids))
        if not unique_ids:
            return {}
        if not settings.internal_api_key:
            raise ProfilesUnavailable("Internal service credentials are not configured")
        try:
            async with httpx.AsyncClient(
                timeout=settings.identity_service_timeout_ms / 1000, transport=self._transport
            ) as client:
                response = await client.post(
                    f"{settings.identity_service_url}/internal/users/profiles",
                    json={"ids": [str(user_id) for user_id in unique_ids]},
                    headers={"X-Internal-Api-Key": settings.internal_api_key},
                )
        except httpx.RequestError as error:
            raise ProfilesUnavailable(type(error).__name__) from error
        if response.status_code != 200:
            raise ProfilesUnavailable(f"identity status {response.status_code}")
        try:
            profiles = [UserSummary.model_validate(entry) for entry in response.json()]
        except ValueError as error:
            raise ProfilesUnavailable("identity invalid response") from error
        requested = set(unique_ids)
        return {profile.id: profile for profile in profiles if profile.id in requested}


_resolver = HttpProfileResolver()


def get_profile_resolver() -> ProfileResolver:
    return _resolver
