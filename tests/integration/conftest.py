import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from alembic import command
from alembic.config import Config
from app import auth, permissions
from app.database import engine
from app.main import app


class FakePermissions:
    """Reemplaza a social e identity: por defecto todos pueden escribirse."""

    def __init__(self) -> None:
        self.allowed = True
        self.unavailable = False

    async def can_send(self, _sender_id, _recipient_id) -> bool:
        if self.unavailable:
            raise permissions.PermissionsUnavailable
        return self.allowed


class FakeIdentity:
    """El token es el id del usuario; `revoked` simula sesiones vencidas o dadas de baja."""

    def __init__(self) -> None:
        self.revoked: set[str] = set()
        self.unavailable = False

    async def __call__(self, authorization) -> auth.AuthenticatedContext:
        if self.unavailable:
            raise auth.IdentityUnavailable
        if not authorization or not authorization.startswith("Bearer "):
            raise auth.InvalidToken
        token = authorization.removeprefix("Bearer ")
        if token in self.revoked:
            raise auth.InvalidToken
        return auth.AuthenticatedContext(user_id=uuid.UUID(token), role="USER", sid="sid")


@pytest.fixture(scope="session", autouse=True)
def migrated_database():
    with engine.begin() as connection:
        connection.execute(text("DROP SCHEMA public CASCADE"))
        connection.execute(text("CREATE SCHEMA public"))
    command.upgrade(Config("alembic.ini"), "head")


@pytest.fixture(autouse=True)
def clean_tables():
    yield
    with engine.begin() as connection:
        connection.execute(text("TRUNCATE push_outbox, messages, conversations CASCADE"))


@pytest.fixture
def fake_permissions():
    fake = FakePermissions()
    app.dependency_overrides[permissions.get_permission_checker] = lambda: fake
    yield fake
    app.dependency_overrides.pop(permissions.get_permission_checker, None)


@pytest.fixture
def fake_identity():
    fake = FakeIdentity()
    app.dependency_overrides[auth.get_token_validator] = lambda: fake
    yield fake
    app.dependency_overrides.pop(auth.get_token_validator, None)


@pytest.fixture
def client(fake_permissions, fake_identity):
    with TestClient(app) as test_client:
        yield test_client


def bearer(user_id: uuid.UUID) -> dict[str, str]:
    return {"Authorization": f"Bearer {user_id}"}


def open_conversation(client, sender: uuid.UUID, recipient: uuid.UUID) -> str:
    response = client.post(
        "/conversations", json={"recipientId": str(recipient)}, headers=bearer(sender)
    )
    assert response.status_code == 200, response.text
    return response.json()["id"]


def send(client, sender: uuid.UUID, conversation_id: str, text_: str = "hola", client_id=None):
    return client.post(
        f"/conversations/{conversation_id}/messages",
        json={"clientMessageId": str(client_id or uuid.uuid4()), "text": text_},
        headers=bearer(sender),
    )
