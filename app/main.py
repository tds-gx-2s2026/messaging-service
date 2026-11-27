import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from app import outbox
from app.hub import CLOSE_SERVICE_RESTART, hub
from app.observability import initialize_telemetry
from app.routers import conversations, internal, ws


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    telemetry = initialize_telemetry(_app)
    dispatcher = None
    try:
        if outbox.is_enabled():
            dispatcher = asyncio.create_task(outbox.run_dispatcher(telemetry))
        yield
    finally:
        try:
            # Avisa antes de bajar, así la app reconecta y recupera con el GET.
            hub.close_all(CLOSE_SERVICE_RESTART)
            if dispatcher is not None:
                dispatcher.cancel()
                await asyncio.gather(dispatcher, return_exceptions=True)
        finally:
            if telemetry is not None:
                await telemetry.shutdown()


app = FastAPI(title="UdeSA-X Messaging Service", lifespan=lifespan)
app.include_router(conversations.router)
app.include_router(ws.router)
app.include_router(internal.router)


# Sólo fallas de la base o del pool: un error de programación de SQLAlchemy sigue siendo
# un 500, en vez de esconderse detrás de un 503 que parece una caída.
@app.exception_handler(DBAPIError)
@app.exception_handler(PoolTimeoutError)
async def database_unavailable(_request: Request, _error: Exception) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": "Database unavailable"})


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "messaging-service"}
