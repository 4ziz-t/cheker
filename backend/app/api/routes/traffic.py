"""Трафик пользователей Remnawave: список, «не следить», опрос сейчас, состояние модуля."""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import integrations
from app.core.database import get_db
from app.models import TrafficUser
from app.services import settings_service, traffic_service
from app.services.scheduler import scheduler

router = APIRouter(prefix="/traffic", tags=["traffic"])


def _ts(v: float | None) -> str | None:
    return datetime.fromtimestamp(v, timezone.utc).isoformat() if v else None


@router.get("/users")
async def users(
    sort: str = Query("24h", pattern="^(24h|1h|rate|new)$"),
    q: str = Query("", max_length=100),
    flagged: bool = False,
    limit: int = Query(100, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
):
    data = await traffic_service.user_rows(db, sort=sort, q=q.strip(), flagged=flagged, limit=limit)
    enabled = bool(await settings_service.get(db, "traffic_enabled"))
    last = await settings_service.get_state(db, "traffic_last_poll")
    data["status"] = {
        "enabled": enabled,
        "remnawave": integrations.remnawave_configured(),
        "last_poll_at": _ts(last),
        "next_poll_at": _ts(scheduler.next_traffic_poll) if enabled else None,
        "error": await settings_service.get_state(db, "traffic_last_error"),
    }
    return data


class MuteIn(BaseModel):
    muted: bool


@router.put("/users/{uuid}/mute")
async def mute(uuid: str, data: MuteIn, db: AsyncSession = Depends(get_db)):
    u = await db.get(TrafficUser, uuid)
    if u is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Пользователь не найден")
    u.muted = data.muted
    await db.commit()
    return {"uuid": uuid, "muted": u.muted}


@router.post("/poll")
async def poll_now(db: AsyncSession = Depends(get_db)):
    if not await settings_service.get(db, "traffic_enabled"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Мониторинг трафика выключен")
    if not integrations.remnawave_configured():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Remnawave не настроен (Настройки → Интеграции)")
    scheduler.poll_traffic_now()
    return {"ok": True}
