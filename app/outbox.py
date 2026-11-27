"""Manda el outbox de push a notification-service (ADR 0007).

La ruta de destino es `POST /internal/push-events`; el contrato está en
`udesa-x/docs/specs/135-mensajes-directos.md`. Si notification-service no responde o rechaza
el evento, se reintenta con espera creciente. Con `NOTIFICATION_SERVICE_URL` vacío el proceso
no arranca y los eventos esperan, igual que en social-service.
"""

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.config import settings
from app.database import in_db
from app.models import PushOutbox
from app.observability import Telemetry

log = logging.getLogger(__name__)

EVENT_TYPE = "dm.message.created"
BATCH_SIZE = 50
# Espera después de cada intento fallido; desde el cuarto, cada 10 minutos.
BACKOFF_SECONDS = (5, 30, 120, 600)
RETENTION = timedelta(days=7)
# Mientras se manda un lote, sus eventos quedan reservados: otra vuelta no los toma.
LEASE = timedelta(minutes=5)

Sender = Callable[[dict], Awaitable[bool]]
UsernameResolver = Callable[[list[str]], Awaitable[dict[str, str]]]


@dataclass(frozen=True)
class ClaimedEvent:
    event_id: uuid.UUID
    conversation_id: uuid.UUID
    actor_id: uuid.UUID
    recipient_id: uuid.UUID
    occurred_at: datetime
    attempts: int


def is_enabled() -> bool:
    return bool(settings.notification_service_url and settings.internal_api_key)


def next_delay(attempts: int) -> timedelta:
    return timedelta(seconds=BACKOFF_SECONDS[min(attempts, len(BACKOFF_SECONDS)) - 1])


def build_payload(event: ClaimedEvent, actor_username: str) -> dict:
    """Sin el texto: el push dice quién escribió, no qué escribió."""
    return {
        "eventId": str(event.event_id),
        "type": EVENT_TYPE,
        "occurredAt": event.occurred_at.isoformat(),
        "actorId": str(event.actor_id),
        "actorUsername": actor_username,
        "recipientId": str(event.recipient_id),
        "target": {"type": "CONVERSATION", "id": str(event.conversation_id)},
    }


def http_sender(transport: httpx.AsyncBaseTransport | None = None) -> Sender:
    url = f"{settings.notification_service_url}/internal/push-events"

    async def send(payload: dict) -> bool:
        try:
            async with httpx.AsyncClient(timeout=2.0, transport=transport) as client:
                response = await client.post(
                    url, json=payload, headers={"X-Internal-Api-Key": settings.internal_api_key}
                )
        except httpx.RequestError as error:
            log.warning("notification-service no responde: %s", type(error).__name__)
            return False
        if not response.is_success:
            log.warning("notification-service rechazó el evento: status %s", response.status_code)
        return response.is_success

    return send


def http_username_resolver(transport: httpx.AsyncBaseTransport | None = None) -> UsernameResolver:
    url = f"{settings.identity_service_url}/internal/users/profiles"

    async def resolve(user_ids: list[str]) -> dict[str, str]:
        """Las cuentas suspendidas o eliminadas quedan afuera del resultado."""
        async with httpx.AsyncClient(
            timeout=settings.identity_service_timeout_ms / 1000, transport=transport
        ) as client:
            response = await client.post(
                url,
                json={"ids": user_ids},
                headers={"X-Internal-Api-Key": settings.internal_api_key},
            )
        response.raise_for_status()
        usernames = {}
        for entry in response.json():
            usernames[str(uuid.UUID(entry["id"]))] = entry["username"]
        return usernames

    return resolve


def claim_batch(db: Session, now: datetime) -> list[ClaimedEvent]:
    rows = list(
        db.scalars(
            select(PushOutbox)
            .where(PushOutbox.sent_at.is_(None), PushOutbox.next_attempt_at <= now)
            .order_by(PushOutbox.next_attempt_at)
            .limit(BATCH_SIZE)
            .with_for_update(skip_locked=True)
        )
    )
    claimed = [
        ClaimedEvent(
            event_id=row.event_id,
            conversation_id=row.conversation_id,
            actor_id=row.actor_id,
            recipient_id=row.recipient_id,
            occurred_at=row.occurred_at,
            attempts=row.attempts,
        )
        for row in rows
    ]
    for row in rows:
        row.next_attempt_at = now + LEASE
    db.commit()
    return claimed


def save_results(
    db: Session,
    sent: list[uuid.UUID],
    failed: list[ClaimedEvent],
    dropped: list[uuid.UUID],
    now: datetime,
) -> None:
    if sent:
        db.execute(update(PushOutbox).where(PushOutbox.event_id.in_(sent)).values(sent_at=now))
    for event in failed:
        attempts = event.attempts + 1
        db.execute(
            update(PushOutbox)
            .where(PushOutbox.event_id == event.event_id)
            .values(attempts=attempts, next_attempt_at=now + next_delay(attempts))
        )
    if dropped:
        db.execute(delete(PushOutbox).where(PushOutbox.event_id.in_(dropped)))
    db.execute(delete(PushOutbox).where(PushOutbox.sent_at < now - RETENTION))
    db.commit()


async def _dispatch_event(
    event: ClaimedEvent, usernames: dict[str, str] | None, send: Sender
) -> str:
    if usernames is None:
        return "retry"
    username = usernames.get(str(event.actor_id))
    if username is None:
        # Cuenta suspendida o eliminada: ya no corresponde avisar.
        return "failed"
    return "sent" if await send(build_payload(event, username)) else "retry"


async def dispatch_batch(
    send: Sender,
    resolve_usernames: UsernameResolver,
    now: datetime | None = None,
    *,
    telemetry: Telemetry | None = None,
) -> dict[str, int]:
    """Una vuelta, sin tener filas bloqueadas ni una transacción abierta durante la red."""
    moment = now or datetime.now(UTC)
    claimed = await in_db(claim_batch, moment)
    sent: list[uuid.UUID] = []
    failed: list[ClaimedEvent] = []
    dropped: list[uuid.UUID] = []

    if claimed:
        try:
            usernames = await resolve_usernames(sorted({str(e.actor_id) for e in claimed}))
        except Exception as error:  # identity caído o respuesta inválida
            log.warning("No se pudieron resolver los usernames: %s", type(error).__name__)
            usernames = None

        for event in claimed:
            if telemetry is None:
                outcome = await _dispatch_event(event, usernames, send)
            else:
                outcome = await telemetry.trace_push_dispatch(
                    _dispatch_event, event, usernames, send
                )
            if outcome == "sent":
                sent.append(event.event_id)
            elif outcome == "retry":
                failed.append(event)
            else:
                dropped.append(event.event_id)

    await in_db(save_results, sent, failed, dropped, moment)
    return {"sent": len(sent), "retry": len(failed), "dropped": len(dropped)}


async def run_dispatcher(telemetry: Telemetry | None = None) -> None:
    send = http_sender()
    resolve_usernames = http_username_resolver()
    while True:
        try:
            await dispatch_batch(send, resolve_usernames, telemetry=telemetry)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Falló una vuelta del outbox de push")
        await asyncio.sleep(settings.outbox_dispatch_interval_seconds)
