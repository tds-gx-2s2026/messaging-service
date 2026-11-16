import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from app import repository
from app.auth import AuthenticatedContext, get_current_user
from app.database import in_db
from app.hub import ConnectionRegistry, get_hub
from app.models import Conversation
from app.permissions import PermissionChecker, PermissionsUnavailable, get_permission_checker
from app.profiles import ProfileResolver, ProfilesUnavailable, UserSummary, get_profile_resolver
from app.schemas import (
    ConversationPage,
    ConversationResponse,
    MarkReadRequest,
    MessagePage,
    MessageResponse,
    OpenConversationRequest,
    SendMessageRequest,
)

router = APIRouter(prefix="/conversations", tags=["conversations"])

MAX_MESSAGE_PAGE = 50  # CA.4: al abrir un chat se cargan sólo los últimos 50.
MAX_CONVERSATION_PAGE = 50


async def _require_can_send(
    checker: PermissionChecker, sender_id: uuid.UUID, recipient_id: uuid.UUID
) -> None:
    try:
        allowed = await checker.can_send(sender_id, recipient_id)
    except PermissionsUnavailable:
        raise HTTPException(status_code=503, detail="Could not verify messaging permissions")
    if not allowed:
        raise HTTPException(status_code=403, detail="You cannot message this user")


async def _profiles(
    resolver: ProfileResolver, user_ids: list[uuid.UUID]
) -> dict[uuid.UUID, UserSummary]:
    try:
        return await resolver.resolve(user_ids)
    except ProfilesUnavailable:
        raise HTTPException(status_code=503, detail="Identity service unavailable")


async def _require_conversation(conversation_id: uuid.UUID, user_id: uuid.UUID) -> Conversation:
    conversation = await in_db(repository.get_conversation_for, conversation_id, user_id)
    if conversation is None:
        # Inexistente o ajena responden igual, para no revelar qué conversaciones existen.
        raise HTTPException(status_code=404, detail="Conversation not found")
    return conversation


@router.post("", response_model=ConversationResponse)
async def open_conversation(
    body: OpenConversationRequest,
    user: AuthenticatedContext = Depends(get_current_user),
    checker: PermissionChecker = Depends(get_permission_checker),
    resolver: ProfileResolver = Depends(get_profile_resolver),
) -> ConversationResponse:
    if body.recipientId == user.user_id:
        raise HTTPException(status_code=422, detail="You cannot message yourself")
    await _require_can_send(checker, user.user_id, body.recipientId)
    conversation = await in_db(
        repository.get_or_create_conversation, user.user_id, body.recipientId
    )
    summary = repository.ConversationSummary(conversation, None, 0)
    profiles = await _profiles(resolver, [body.recipientId])
    return ConversationResponse.from_summary(summary, user.user_id, profiles)


@router.get("", response_model=ConversationPage)
async def list_conversations(
    limit: int = Query(default=20, ge=1, le=MAX_CONVERSATION_PAGE),
    cursor: str | None = Query(default=None, max_length=256),
    user: AuthenticatedContext = Depends(get_current_user),
    resolver: ProfileResolver = Depends(get_profile_resolver),
) -> ConversationPage:
    try:
        summaries, next_cursor = await in_db(
            repository.list_conversations, user.user_id, limit, cursor
        )
    except repository.InvalidCursor:
        raise HTTPException(status_code=422, detail="Invalid cursor")
    profiles = await _profiles(
        resolver, [s.conversation.other_participant(user.user_id) for s in summaries]
    )
    return ConversationPage(
        items=[ConversationResponse.from_summary(s, user.user_id, profiles) for s in summaries],
        nextCursor=next_cursor,
    )


@router.get("/{conversation_id}/messages", response_model=MessagePage)
async def list_messages(
    conversation_id: uuid.UUID,
    limit: int = Query(default=MAX_MESSAGE_PAGE, ge=1, le=MAX_MESSAGE_PAGE),
    before: int | None = Query(default=None, ge=1),
    after: int | None = Query(default=None, ge=0),
    user: AuthenticatedContext = Depends(get_current_user),
) -> MessagePage:
    if before is not None and after is not None:
        raise HTTPException(status_code=422, detail="Use either before or after, not both")
    await _require_conversation(conversation_id, user.user_id)
    rows, has_more = await in_db(repository.list_messages, conversation_id, limit, before, after)
    return MessagePage(items=[MessageResponse.from_model(row) for row in rows], hasMore=has_more)


@router.post("/{conversation_id}/messages", response_model=MessageResponse, status_code=201)
async def send_message(
    conversation_id: uuid.UUID,
    body: SendMessageRequest,
    response: Response,
    user: AuthenticatedContext = Depends(get_current_user),
    checker: PermissionChecker = Depends(get_permission_checker),
    hub: ConnectionRegistry = Depends(get_hub),
) -> MessageResponse:
    conversation = await _require_conversation(conversation_id, user.user_id)
    recipient_id = conversation.other_participant(user.user_id)
    # CA.1 se revalida en cada envío: dejar de seguirse o bloquearse corta la conversación.
    await _require_can_send(checker, user.user_id, recipient_id)

    # CA.3: sin ninguna conexión abierta se deja el push en el outbox, en la misma
    # transacción. Si está conectado, el evento va por el WebSocket y, de perderse, el
    # mensaje sigue guardado y la app lo trae con el GET.
    result = await in_db(
        repository.insert_message,
        conversation_id,
        user.user_id,
        body.clientMessageId,
        body.text,
        enqueue_push=not hub.is_connected(recipient_id),
    )
    if result is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    message, created = result
    payload = MessageResponse.from_model(message)
    if not created:
        response.status_code = status.HTTP_200_OK
        return payload

    event = {"type": "message.created", "message": payload.model_dump(mode="json")}
    hub.publish(recipient_id, event)
    # También a las otras conexiones de quien envió, para sus otros dispositivos.
    hub.publish(user.user_id, event)
    return payload


@router.post("/{conversation_id}/read", status_code=204)
async def mark_read(
    conversation_id: uuid.UUID,
    body: MarkReadRequest,
    user: AuthenticatedContext = Depends(get_current_user),
) -> None:
    conversation = await _require_conversation(conversation_id, user.user_id)
    await in_db(repository.mark_read, conversation, user.user_id, body.lastReadSeq)
