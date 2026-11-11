import base64
import binascii
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import and_, case, delete, func, literal, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import Conversation, Message, PushOutbox


class InvalidCursor(ValueError):
    pass


@dataclass(frozen=True)
class ConversationSummary:
    conversation: Conversation
    last_message: Message | None
    unread_count: int


def get_or_create_conversation(db: Session, a: uuid.UUID, b: uuid.UUID) -> Conversation:
    low, high = sorted((a, b))
    db.execute(
        insert(Conversation)
        .values(id=uuid.uuid4(), user_low=low, user_high=high, created_at=datetime.now(UTC))
        .on_conflict_do_nothing(constraint="uq_conversation_pair")
    )
    db.commit()
    return db.scalars(
        select(Conversation).where(Conversation.user_low == low, Conversation.user_high == high)
    ).one()


def get_conversation_for(
    db: Session, conversation_id: uuid.UUID, user_id: uuid.UUID
) -> Conversation | None:
    conversation = db.get(Conversation, conversation_id)
    if conversation is None or not conversation.has_participant(user_id):
        return None
    return conversation


def insert_message(
    db: Session,
    conversation_id: uuid.UUID,
    sender_id: uuid.UUID,
    client_message_id: uuid.UUID,
    text: str,
    enqueue_push: bool,
) -> tuple[Message, bool] | None:
    """Guarda el mensaje; devuelve `(mensaje, creado)` o None si ya no hay conversación.

    Bloquear la conversación serializa los envíos: el orden de `seq` coincide con
    el de los commits, así un `GET ?after=` nunca se saltea un mensaje que todavía
    no estaba confirmado. También hace seguro el reintento con el mismo
    `client_message_id`: un reintento devuelve el original y no genera otro push.
    """
    conversation = db.scalars(
        select(Conversation).where(Conversation.id == conversation_id).with_for_update()
    ).one_or_none()
    if conversation is None:
        db.rollback()
        return None

    existing = db.scalars(
        select(Message).where(
            Message.conversation_id == conversation_id,
            Message.sender_id == sender_id,
            Message.client_message_id == client_message_id,
        )
    ).one_or_none()
    if existing is not None:
        # commit y no rollback: sólo libera el lock, y un rollback expiraría la fila
        # que se devuelve, que se lee con la sesión ya cerrada.
        db.commit()
        return existing, False

    now = datetime.now(UTC)
    conversation.last_seq += 1
    conversation.last_message_at = now
    message = Message(
        id=uuid.uuid4(),
        conversation_id=conversation_id,
        seq=conversation.last_seq,
        sender_id=sender_id,
        client_message_id=client_message_id,
        text=text,
        created_at=now,
    )
    db.add(message)
    if enqueue_push:
        db.add(
            PushOutbox(
                event_id=uuid.uuid4(),
                conversation_id=conversation_id,
                actor_id=sender_id,
                recipient_id=conversation.other_participant(sender_id),
                occurred_at=now,
                attempts=0,
                next_attempt_at=now,
            )
        )
    db.commit()
    return message, True


def list_messages(
    db: Session,
    conversation_id: uuid.UUID,
    limit: int,
    before: int | None = None,
    after: int | None = None,
) -> tuple[list[Message], bool]:
    """Devuelve una página en orden ascendente de `seq` y si hay más.

    Sin cursor o con `before`: los más recientes, para abrir el chat y subir por el
    historial. Con `after`: los siguientes al último visto, para recuperar al reconectar.
    """
    query = select(Message).where(Message.conversation_id == conversation_id)
    if after is not None:
        query = query.where(Message.seq > after).order_by(Message.seq.asc())
    else:
        if before is not None:
            query = query.where(Message.seq < before)
        query = query.order_by(Message.seq.desc())

    rows = list(db.scalars(query.limit(limit + 1)))
    has_more = len(rows) > limit
    rows = rows[:limit]
    if after is None:
        rows.reverse()
    return rows, has_more


