import uuid

from fastapi import APIRouter, Depends

from app import repository
from app.auth import verify_internal_service
from app.database import in_db
from app.hub import CLOSE_UNAUTHORIZED, ConnectionRegistry, get_hub

router = APIRouter(prefix="/internal", tags=["internal"])


@router.post(
    "/users/{user_id}/deleted",
    status_code=200,
    dependencies=[Depends(verify_internal_service)],
)
async def delete_user(
    user_id: uuid.UUID,
    hub: ConnectionRegistry = Depends(get_hub),
) -> dict[str, int]:
    """Baja de cuenta (ADR 0005). Idempotente: la reconciliación de Identity puede reintentar."""
    hub.close_user(user_id, CLOSE_UNAUTHORIZED)
    return await in_db(repository.delete_user_data, user_id)
