import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models import MAX_TEXT_LENGTH, Message
from app.profiles import UserSummary
from app.repository import ConversationSummary


class OpenConversationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    recipientId: uuid.UUID


class SendMessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    clientMessageId: uuid.UUID
    text: str = Field(min_length=1, max_length=MAX_TEXT_LENGTH)

    @field_validator("text")
    @classmethod
    def validate_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("text must not be blank")
        # PostgreSQL no acepta NUL en un texto: sin esto sería un 503, no un 422.
        if "\x00" in value:
            raise ValueError("text must not contain NUL characters")
        return value


class MarkReadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lastReadSeq: int = Field(ge=0)


class MessageResponse(BaseModel):
    id: uuid.UUID
    conversationId: uuid.UUID
    seq: int
    senderId: uuid.UUID
    clientMessageId: uuid.UUID
    text: str
    createdAt: datetime

    @classmethod
    def from_model(cls, message: Message) -> "MessageResponse":
        return cls(
            id=message.id,
            conversationId=message.conversation_id,
            seq=message.seq,
            senderId=message.sender_id,
            clientMessageId=message.client_message_id,
            text=message.text,
            createdAt=message.created_at,
        )


class MessagePage(BaseModel):
    items: list[MessageResponse]
    hasMore: bool


class ConversationResponse(BaseModel):
    id: uuid.UUID
    otherUserId: uuid.UUID
    # Null si la cuenta está suspendida o eliminada: identity no la devuelve.
    otherUser: UserSummary | None
    lastMessage: MessageResponse | None
    lastSeq: int
    lastReadSeq: int
    unreadCount: int

    @classmethod
    def from_summary(
        cls,
        summary: ConversationSummary,
        user_id: uuid.UUID,
        profiles: dict[uuid.UUID, UserSummary],
    ):
        conversation = summary.conversation
        last_message = summary.last_message
        other_user_id = conversation.other_participant(user_id)
        return cls(
            id=conversation.id,
            otherUserId=other_user_id,
            otherUser=profiles.get(other_user_id),
            lastMessage=MessageResponse.from_model(last_message) if last_message else None,
            lastSeq=conversation.last_seq,
            lastReadSeq=conversation.last_read_seq(user_id),
            unreadCount=summary.unread_count,
        )


class ConversationPage(BaseModel):
    items: list[ConversationResponse]
    nextCursor: str | None
