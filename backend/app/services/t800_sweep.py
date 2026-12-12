"""Периодическая проверка всех IP в базе через T-800 (по умолчанию каждые 5 минут).

T-800 дешёвый (свои локации, без лимитов), поэтому им можно часто проходить все IP:
  • ответ T-800 сохраняется у каждого IP (виден на странице домена);
  • итог IP — по-прежнему общий, большинством источников (свежий T-800 + прошлые ответы остальных);
  • если T-800 поменял мнение (был «доступен» — стал «бан» или наоборот) или общий итог
    по сохранённым ответам разошёлся с текущим — этот IP сразу проверяется заново всеми
    выбранными источниками. Уже эта полная проверка решает: бан/разбан, уведомление
    и смена IP (если включена автосмена).
"""
import asyncio
import json
import logging
import time
from dataclasses import dataclass

from sqlalchemy import select

from app.checkers import all_checkers
from app.checkers.t800 import remote_locations
from app.core.database import SessionLocal
from app.core.http import get_http
from app.models import Domain
from app.services import settings_service
from app.services.ip_check import aggregate_stored, effective_checkers

log = logging.getLogger(__name__)

PARALLEL = 5  # одновременных проверок IP


@dataclass
class T800SweepState:
    running: bool = False
    last_started_at: float | None = None
    last_finished_at: float | None = None
    checked: int = 0
    rechecked: int = 0


t800_state = T800SweepState()


def _load(details: str | None) -> dict:
    try:
        value = json.loads(details) if details else {}
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


async def t800_sweep() -> tuple[int, int]:
    """Один проход. Возвращает (сколько IP проверено, сколько отправлено на полную перепроверку)."""
    from app.services.domain_service import check_single_ip, domain_lock, hidden_domain_names

    if not remote_locations():
        return 0, 0  # локации не заданы — T-800 ничего не скажет

    t800_state.running = True
    t800_state.last_started_at = time.time()
    recheck: list[tuple[int, str]] = []
    checked = 0
    try:
        async with SessionLocal() as db:
            cfg = await settings_service.get_all(db)
            if "t800" not in cfg["enabled_checkers"]:
                return 0, 0  # T-800 выключен в настройках — не проверяем им вообще
            hidden = await hidden_domain_names(db)
            domains = [
                d for d in (await db.execute(select(Domain).where(Domain.enabled.is_(True)))).scalars().all()
                if d.name not in hidden and d.ip_check_enabled
            ]
            ips = sorted({e.ip for d in domains for e in d.ips})
            if not ips:
                return 0, 0

            checker = all_checkers()["t800"](get_http(), cfg)
            sem = asyncio.Semaphore(PARALLEL)

            async def run(ip: str):
                async with sem:
                    try:
                        return ip, await checker.check(ip)
                    except Exception as e:  # noqa: BLE001
                        log.warning("T-800 %s: %s", ip, e)
                        return ip, None

            results = dict(await asyncio.gather(*(run(ip) for ip in ips)))
            checked = sum(1 for r in results.values() if r is not None)

            for d in domains:
                async with domain_lock(d.id):
                    await db.refresh(d)
                    for entry in d.ips:
                        r = results.get(entry.ip)
                        if r is None:
                            continue
                        details = _load(entry.details)
                        prev = details.get("t800") if isinstance(details.get("t800"), dict) else {}
                        details["t800"] = {"blocked": r.blocked, "error": r.error, **r.details}
                        entry.details = json.dumps(details, ensure_ascii=False)

                        names = effective_checkers(entry.checker_list, cfg["enabled_checkers"])
                        if "t800" not in names:
                            continue  # T-800 для этого IP выключен — ответ только для справки
                        flipped = (
                            r.blocked is not None and prev.get("blocked") is not None
                            and r.blocked != prev.get("blocked")
                        )
                        agg = aggregate_stored(entry.ip, details, names)
                        drift = agg is not None and agg.blocked is not None and agg.blocked != entry.is_blocked
                        if flipped or drift:
                            recheck.append((d.id, entry.ip))
                    await db.commit()

        # полная перепроверка — по одной, каждая со своей сессией (смена IP, уведомления)
        for domain_id, ip in recheck:
            try:
                async with SessionLocal() as db:
                    d = await db.get(Domain, domain_id)
                    if d is None or not any(e.ip == ip for e in d.ips):
                        continue
                    log.info("T-800: у %s (%s) изменился результат — перепроверяю всеми источниками", ip, d.name)
                    await check_single_ip(db, d, ip)
            except Exception:  # noqa: BLE001
                log.exception("Ошибка перепроверки %s после T-800", ip)
    finally:
        t800_state.running = False
        t800_state.last_finished_at = time.time()
        t800_state.checked = checked
        t800_state.rechecked = len(recheck)
    return checked, len(recheck)
