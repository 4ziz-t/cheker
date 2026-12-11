"""Фоновые задачи: опрос нод (скорость), проверки IP после падения скорости, T-800, сводка, очистка."""
import asyncio
import logging
import time
from datetime import datetime, timedelta

from sqlalchemy import delete

from app.core import integrations
from app.core.database import SessionLocal
from app.core.timeutils import local_tz, utcnow
from app.models import Event, UserSession
from app.services import investigation_service, settings_service
from app.services.domain_service import (
    check_many,
    refresh_dns,
    run_cycle,
    unlinked_domain_ids,
)
from app.services.node_service import poll_nodes
from app.services.summary import send_summary
from app.services.t800_sweep import t800_sweep

log = logging.getLogger(__name__)


class Scheduler:
    def __init__(self) -> None:
        self._tasks: list[asyncio.Task] = []
        self._wake_investigations = asyncio.Event()
        self._wake_unlinked = asyncio.Event()
        self.next_unlinked_check: float | None = None
        self._wake_nodes = asyncio.Event()
        self._wake_dns = asyncio.Event()
        self.next_node_poll: float | None = None
        self._wake_t800 = asyncio.Event()
        self.next_t800_sweep: float | None = None

    def start(self) -> None:
        self._tasks = [
            asyncio.create_task(self._investigations_loop(), name="investigations"),
            asyncio.create_task(self._unlinked_loop(), name="unlinked"),
            asyncio.create_task(self._summary_loop(), name="summary"),
        ]
        self._tasks.append(asyncio.create_task(self._nodes_loop(), name="nodes"))
        self._tasks.append(asyncio.create_task(self._dns_loop(), name="dns"))
        self._tasks.append(asyncio.create_task(self._t800_loop(), name="t800"))

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    def wake(self) -> None:
        """Пересчитать расписание (после изменения настроек)."""
        self._wake_unlinked.set()
        self._wake_nodes.set()
        self._wake_dns.set()
        self._wake_t800.set()
        # резервные IP по сохранению настроек не трогаем — это дорого (лимиты источников)

    async def _sleep_or_wake(self, event: asyncio.Event, seconds: float) -> bool:
        """True — разбудили досрочно."""
        event.clear()
        try:
            await asyncio.wait_for(event.wait(), timeout=max(seconds, 1))
            return True
        except asyncio.TimeoutError:
            return False

    async def _investigations_loop(self) -> None:
        """Проверки IP после падения скорости нод (по расписанию каждой проверки)."""
        await asyncio.sleep(10)
        while True:
            try:
                await investigation_service.tick()
            except Exception:  # noqa: BLE001
                log.exception("Ошибка проверок после падения скорости")
            await self._sleep_or_wake(self._wake_investigations, 20)

    async def _dns_loop(self) -> None:
        """Сверка IP доменов с DNS: если A-запись поменяли вручную, Cheker это увидит и проверит новый IP."""
        await asyncio.sleep(20)
        while True:
            minutes = 5
            try:
                async with SessionLocal() as db:
                    minutes = max(int(await settings_service.get(db, "dns_refresh_minutes")), 1)
                    changed = await refresh_dns(db)
                if changed:
                    log.info("A-записи изменились: %s", ", ".join(f"{d.name} → {ip}" for d, _, ip in changed))
                    await check_many([d.id for d, _, _ in changed])
            except Exception:  # noqa: BLE001
                log.exception("Ошибка сверки IP доменов с DNS")
            await self._sleep_or_wake(self._wake_dns, minutes * 60)

    async def _t800_loop(self) -> None:
        """T-800 проверяет все IP в базе каждые N минут (Настройки → Проверка → T-800; 0 — выключено)."""
        await asyncio.sleep(30)
        last_run = 0.0
        while True:
            async with SessionLocal() as db:
                minutes = int(await settings_service.get(db, "t800_sweep_minutes") or 0)
            if minutes <= 0:
                self.next_t800_sweep = None
                await self._sleep_or_wake(self._wake_t800, 3600)
                continue
            due = last_run + minutes * 60
            if time.time() >= due:
                last_run = time.time()
                try:
                    checked, rechecked = await t800_sweep()
                    if checked:
                        log.info("T-800: проверено IP — %d, на перепроверку — %d", checked, rechecked)
                except Exception:  # noqa: BLE001
                    log.exception("Ошибка проверки всех IP через T-800")
                due = last_run + minutes * 60
            self.next_t800_sweep = due
            await self._sleep_or_wake(self._wake_t800, due - time.time())

    def wake_investigations(self) -> None:
        self._wake_investigations.set()

    async def _unlinked_loop(self) -> None:
        """Проверка доменов/IP, к которым не привязана ни одна нода (если включено)."""
        await asyncio.sleep(15)
        while True:
            try:
                await self._unlinked_tick()
            except Exception:  # noqa: BLE001
                log.exception("Ошибка проверки доменов без ноды")
            await self._sleep_or_wake(self._wake_unlinked, 30)

    async def _unlinked_tick(self) -> None:
        async with SessionLocal() as db:
            cfg = await settings_service.get_all(db)
            if not cfg["unlinked_check_enabled"]:
                self.next_unlinked_check = None
                return
            interval = int(cfg["unlinked_check_interval_minutes"]) * 60
            last = float(await settings_service.get_state(db, "last_unlinked_check", 0) or 0)
            due = last + interval
            self.next_unlinked_check = due
            if time.time() < due:
                return
            ids = await unlinked_domain_ids(db)
            await settings_service.set_state(db, "last_unlinked_check", time.time())
            await db.commit()
        self.next_unlinked_check = time.time() + interval
        if ids:
            log.info("Проверка доменов без ноды: %d шт.", len(ids))
            await run_cycle(ids)

    async def _nodes_loop(self) -> None:
        await asyncio.sleep(2)
        last_run = 0.0
        while True:
            async with SessionLocal() as db:
                interval = int(await settings_service.get(db, "node_poll_interval_seconds"))
            due = last_run + interval
            if time.time() >= due and integrations.remnawave_configured():
                try:
                    await poll_nodes()
                except Exception:  # noqa: BLE001
                    log.exception("Ошибка опроса нод")
                last_run = time.time()
                due = last_run + interval
            self.next_node_poll = due
            await self._sleep_or_wake(self._wake_nodes, due - time.time())

    async def _summary_loop(self) -> None:
        while True:
            try:
                await self._summary_tick()
            except Exception:  # noqa: BLE001
                log.exception("Ошибка ежедневной сводки/очистки")
            await asyncio.sleep(30)

    async def _summary_tick(self) -> None:
        now_local = datetime.now(local_tz())
        today = now_local.date().isoformat()
        async with SessionLocal() as db:
            cfg = await settings_service.get_all(db)

            # очистка раз в сутки
            if await settings_service.get_state(db, "last_cleanup") != today:
                keep = int(cfg["events_retention_days"])
                await db.execute(delete(Event).where(Event.created_at < utcnow() - timedelta(days=keep)))
                await db.execute(delete(UserSession).where(UserSession.expires_at < utcnow()))
                await settings_service.set_state(db, "last_cleanup", today)
                await db.commit()

            if not cfg["daily_summary_enabled"]:
                return
            hh, mm = (int(x) for x in str(cfg["daily_summary_time"]).split(":"))
            if (now_local.hour, now_local.minute) < (hh, mm):
                return
            if await settings_service.get_state(db, "last_summary_date") == today:
                return
            await settings_service.set_state(db, "last_summary_date", today)
            await db.commit()
            # утренняя проверка всех IP через Red Atlas отключена: все IP теперь
            # регулярно проверяет T-800, отчёт строится по уже известным результатам
            await send_summary(db)


scheduler = Scheduler()
