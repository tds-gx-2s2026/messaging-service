import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    text,
)

from app.database import Base

MAX_TEXT_LENGTH = 1000


def _utcnow() -> datetime:
    return datetime.now(UTC)


class Conversation(Base):
    """Conversación entre dos usuarios, guardados en orden para que el par sea único.

    Los ids vienen de Identity y no tienen clave foránea. `last_seq` numera los
    mensajes de esta conversación y sólo cambia con la fila bloqueada.
    """

    __tablename__ = "conversations"
    __table_args__ = (
        CheckConstraint("user_low < user_high", name="ck_conversation_ordered_pair"),
        UniqueConstraint("user_low", "user_high", name="uq_conversation_pair"),
        Index("ix_conversations_low_recent", "user_low", "last_message_at", "id"),
        Index("ix_conversations_high_recent", "user_high", "last_message_at", "id"),
    )

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    user_low = Column(Uuid, nullable=False)
    user_high = Column(Uuid, nullable=False)
    low_last_read_seq = Column(BigInteger, nullable=False, default=0, server_default="0")
    high_last_read_seq = Column(BigInteger, nullable=False, default=0, server_default="0")
    last_seq = Column(BigInteger, nullable=False, default=0, server_default="0")
    last_message_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)

    def has_participant(self, user_id: uuid.UUID) -> bool:
        return user_id in (self.user_low, self.user_high)

    def other_participant(self, user_id: uuid.UUID) -> uuid.UUID:
        return self.user_high if user_id == self.user_low else self.user_low

    def last_read_seq(self, user_id: uuid.UUID) -> int:
        return self.low_last_read_seq if user_id == self.user_low else self.high_last_read_seq


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        CheckConstraint("char_length(text) >= 1", name="ck_message_not_empty"),
        UniqueConstraint("id", name="uq_message_id"),
        UniqueConstraint(
            "conversation_id", "sender_id", "client_message_id", name="uq_message_client_id"
        ),
        Index("ix_messages_sender", "sender_id"),
    )

    conversation_id = Column(
        Uuid, ForeignKey("conversations.id", ondelete="CASCADE"), primary_key=True
    )
    seq = Column(BigInteger, primary_key=True, autoincrement=False)
    id = Column(Uuid, nullable=False, default=uuid.uuid4)
    sender_id = Column(Uuid, nullable=False)
    client_message_id = Column(Uuid, nullable=False)
    text = Column(String(MAX_TEXT_LENGTH), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)


class PushOutbox(Base):
    """Push pendiente, guardado en la misma transacción que el mensaje (ADR 0007).

    No guarda el texto: el push no lleva contenido del mensaje.
    """

    __tablename__ = "push_outbox"
    __table_args__ = (
        Index(
            "ix_push_outbox_pending",
            "next_attempt_at",
            postgresql_where=text("sent_at IS NULL"),
        ),
    )

    event_id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    conversation_id = Column(
        Uuid, ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    actor_id = Column(Uuid, nullable=False)
    recipient_id = Column(Uuid, nullable=False)
    occurred_at = Column(DateTime(timezone=True), nullable=False)
    attempts = Column(Integer, nullable=False, default=0, server_default="0")
    next_attempt_at = Column(DateTime(timezone=True), nullable=False)
    sent_at = Column(DateTime(timezone=True), nullable=True)