def mark_read(db: Session, conversation: Conversation, user_id: uuid.UUID, seq: int) -> None:
    """Avanza hasta dónde leyó el usuario: nunca retrocede ni pasa del último mensaje."""
    column = (
        Conversation.low_last_read_seq
        if user_id == conversation.user_low
        else Conversation.high_last_read_seq
    )
    db.execute(
        update(Conversation)
        .where(Conversation.id == conversation.id)
        .values({column: func.greatest(column, func.least(seq, Conversation.last_seq))})
    )
    db.commit()


def encode_conversation_cursor(conversation: Conversation) -> str:
    raw = f"{conversation.last_message_at.isoformat()}|{conversation.id}"
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_conversation_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        moment, conversation_id = base64.urlsafe_b64decode(padded).decode().split("|")
        parsed = datetime.fromisoformat(moment)
        if parsed.utcoffset() is None:
            raise ValueError
        return parsed, uuid.UUID(conversation_id)
    except (binascii.Error, UnicodeDecodeError, ValueError) as error:
        raise InvalidCursor("Invalid cursor") from error


def list_conversations(
    db: Session, user_id: uuid.UUID, limit: int, cursor: str | None = None
) -> tuple[list[ConversationSummary], str | None]:
    """Conversaciones con mensajes, de la más reciente a la más vieja."""
    query = select(Conversation).where(
        or_(Conversation.user_low == user_id, Conversation.user_high == user_id),
        Conversation.last_message_at.is_not(None),
    )
    if cursor is not None:
        moment, conversation_id = decode_conversation_cursor(cursor)
        query = query.where(
            tuple_(Conversation.last_message_at, Conversation.id)
            < tuple_(literal(moment), literal(conversation_id))
        )
    rows = list(
        db.scalars(
            query.order_by(Conversation.last_message_at.desc(), Conversation.id.desc()).limit(
                limit + 1
            )
        )
    )
    next_cursor = encode_conversation_cursor(rows[limit - 1]) if len(rows) > limit else None
    rows = rows[:limit]
    if not rows:
        return [], None

    ids = [conversation.id for conversation in rows]
    # Último mensaje y no leídos en una consulta cada uno, no una por conversación.
    last_messages = {
        message.conversation_id: message
        for message in db.scalars(
            select(Message)
            .where(Message.conversation_id.in_(ids))
            .distinct(Message.conversation_id)
            .order_by(Message.conversation_id, Message.seq.desc())
        )
    }
    read_seq = case(
        (Conversation.user_low == user_id, Conversation.low_last_read_seq),
        else_=Conversation.high_last_read_seq,
    )
    unread = dict(
        db.execute(
            select(Message.conversation_id, func.count())
            .join(Conversation, Conversation.id == Message.conversation_id)
            .where(
                and_(
                    Message.conversation_id.in_(ids),
                    Message.sender_id != user_id,
                    Message.seq > read_seq,
                )
            )
            .group_by(Message.conversation_id)
        ).all()
    )
    return (
        [
            ConversationSummary(
                conversation=conversation,
                last_message=last_messages.get(conversation.id),
                unread_count=unread.get(conversation.id, 0),
            )
            for conversation in rows
        ],
        next_cursor,
    )


def delete_user_data(db: Session, user_id: uuid.UUID) -> dict[str, int]:
    """Baja de cuenta (ADR 0005): borra los mensajes del usuario. Es idempotente.

    Las conversaciones quedan para el otro participante mientras conserven mensajes
    suyos; `last_seq` no se toca, así que un `seq` borrado nunca se reutiliza.
    """
    deleted_messages = db.execute(delete(Message).where(Message.sender_id == user_id)).rowcount
    db.execute(
        delete(PushOutbox).where(
            or_(PushOutbox.actor_id == user_id, PushOutbox.recipient_id == user_id)
        )
    )
    deleted_conversations = db.execute(
        delete(Conversation).where(
            or_(Conversation.user_low == user_id, Conversation.user_high == user_id),
            ~select(Message.seq).where(Message.conversation_id == Conversation.id).exists(),
        )
    ).rowcount
    db.commit()
    return {"deletedMessages": deleted_messages, "deletedConversations": deleted_conversations}
