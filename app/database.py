import os
from collections.abc import Callable
from typing import TypeVar

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, declarative_base, sessionmaker
from starlette.concurrency import run_in_threadpool

load_dotenv()

DATABASE_URL = os.environ["DATABASE_URL"]

engine = create_engine(DATABASE_URL, pool_pre_ping=True)
# expire_on_commit=False: las filas se leen después de cerrar la sesión, ya en el
# event loop, para responder y publicar por WebSocket.
SessionLocal = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)

Base = declarative_base()

T = TypeVar("T")


async def in_db(operation: Callable[..., T], *args, **kwargs) -> T:
    """Corre una operación síncrona de base de datos (psycopg2) fuera del event loop.

    Las rutas son `async` porque publican en las conexiones WebSocket, que viven
    en el loop; un query síncrono ahí frenaría todas las conexiones abiertas.
    """

    def run() -> T:
        db: Session = SessionLocal()
        try:
            return operation(db, *args, **kwargs)
        finally:
            db.close()

    return await run_in_threadpool(run)
