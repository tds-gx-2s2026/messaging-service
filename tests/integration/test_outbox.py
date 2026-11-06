import uuid
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import select

from app import outbox
from app.database import SessionLocal
from app.models import PushOutbox

from .conftest import open_conversation, send

ANA, BETO = uuid.uuid4(), uuid.uuid4()


def rows() -> list[PushOutbox]:
    with SessionLocal() as db:
        return list(db.scalars(select(PushOutbox)))


async def resolve(user_ids):
    return {user_id: "ana" for user_id in user_ids}


def seed(client, count: int = 1) -> str:
    conversation_id = open_conversation(client, ANA, BETO)
    for _ in range(count):
        assert send(client, ANA, conversation_id).status_code == 201
    return conversation_id


async def test_sends_pending_and_does_not_send_twice(client):
    seed(client, 2)
    received = []

    async def sender(payload):
        received.append(payload)
        return True

    assert await outbox.dispatch_batch(sender, resolve) == {"sent": 2, "retry": 0, "dropped": 0}
    assert all(row.sent_at is not None for row in rows())
    assert received[0]["actorUsername"] == "ana"
    assert "text" not in received[0]
    assert (await outbox.dispatch_batch(sender, resolve))["sent"] == 0
    assert len(received) == 2


async def test_failed_send_retries_later_with_the_same_event_id(client):
    seed(client)
    seen = []

    async def failing(payload):
        seen.append(payload["eventId"])
        return False

    now = datetime.now(UTC)
    assert (await outbox.dispatch_batch(failing, resolve, now))["retry"] == 1
    [row] = rows()
    assert row.attempts == 1
    assert row.next_attempt_at == now + timedelta(seconds=5)
    assert row.sent_at is None
    # Antes de la espera no se reintenta.
    assert (await outbox.dispatch_batch(failing, resolve, now + timedelta(seconds=1)))["retry"] == 0

    assert (await outbox.dispatch_batch(failing, resolve, now + timedelta(seconds=6)))["retry"] == 1
    assert seen[0] == seen[1]


async def test_identity_down_keeps_the_events_pending(client):
    seed(client)

    async def broken(_user_ids):
        raise httpx.ConnectError("down")

    async def sender(_payload):
        raise AssertionError("no debía mandar sin username")

    assert (await outbox.dispatch_batch(sender, broken))["retry"] == 1
    assert rows()[0].sent_at is None


async def test_suspended_or_deleted_sender_drops_the_push(client):
    seed(client)

    async def nobody(_user_ids):
        return {}

    async def sender(_payload):
        raise AssertionError("no debía avisar")

    assert (await outbox.dispatch_batch(sender, nobody))["dropped"] == 1
    assert rows() == []


async def test_old_sent_events_are_deleted(client):
    seed(client)

    async def sender(_payload):
        return True

    now = datetime.now(UTC)
    await outbox.dispatch_batch(sender, resolve, now)
    assert len(rows()) == 1
    await outbox.dispatch_batch(sender, resolve, now + outbox.RETENTION + timedelta(minutes=1))
    assert rows() == []


async def test_http_clients_speak_the_contract(monkeypatch):
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/internal/users/profiles":
            return httpx.Response(200, json=[{"id": str(ANA).upper(), "username": "ana"}])
        return httpx.Response(202)

    transport = httpx.MockTransport(handler)
    fake = type(outbox.settings)(
        **{
            **outbox.settings.__dict__,
            "notification_service_url": "http://notification",
            "internal_api_key": "key",
        }
    )
    monkeypatch.setattr(outbox, "settings", fake)
    assert outbox.is_enabled()

    assert await outbox.http_username_resolver(transport)([str(ANA)]) == {str(ANA): "ana"}
    assert await outbox.http_sender(transport)({"eventId": "x"}) is True
    assert requests[1].url.path == "/internal/push-events"
    assert requests[1].headers["x-internal-api-key"] == "key"
