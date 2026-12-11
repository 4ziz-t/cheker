"""Локации T-800 в России: сколько угодно серверов с агентом check-ip.

Хранятся в SQLite (одна запись настроек «t800.locations», JSON-список) и в памяти процесса,
чтобы чекер мог читать их синхронно. Пароли от серверов НЕ хранятся — только URL и API-ключ агента.

Запись локации:
  id       — короткий идентификатор
  name     — название («Москва · МТС»)
  host     — IP сервера (для автоустановки; у добавленных вручную может быть пустым)
  url      — https://<ip>.nip.io — адрес API агента
  token    — X-Api-Key агента
  status   — installing | ready | error | manual
  message  — короткий текст состояния
  log      — последние строки журнала установки
"""
import json
import secrets
import time
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings

KEY = "t800.locations"
LOG_LINES = 200

_locations: list[dict[str, Any]] = []


def all_locations() -> list[dict[str, Any]]:
    return [dict(loc) for loc in _locations]


def get(loc_id: str) -> dict[str, Any] | None:
    return next((dict(loc) for loc in _locations if loc["id"] == loc_id), None)


def active() -> list[dict[str, Any]]:
    """Локации, которые участвуют в проверках: установлены (или добавлены вручную) и с URL."""
    return [dict(loc) for loc in _locations if loc.get("url") and loc.get("status") in ("ready", "manual")]


def new_id() -> str:
    return secrets.token_hex(4)


async def _save(db: AsyncSession) -> None:
    from app.models import Setting

    data = json.dumps(_locations, ensure_ascii=False)
    row = await db.get(Setting, KEY)
    if row:
        row.value = data
    else:
        db.add(Setting(key=KEY, value=data))
    await db.commit()


async def _legacy(db: AsyncSession) -> list[dict[str, Any]]:
    """Старые две локации (поля «Локация 1/2» в интеграциях или .env) — переносим в список один раз."""
    from app.models import Setting

    env = get_settings()
    result = []
    for slot, (name_key, url_key, token_key) in enumerate(
        (("t800_name", "t800_url", "t800_token"), ("t800_2_name", "t800_2_url", "t800_2_token")), start=1
    ):
        values = {}
        for k in (name_key, url_key, token_key):
            row = await db.get(Setting, "integration." + k)
            try:
                v = str(json.loads(row.value) or "") if row else ""
            except ValueError:
                v = ""
            values[k] = (v or str(getattr(env, k, "") or "")).strip()
        url = values[url_key].rstrip("/")
        if not url:
            continue
        result.append({
            "id": new_id(),
            "name": values[name_key] or f"Локация {slot}",
            "host": "",
            "url": url,
            "token": values[token_key],
            "status": "manual",
            "message": "перенесена из прежних настроек",
            "log": [],
            "created_at": time.time(),
        })
    return result


async def load(db: AsyncSession) -> None:
    from app.models import Setting

    row = await db.get(Setting, KEY)
    _locations.clear()
    if row is None:
        _locations.extend(await _legacy(db))
        await _save(db)
        return
    try:
        data = json.loads(row.value)
    except ValueError:
        data = []
    for loc in data if isinstance(data, list) else []:
        if isinstance(loc, dict) and loc.get("id"):
            # установка прервалась перезапуском Cheker — больше она не идёт
            if loc.get("status") == "installing":
                loc["status"] = "error"
                loc["message"] = "установка прервана перезапуском Cheker — запустите заново"
            _locations.append(loc)


async def upsert(db: AsyncSession, loc: dict[str, Any]) -> dict[str, Any]:
    for i, cur in enumerate(_locations):
        if cur["id"] == loc["id"]:
            _locations[i] = {**cur, **loc}
            break
    else:
        _locations.append({"log": [], "created_at": time.time(), **loc})
    await _save(db)
    return get(loc["id"])  # type: ignore[return-value]


async def patch(db: AsyncSession, loc_id: str, **fields: Any) -> None:
    for cur in _locations:
        if cur["id"] == loc_id:
            cur.update(fields)
            await _save(db)
            return


async def append_log(db: AsyncSession, loc_id: str, lines: list[str], save: bool = True) -> None:
    for cur in _locations:
        if cur["id"] == loc_id:
            log = (cur.get("log") or []) + [ln for ln in lines if ln.strip()]
            cur["log"] = log[-LOG_LINES:]
            if save:
                await _save(db)
            return


async def remove(db: AsyncSession, loc_id: str) -> bool:
    before = len(_locations)
    _locations[:] = [loc for loc in _locations if loc["id"] != loc_id]
    if len(_locations) == before:
        return False
    await _save(db)
    return True


def mask(value: str) -> str:
    if not value:
        return ""
    return f"{value[:3]}••••{value[-4:]}" if len(value) > 8 else "•" * len(value)


def public(loc: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in loc.items() if k != "token"}
    out["token"] = mask(loc.get("token") or "")
    out["has_token"] = bool(loc.get("token"))
    return out
