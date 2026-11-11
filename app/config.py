import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    identity_service_url: str
    identity_service_timeout_ms: int
    social_service_url: str
    social_service_timeout_ms: int
    notification_service_url: str
    internal_api_key: str
    outbox_dispatch_interval_seconds: float
    ws_revalidate_seconds: float
    ws_max_connections_per_user: int


settings = Settings(
    identity_service_url=os.environ.get("IDENTITY_SERVICE_URL", "http://localhost:8080").rstrip(
        "/"
    ),
    identity_service_timeout_ms=int(os.environ.get("IDENTITY_SERVICE_TIMEOUT_MS", "2000")),
    social_service_url=os.environ.get("SOCIAL_SERVICE_URL", "http://localhost:8000").rstrip("/"),
    social_service_timeout_ms=int(os.environ.get("SOCIAL_SERVICE_TIMEOUT_MS", "2000")),
    notification_service_url=os.environ.get("NOTIFICATION_SERVICE_URL", "").strip().rstrip("/"),
    internal_api_key=os.environ.get("INTERNAL_API_KEY", "").strip(),
    outbox_dispatch_interval_seconds=float(os.environ.get("OUTBOX_DISPATCH_INTERVAL_SECONDS", "5")),
    ws_revalidate_seconds=float(os.environ.get("WS_REVALIDATE_SECONDS", "60")),
    ws_max_connections_per_user=int(os.environ.get("WS_MAX_CONNECTIONS_PER_USER", "5")),
)
