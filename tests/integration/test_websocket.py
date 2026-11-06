import time
import uuid

import pytest
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from app.config import settings
from app.database import SessionLocal
from app.hub import hub
from app.models import PushOutbox
from app.routers import ws

from .conftest import bearer, open_conversation, send

ANA, BETO = uuid.uuid4(), uuid.uuid4()
SOCKET = "/ws/messages"


def pushes() -> list[PushOutbox]:
    with SessionLocal() as db:
        return list(db.scalars(select(PushOutbox)))


def wait_until_disconnected(user_id: uuid.UUID) -> None:
    deadline = time.monotonic() + 3
    while hub.is_connected(user_id):
        assert time.monotonic() < deadline, "la conexión no se cerró"
        time.sleep(0.01)


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Basic abc"}])
def test_handshake_without_valid_bearer_is_rejected(client, headers):
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(SOCKET, headers=headers):
            pass
    assert not hub.is_connected(ANA)


def test_handshake_fails_closed_when_identity_is_down(client, fake_identity):
    fake_identity.unavailable = True
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(SOCKET, headers=bearer(ANA)):
            pass


def test_connected_recipient_gets_the_event_and_no_push(client):
    conversation_id = open_conversation(client, ANA, BETO)
    with client.websocket_connect(SOCKET, headers=bearer(BETO)) as socket:
        response = send(client, ANA, conversation_id, "hola beto")
        assert response.status_code == 201
        event = socket.receive_json()

    assert event["type"] == "message.created"
    assert event["message"]["id"] == response.json()["id"]
    assert event["message"]["text"] == "hola beto"
    assert pushes() == []


def test_ca3_disconnected_recipient_gets_saved_message_and_push(client):
    conversation_id = open_conversation(client, ANA, BETO)
    with client.websocket_connect(SOCKET, headers=bearer(BETO)):
        pass
    wait_until_disconnected(BETO)

    assert send(client, ANA, conversation_id, "secreto").status_code == 201

    [push] = pushes()
    assert (push.actor_id, push.recipient_id) == (ANA, BETO)
    assert str(push.conversation_id) == conversation_id
    history = client.get(f"/conversations/{conversation_id}/messages", headers=bearer(BETO))
    assert history.json()["items"][0]["text"] == "secreto"


def test_sender_other_devices_also_get_the_event(client):
    conversation_id = open_conversation(client, ANA, BETO)
    with client.websocket_connect(SOCKET, headers=bearer(ANA)) as other_device:
        send(client, ANA, conversation_id, "desde el celu")
        assert other_device.receive_json()["message"]["text"] == "desde el celu"


def test_retry_does_not_publish_again(client):
    conversation_id = open_conversation(client, ANA, BETO)
    client_id = uuid.uuid4()
    with client.websocket_connect(SOCKET, headers=bearer(BETO)) as socket:
        send(client, ANA, conversation_id, "uno", client_id)
        send(client, ANA, conversation_id, "uno", client_id)
        send(client, ANA, conversation_id, "dos")
        assert socket.receive_json()["message"]["text"] == "uno"
        assert socket.receive_json()["message"]["text"] == "dos"


def test_socket_is_receive_only(client):
    with client.websocket_connect(SOCKET, headers=bearer(ANA)) as socket:
        socket.send_text('{"text": "por acá no"}')
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_json()
    assert closed.value.code == 1008


def test_sixth_connection_closes_the_oldest(client):
    sockets = [client.websocket_connect(SOCKET, headers=bearer(ANA)) for _ in range(6)]
    oldest, *rest = [socket.__enter__() for socket in sockets]
    try:
        with pytest.raises(WebSocketDisconnect) as closed:
            oldest.receive_json()
        assert closed.value.code == 4409
        assert hub.is_connected(ANA)
    finally:
        for socket in reversed(rest):
            socket.__exit__(None, None, None)
    wait_until_disconnected(ANA)


def test_account_deletion_closes_their_sockets(client):
    with client.websocket_connect(SOCKET, headers=bearer(ANA)) as socket:
        client.post(
            f"/internal/users/{ANA}/deleted", headers={"X-Internal-Api-Key": "test-internal-key"}
        )
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_json()
    assert closed.value.code == 4401


@pytest.fixture
def fast_revalidation(monkeypatch):
    fast = type(settings)(**{**settings.__dict__, "ws_revalidate_seconds": 0.02})
    monkeypatch.setattr(ws, "settings", fast)


def test_revoked_session_is_disconnected_with_4401(client, fake_identity, fast_revalidation):
    with client.websocket_connect(SOCKET, headers=bearer(ANA)) as socket:
        fake_identity.revoked.add(str(ANA))
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_json()
    assert closed.value.code == 4401


def test_identity_down_during_revalidation_fails_closed(client, fake_identity, fast_revalidation):
    with client.websocket_connect(SOCKET, headers=bearer(ANA)) as socket:
        fake_identity.unavailable = True
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_json()
    assert closed.value.code == 1013
