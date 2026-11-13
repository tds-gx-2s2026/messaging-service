import dataclasses
import uuid

import httpx
import pytest

from app import profiles
from app.config import settings

ANA, BETO = uuid.uuid4(), uuid.uuid4()


@pytest.fixture(autouse=True)
def internal_key(monkeypatch):
    monkeypatch.setattr(profiles, "settings", dataclasses.replace(settings, internal_api_key="key"))


def resolver(handler):
    return profiles.HttpProfileResolver(transport=httpx.MockTransport(handler))


async def test_resolves_in_one_batch_with_the_internal_key():
    seen = []

    def handler(request: httpx.Request):
        seen.append(request)
        return httpx.Response(
            200,
            json=[
                {
                    "id": str(ANA),
                    "username": "@ana",
                    "displayName": "Ana",
                    "avatarUrl": "/media/a",
                    "isPrivate": False,
                },
            ],
        )

    result = await resolver(handler).resolve([ANA, BETO, ANA])

    assert result[ANA].username == "@ana" and result[ANA].displayName == "Ana"
    assert BETO not in result
    assert len(seen) == 1
    assert seen[0].url.path == "/internal/users/profiles"
    assert seen[0].headers["X-Internal-Api-Key"] == "key"
    assert seen[0].read() == f'{{"ids":["{ANA}","{BETO}"]}}'.encode()


async def test_ignores_ids_that_were_not_requested():
    def handler(_request):
        return httpx.Response(
            200, json=[{"id": str(BETO), "username": "@b", "displayName": None, "avatarUrl": None}]
        )

    assert await resolver(handler).resolve([ANA]) == {}


async def test_empty_input_does_not_call_identity():
    def handler(_request):
        raise AssertionError("no debería llamar")

    assert await resolver(handler).resolve([]) == {}


@pytest.mark.parametrize(
    "handler",
    [
        lambda _r: httpx.Response(500),
        lambda _r: httpx.Response(200, text="no-json"),
        lambda _r: httpx.Response(200, json=[{"id": "x"}]),
    ],
)
async def test_bad_responses_are_unavailable(handler):
    with pytest.raises(profiles.ProfilesUnavailable):
        await resolver(handler).resolve([ANA])


async def test_network_error_is_unavailable():
    def handler(request):
        raise httpx.ConnectError("caído", request=request)

    with pytest.raises(profiles.ProfilesUnavailable):
        await resolver(handler).resolve([ANA])


async def test_missing_internal_key_is_unavailable(monkeypatch):
    monkeypatch.setattr(profiles, "settings", dataclasses.replace(settings, internal_api_key=""))
    with pytest.raises(profiles.ProfilesUnavailable):
        await resolver(lambda _r: httpx.Response(200, json=[])).resolve([ANA])
