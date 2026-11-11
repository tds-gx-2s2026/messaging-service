import hmac
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import httpx
from fastapi import Depends, Header, HTTPException

from app.config import settings


class InvalidToken(Exception):
    """Identity rechazó el token: la sesión venció o fue revocada."""


class IdentityUnavailable(Exception):
    """No se pudo saber quién es el usuario: siempre se falla cerrado."""


@dataclass(frozen=True)
class AuthenticatedContext:
    user_id: uuid.UUID
    role: str
    sid: str


TokenValidator = Callable[[str], Awaitable[AuthenticatedContext]]


async def validate_token(authorization: str | None) -> AuthenticatedContext:
    """Valida el Bearer con Identity (POST /auth/validate), igual que social y notification.

    El servicio no tiene la clave del JWT y el usuario sale siempre de esta respuesta,
    nunca de la URL ni del body. También se usa para revalidar un WebSocket abierto.
    """
    if not authorization or not authorization.startswith("Bearer "):
        raise InvalidToken

    try:
        async with httpx.AsyncClient(timeout=settings.identity_service_timeout_ms / 1000) as client:
            response = await client.post(
                f"{settings.identity_service_url}/auth/validate",
                headers={"Authorization": authorization},
            )
    except httpx.RequestError as error:
        raise IdentityUnavailable from error

    if response.status_code == 401:
        raise InvalidToken
    if response.status_code != 200:
        raise IdentityUnavailable

    try:
        payload = response.json()
        return AuthenticatedContext(
            user_id=uuid.UUID(payload["sub"]), role=payload["role"], sid=payload["sid"]
        )
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise IdentityUnavailable from error


def get_token_validator() -> TokenValidator:
    return validate_token


async def get_current_user(
    authorization: str | None = Header(default=None),
    validator: TokenValidator = Depends(get_token_validator),
) -> AuthenticatedContext:
    try:
        return await validator(authorization)
    except InvalidToken:
        raise HTTPException(status_code=401, detail="Invalid or expired access token")
    except IdentityUnavailable:
        raise HTTPException(status_code=503, detail="Identity service unavailable")


async def verify_internal_service(
    x_internal_api_key: str | None = Header(default=None, alias="X-Internal-Api-Key"),
) -> None:
    """Rutas /internal: exige la API key compartida entre servicios (ADR 0004)."""
    if not settings.internal_api_key:
        raise HTTPException(
            status_code=503, detail="Internal service credentials are not configured"
        )
    if not x_internal_api_key or not hmac.compare_digest(
        x_internal_api_key, settings.internal_api_key
    ):
        raise HTTPException(status_code=401, detail="Missing or invalid internal API key")
