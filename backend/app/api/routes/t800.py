"""Локации T-800 в России: список, автоустановка агента по SSH, ручное добавление, удаление."""
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import t800_store
from app.core.database import get_db
from app.services import t800_installer
from app.services.events import errors

router = APIRouter(prefix="/settings/t800", tags=["t800"])


class InstallIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    host: str = Field(..., min_length=7, max_length=64)
    password: str = Field(..., min_length=1, max_length=256)
    ssh_port: int = Field(22, ge=1, le=65535)
    username: str = Field("root", min_length=1, max_length=64)
    # True — переустановить, даже если на сервере уже работает агент
    force: bool = False


class ManualIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    url: str = Field(..., min_length=8, max_length=255)
    token: str = Field("", max_length=256)


class RenameIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)


def _list() -> list[dict]:
    return [
        {**t800_store.public(loc), "installing": t800_installer.is_running(loc["id"])}
        for loc in t800_store.all_locations()
    ]


@router.get("/locations")
async def list_locations():
    return _list()


@router.post("/locations/install")
async def install_location(data: InstallIn, db: AsyncSession = Depends(get_db)):
    """Подключиться к серверу по SSH и установить агент. Пароль нигде не сохраняется.

    Если агент там уже работает — он просто сохраняется в панели (без force).
    """
    try:
        host = t800_installer.validate_host(data.host)
    except ValueError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e)) from e
    # тот же сервер уже есть — переустанавливаем его (новый ключ, свежие файлы)
    existing = next((loc for loc in t800_store.all_locations() if loc.get("host") == host), None)
    if existing and t800_installer.is_running(existing["id"]):
        raise HTTPException(status.HTTP_409_CONFLICT, "На этот сервер установка уже идёт")
    loc_id = existing["id"] if existing else t800_store.new_id()
    await t800_store.upsert(db, {
        "id": loc_id,
        "name": data.name.strip(),
        "host": host,
        "url": existing.get("url", "") if existing else "",
        "token": existing.get("token", "") if existing else "",
        "status": "installing",
        "message": "установка начата",
        "log": [],
    })
    t800_installer.start_install(loc_id, host, data.password, data.ssh_port, data.username.strip(), data.force)
    return _list()


@router.post("/locations/manual")
async def add_manual(data: ManualIn, db: AsyncSession = Depends(get_db)):
    """Добавить уже работающий агент check-ip по URL и ключу."""
    url = data.url.strip().rstrip("/")
    if not url.startswith(("http://", "https://")):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "URL должен начинаться с http:// или https://")
    await t800_store.upsert(db, {
        "id": t800_store.new_id(),
        "name": data.name.strip(),
        "host": "",
        "url": url,
        "token": data.token.strip(),
        "status": "manual",
        "message": "добавлена вручную",
    })
    errors.active.pop("checker:t800", None)
    return _list()


@router.patch("/locations/{loc_id}")
async def rename_location(loc_id: str, data: RenameIn, db: AsyncSession = Depends(get_db)):
    if t800_store.get(loc_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Локация не найдена")
    await t800_store.patch(db, loc_id, name=data.name.strip())
    return _list()


@router.post("/locations/{loc_id}/cancel")
async def cancel_location(loc_id: str):
    if not t800_installer.cancel_install(loc_id):
        raise HTTPException(status.HTTP_409_CONFLICT, "Установка не идёт")
    return _list()


@router.delete("/locations/{loc_id}")
async def delete_location(loc_id: str, db: AsyncSession = Depends(get_db)):
    """Убрать локацию из Cheker. Сам агент на сервере остаётся (удаляется вручную)."""
    t800_installer.cancel_install(loc_id)
    if not await t800_store.remove(db, loc_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Локация не найдена")
    return _list()
