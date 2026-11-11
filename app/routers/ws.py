import asyncio
import logging

from fastapi import APIRouter, Depends, WebSocket
from starlette.websockets import WebSocketState

from app.auth import IdentityUnavailable, InvalidToken, TokenValidator, get_token_validator
from app.config import settings
from app.hub import (
    CLOSE_POLICY_VIOLATION,
    CLOSE_TRY_AGAIN_LATER,
    CLOSE_UNAUTHORIZED,
    CloseRequest,
    Connection,
    ConnectionHub,
    get_hub,
)

log = logging.getLogger(__name__)
router = APIRouter()

SEND_TIMEOUT_SECONDS = 10


async def _write(websocket: WebSocket, connection: Connection) -> None:
    """Único lugar que escribe en el socket; termina cuando se pide cerrar o falla el envío."""
    while True:
        item = await connection.queue.get()
        if isinstance(item, CloseRequest):
            await websocket.close(code=item.code)
            return
        await asyncio.wait_for(websocket.send_json(item), SEND_TIMEOUT_SECONDS)


async def _read(websocket: WebSocket, hub: ConnectionHub, connection: Connection) -> None:
    """El socket es sólo de bajada: enviar se hace por POST, con los controles del Gateway."""
    while True:
        message = await websocket.receive()
        if message["type"] == "websocket.disconnect":
            return
        hub.close(connection, CLOSE_POLICY_VIOLATION)


async def _revalidate(
    authorization: str,
    validator: TokenValidator,
    hub: ConnectionHub,
    connection: Connection,
) -> None:
    """Una conexión abierta no pasa por el Gateway: cubre la sesión revocada o vencida."""
    while True:
        await asyncio.sleep(settings.ws_revalidate_seconds)
        try:
            await validator(authorization)
        except InvalidToken:
            hub.close(connection, CLOSE_UNAUTHORIZED)
            return
        except IdentityUnavailable:
            # Falla cerrado: sin Identity no se sigue entregando contenido privado.
            hub.close(connection, CLOSE_TRY_AGAIN_LATER)
            return


@router.websocket("/ws/messages")
async def messages_socket(
    websocket: WebSocket,
    validator: TokenValidator = Depends(get_token_validator),
    hub: ConnectionHub = Depends(get_hub),
) -> None:
    authorization = websocket.headers.get("authorization")
    try:
        user = await validator(authorization)
    except (InvalidToken, IdentityUnavailable):
        # Antes de aceptar, cerrar responde 403 al handshake. Quien entra por el
        # Gateway ya recibió ahí el 401 o el 503 que corresponde.
        await websocket.close(code=CLOSE_POLICY_VIOLATION)
        return

    await websocket.accept()
    connection = Connection(user.user_id)
    hub.add(connection)

    writer = asyncio.create_task(_write(websocket, connection))
    reader = asyncio.create_task(_read(websocket, hub, connection))
    revalidator = asyncio.create_task(_revalidate(authorization, validator, hub, connection))
    try:
        # El revalidador no corta la espera: pide el cierre y lo ejecuta el writer,
        # así el cliente recibe el código de cierre.
        await asyncio.wait({writer, reader}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        hub.remove(connection)
        for task in (writer, reader, revalidator):
            task.cancel()
        results = await asyncio.gather(writer, reader, revalidator, return_exceptions=True)
        for result in results:
            if isinstance(result, Exception) and not isinstance(result, asyncio.CancelledError):
                log.info("Conexión WebSocket terminada: %s", type(result).__name__)
        if websocket.application_state == WebSocketState.CONNECTED:
            try:
                await websocket.close(code=CLOSE_TRY_AGAIN_LATER)
            except RuntimeError:
                pass
