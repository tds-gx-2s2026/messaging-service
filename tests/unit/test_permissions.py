import uuid

import httpx
import pytest

from app.permissions import HttpPermissionChecker, PermissionsUnavailable

SENDER, RECIPIENT = uuid.uuid4(), uuid.uuid4()


def checker(relationship, preferences=None):
    """`relationship`/`preferences`: (status, json) o una excepción para simular la caída."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["x-internal-api-key"]
        is_social = f"/internal/users/{SENDER}/relationship/{RECIPIENT}" in request.url.path
        answer = relationship if is_social else preferences
        if not is_social:
            assert request.url.path == f"/internal/users/{RECIPIENT}/dm-preferences"
        assert answer is not None, "no debía consultar este servicio"
        if isinstance(answer, Exception):
            raise answer
        status, body = answer
        return httpx.Response(status, json=body)

    return HttpPermissionChecker(transport=httpx.MockTransport(handler))


@pytest.mark.parametrize(
    "relationship, preferences, expected",
    [
        # CA.1 (a): follow mutuo, sin preguntar preferencias.
        ((200, {"mutualFollow": True, "blocked": False}), None, True),
        # CA.1 (b): el receptor acepta mensajes de cualquiera.
        (
            (200, {"mutualFollow": False, "blocked": False}),
            (200, {"allowDmsFromAnyone": True}),
            True,
        ),
        (
            (200, {"mutualFollow": False, "blocked": False}),
            (200, {"allowDmsFromAnyone": False}),
            False,
        ),
        # El bloqueo gana sobre las dos condiciones.
        ((200, {"mutualFollow": True, "blocked": True}), None, False),
        # Sin preferencia conocida (#81 sin desplegar o cuenta inexistente) no optó.
        ((200, {"mutualFollow": False, "blocked": False}), (404, {}), False),
    ],
)
async def test_ca1_rules(relationship, preferences, expected):
    assert await checker(relationship, preferences).can_send(SENDER, RECIPIENT) is expected


@pytest.mark.parametrize(
    "relationship, preferences",
    [
        # Social sin la ruta o caído: no se puede verificar, así que no se permite.
        ((404, {}), None),
        ((500, {}), None),
        (httpx.ConnectError("down"), None),
        ((200, {"mutualFollow": "yes", "blocked": False}), None),
        ((200, {"blocked": False}), None),
        ((200, {"mutualFollow": False, "blocked": False}), (500, {})),
        ((200, {"mutualFollow": False, "blocked": False}), httpx.ConnectError("down")),
        ((200, {"mutualFollow": False, "blocked": False}), (200, {"allowDmsFromAnyone": "true"})),
        ((200, {"mutualFollow": False, "blocked": False}), (200, {})),
    ],
)
async def test_fails_closed_when_it_cannot_verify(relationship, preferences):
    with pytest.raises(PermissionsUnavailable):
        await checker(relationship, preferences).can_send(SENDER, RECIPIENT)
