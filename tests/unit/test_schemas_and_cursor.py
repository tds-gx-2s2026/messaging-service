import uuid
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from app.models import Conversation
from app.outbox import ClaimedEvent, build_payload, next_delay
from app.repository import (
    InvalidCursor,
    decode_conversation_cursor,
    encode_conversation_cursor,
)
from app.schemas import SendMessageRequest


@pytest.mark.parametrize("text", ["", "   \n", "a" * 1001, "con\x00nul"])
def test_rejects_invalid_text(text):
    with pytest.raises(ValidationError):
        SendMessageRequest(clientMessageId=uuid.uuid4(), text=text)


def test_accepts_text_at_the_limit():
    assert len(SendMessageRequest(clientMessageId=uuid.uuid4(), text="ñ" * 1000).text) == 1000


def test_cursor_round_trip():
    conversation = Conversation(id=uuid.uuid4(), last_message_at=datetime.now(UTC))
    moment, conversation_id = decode_conversation_cursor(encode_conversation_cursor(conversation))
    assert (moment, conversation_id) == (conversation.last_message_at, conversation.id)


@pytest.mark.parametrize("cursor", ["", "***", "bm90LWEtY3Vyc29y", "MjAyNi0wMS0wMXx4"])
def test_invalid_cursor(cursor):
    with pytest.raises(InvalidCursor):
        decode_conversation_cursor(cursor)


def test_push_payload_identifies_the_sender_without_content():
    event = ClaimedEvent(
        event_id=uuid.uuid4(),
        conversation_id=uuid.uuid4(),
        actor_id=uuid.uuid4(),
        recipient_id=uuid.uuid4(),
        occurred_at=datetime(2026, 11, 5, tzinfo=UTC),
        attempts=0,
    )
    assert build_payload(event, "ana") == {
        "eventId": str(event.event_id),
        "type": "dm.message.created",
        "occurredAt": "2026-11-05T00:00:00+00:00",
        "actorId": str(event.actor_id),
        "actorUsername": "ana",
        "recipientId": str(event.recipient_id),
        "target": {"type": "CONVERSATION", "id": str(event.conversation_id)},
    }


def test_backoff_grows_and_stays_at_the_top():
    assert [next_delay(n) for n in (1, 2, 3, 4, 9)] == [
        timedelta(seconds=seconds) for seconds in (5, 30, 120, 600, 600)
    ]
