import uuid

import httpx
import pytest
from fastapi import HTTPException

from app import auth

USER = uuid.uuid4()


def patch_identity(monkeypatch, handler):
    original = httpx.AsyncClient

    def client(**kwargs):
        return original(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(auth.httpx, "AsyncClient", client)


async def test_user_comes_from_identity(monkeypatch):
    patch_identity(
        monkeypatch,
        lambda _r: httpx.Response(200, json={"sub": str(USER), "role": "USER", "sid": "s"}),
    )
    context = await auth.validate_token("Bearer token")
    assert context.user_id == USER


@pytest.mark.parametrize("authorization", [None, "", "Basic abc", "token"])
async def test_missing_bearer_is_invalid_without_calling_identity(authorization):
    with pytest.raises(auth.InvalidToken):
        await auth.validate_token(authorization)


async def test_identity_401_is_invalid(monkeypatch):
    patch_identity(monkeypatch, lambda _r: httpx.Response(401))
    with pytest.raises(auth.InvalidToken):
        await auth.validate_token("Bearer token")


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500),
        httpx.Response(200, content=b"no-json"),
        httpx.Response(200, json={"sub": "no-uuid", "role": "USER", "sid": "s"}),
        httpx.Response(200, json={"role": "USER"}),
        httpx.Response(200, json=[]),
    ],
)
async def test_identity_failure_fails_closed(monkeypatch, response):
    patch_identity(monkeypatch, lambda _r: response)
    with pytest.raises(auth.IdentityUnavailable):
        await auth.validate_token("Bearer token")


async def test_identity_down_fails_closed(monkeypatch):
    def handler(_request):
        raise httpx.ConnectError("down")

    patch_identity(monkeypatch, handler)
    with pytest.raises(auth.IdentityUnavailable):
        await auth.validate_token("Bearer token")


@pytest.mark.parametrize(
    "error, status",
    [(auth.InvalidToken, 401), (auth.IdentityUnavailable, 503)],
)
async def test_http_dependency_maps_errors(error, status):
    async def validator(_authorization):
        raise error

    with pytest.raises(HTTPException) as caught:
        await auth.get_current_user("Bearer token", validator)
    assert caught.value.status_code == status


@pytest.mark.parametrize("key", [None, "wrong"])
async def test_internal_route_rejects_a_bad_key(key):
    with pytest.raises(HTTPException) as caught:
        await auth.verify_internal_service(key)
    assert caught.value.status_code == 401
