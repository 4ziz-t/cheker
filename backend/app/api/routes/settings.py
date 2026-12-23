import asyncio

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.checkers import all_checkers
from app.core import integrations
from app.core.database import get_db
from app.core.http import get_http
from app.integrations import telegram
from app.integrations.cloudflare import CloudflareClient, CloudflareError
from app.integrations.remnawave import RemnawaveClient, RemnawaveError
from app.schemas import IntegrationsUpdate, SettingsUpdate
from app.services import settings_service
from app.services.events import errors
from app.services.scheduler import scheduler
from app.services.summary import build_summary

router = APIRouter(prefix="/settings", tags=["settings"])


@router.get("")
async def get_settings_(db: AsyncSession = Depends(get_db)):
    return {
        "values": await settings_service.get_all(db),
        "event_types": settings_service.EVENT_TYPES,
        "checkers": [
            {
                "name": c.name,
                "title": c.title,
                "description": c.description,
                "observation_only": bool(getattr(c, "observation_only", False)),
            }
            for c in all_checkers().values()
        ],
    }


@router.put("")
async def update_settings(data: SettingsUpdate, db: AsyncSession = Depends(get_db)):
    patch = data.model_dump(exclude_none=True)
    if "enabled_checkers" in patch:
        registry = all_checkers()
        unknown = set(patch["enabled_checkers"]) - set(registry)
        if unknown:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Неизвестные источники: {', '.join(unknown)}")
        # observation-only всегда остаются включёнными (только наблюдение, без голоса)
        for name, cls in registry.items():
            if getattr(cls, "observation_only", False) and name not in patch["enabled_checkers"]:
                patch["enabled_checkers"].append(name)
        voting = [n for n in patch["enabled_checkers"] if not getattr(registry.get(n), "observation_only", False)]
        if not voting:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "Нужен хотя бы один обычный источник проверки",
            )
    if "notify" in patch:
        current = await settings_service.get(db, "notify")
        patch["notify"] = {**current, **{k: v for k, v in patch["notify"].items()
                                         if k in settings_service.EVENT_TYPES}}
    before = await settings_service.get(db, "enabled_checkers")
    values = await settings_service.update(db, patch)
    scheduler.wake()
    if "enabled_checkers" in patch and list(values["enabled_checkers"]) != list(before):
        # источник выключили/включили — итог IP пересчитываем по ответам оставшихся источников;
        # где поменялся итог текущего IP — обычная проверка домена (уведомление, смена IP)
        from app.core.tasks import spawn
        from app.services.domain_service import check_many, recompute_stored

        changed_ids: list[int] = []
        await recompute_stored(db, changed_ids)
        if changed_ids:
            spawn(check_many(changed_ids))
    return {"values": values}


@router.get("/checkers/status")
async def checkers_status():
    """Состояние источников (например, остаток лимита Latency Lab)."""
    result: dict[str, str | None] = {}
    for name, cls in all_checkers().items():
        try:
            result[name] = await asyncio.wait_for(cls(get_http()).status(), timeout=15)
        except Exception as e:  # noqa: BLE001
            result[name] = f"Ошибка: {e.__class__.__name__}"
    return result


@router.post("/test-telegram")
async def test_telegram():
    try:
        await telegram.send_message("✅ <b>Тестовое уведомление</b>\nCheker на связи.")
    except telegram.TelegramError as e:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(e)) from e
    return {"ok": True}


@router.post("/test-summary")
async def test_summary(db: AsyncSession = Depends(get_db)):
    html_text, _ = await build_summary(db)
    try:
        await telegram.send_message(html_text)
    except telegram.TelegramError as e:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(e)) from e
    return {"ok": True}


# ------------------------------------------------------------ интеграции

@router.get("/integrations")
async def get_integrations():
    return {"fields": integrations.public_view(), "groups": integrations.GROUPS}


@router.put("/integrations")
async def update_integrations(data: IntegrationsUpdate, db: AsyncSession = Depends(get_db)):
    unknown = set(data.values) - set(integrations.FIELD_MAP)
    if unknown:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Неизвестные поля: {', '.join(sorted(unknown))}")
    for url_key, label in integrations.URL_FIELDS.items():
        url = data.values.get(url_key)
        if url and not url.strip().startswith(("http://", "https://")):
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                f"URL {label} должен начинаться с http:// или https://",
            )
    await integrations.update(db, data.values)
    errors.active.clear()  # после смены токенов ошибки перепроверятся заново
    scheduler.wake()
    return {"fields": integrations.public_view(), "groups": integrations.GROUPS}


@router.post("/integrations/test/{group}")
async def test_integration(group: str):
    try:
        if group == "remnawave":
            nodes = await RemnawaveClient().get_nodes()
            return {"ok": True, "message": f"Подключено, нод в панели: {len(nodes)}"}
        if group == "cloudflare":
            message = await CloudflareClient().verify_token()
            return {"ok": "не видит ни одной зоны" not in message, "message": message}
        if group == "telegram":
            n = await telegram.send_message("✅ <b>Тестовое уведомление</b>\nCheker на связи.")
            return {"ok": True, "message": f"Отправлено получателям: {n}"}
        if group == "telegram_traffic":
            n = await telegram.send_message(
                "✅ <b>Тестовое уведомление</b>\nСюда будут приходить уведомления о трафике.", traffic=True
            )
            own = bool(integrations.get("telegram_traffic_bot_token"))
            return {"ok": True, "message": f"Отправлено через {'отдельного' if own else 'основного'} бота, получателям: {n}"}
        if group in ("latencylab", "bschek", "t800"):
            msg = await all_checkers()[group](get_http()).status()
            ok = bool(msg) and not msg.startswith((
                "Ошибка", "Ключ не задан", "Токен не задан", "Не удалось", "URL не задан", "Локации не заданы",
            ))
            return {"ok": ok, "message": msg or "—"}
    except (RemnawaveError, CloudflareError, telegram.TelegramError) as e:
        return {"ok": False, "message": str(e)}
    raise HTTPException(status.HTTP_404_NOT_FOUND, "Неизвестная интеграция")


@router.get("/bschek/units")
async def bschek_units():
    """Единицы bschekbot (оператор × округ × Белый список) — для выбора в настройках."""
    from app.checkers.bschek import BschekChecker, BschekError

    try:
        units = await BschekChecker(get_http()).units()
    except BschekError as e:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(e)) from e
    return [
        {k: u.get(k) for k in ("op_key", "operator", "name", "region", "region_code", "dpi", "channel_state", "probeable")}
        for u in units
    ]
