"""Логика доменов: синхронизация A-записи, проверка пула IP, автосмена."""
import asyncio
import contextlib
import json
import logging
import socket
import time
from collections import defaultdict
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.checkers import all_checkers
from app.checkers import atlas as atlas_checker
from app.core import integrations
from app.core.database import SessionLocal
from app.core.timeutils import utcnow
from app.integrations.cloudflare import CloudflareClient, CloudflareError
from app.models import Domain, DomainIP
from app.models.domain import DomainKind, DomainSource, DomainStatus
from app.schemas import is_ipv4
from app.services import settings_service
from app.services.events import errors, record
from app.services.ip_check import AggregatedResult, IPCheckCache, aggregate_stored, effective_checkers

log = logging.getLogger(__name__)

_domain_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
_cycle_lock = asyncio.Lock()


class DnsConflictError(Exception):
    pass


IP_CHECK_OFF = "Проверка IP для этого домена выключена (переключатель «Проверка IP» на странице домена)"


class IpCheckDisabled(Exception):
    """У домена выключена «Проверка IP»."""


def ensure_ip_in_pool(domain: Domain, ip: str, *, front: bool = True) -> DomainIP:
    """Гарантирует, что IP есть в пуле домена. Если нет — добавляет (по умолчанию в начало).

    Нужно, когда A-запись поменяли вне Cheker: current_ip обновляется, но без этого
    новый адрес не попадал в список IP и проверялся «мимо» пула.
    """
    ip = (ip or "").strip()
    for entry in domain.ips:
        if entry.ip == ip:
            return entry
    if front:
        for entry in domain.ips:
            entry.position += 1
        entry = DomainIP(ip=ip, position=0, domain_id=domain.id)
        domain.ips.insert(0, entry)
    else:
        entry = DomainIP(ip=ip, position=len(domain.ips), domain_id=domain.id)
        domain.ips.append(entry)
    return entry


@dataclass
class CycleState:
    running: bool = False
    last_started_at: float | None = None
    last_finished_at: float | None = None
    last_duration: float | None = None
    checked_domains: int = 0
    total: int = 0          # сколько доменов в текущей проверке
    task: asyncio.Task | None = None  # запущенная по кнопке проверка — чтобы её можно было отменить


cycle_state = CycleState()


def domain_lock(domain_id: int) -> asyncio.Lock:
    return _domain_locks[domain_id]


# ---------------------------------------------------------------- DNS

async def sync_dns(db: AsyncSession, domain: Domain) -> None:
    """Читает A-запись из Cloudflare и обновляет current_ip."""
    cf = CloudflareClient()
    if not domain.cf_zone_id:
        domain.cf_zone_id = await cf.find_zone_id(domain.name)
    records = await cf.get_a_records(domain.cf_zone_id, domain.name)
    if len(records) > 1:
        ips = ", ".join(r.content for r in records)
        raise DnsConflictError(f"У домена {len(records)} A-записи ({ips}), должна быть одна")

    new_ip = records[0].content if records else None
    domain.cf_record_id = records[0].id if records else None
    old_ip = domain.current_ip
    domain.current_ip = new_ip
    if new_ip:
        ensure_ip_in_pool(domain, new_ip, front=True)
    if old_ip and new_ip != old_ip:
        await record(
            db, "dns_changed", "A-запись изменена вне панели",
            f"{domain.name}: {old_ip} → {new_ip or 'запись удалена'}",
            level="warning", domain=domain.name, ip=new_ip, emoji="✏️",
        )


async def _write_a_record(cf: CloudflareClient, domain: Domain, new_ip: str) -> None:
    if domain.cf_record_id:
        try:
            await cf.update_a_record(domain.cf_zone_id, domain.cf_record_id, new_ip)
            return
        except CloudflareError:
            domain.cf_record_id = None  # запись могли удалить — попробуем найти заново
    records = await cf.get_a_records(domain.cf_zone_id, domain.name)
    if len(records) > 1:
        raise DnsConflictError(f"У домена {len(records)} A-записи, должна быть одна")
    if records:
        rec = await cf.update_a_record(domain.cf_zone_id, records[0].id, new_ip)
    else:
        rec = await cf.create_a_record(domain.cf_zone_id, domain.name, new_ip)
    domain.cf_record_id = rec.id


async def _verify_a_record(cf: CloudflareClient, domain: Domain, new_ip: str) -> str | None:
    """Что сейчас в A-записи по данным Cloudflare (None — записи нет)."""
    await asyncio.sleep(1.5)
    records = await cf.get_a_records(domain.cf_zone_id, domain.name)
    if records:
        domain.cf_record_id = records[0].id
        return records[0].content
    return None


async def switch_ip(
    db: AsyncSession, domain: Domain, new_ip: str, *, manual: bool, reason: str = "",
    tg_text: str | None = None, log_event: bool = True,
) -> str | None:
    """Меняет A-запись в Cloudflare и проверяет, что смена действительно применилась.

    Бросает CloudflareError при ошибке (в том числе если Cloudflare принял запрос, но запись не поменялась).
    log_event=False — событие запишет вызывающий (например, после проверки остальных IP).
    Возвращает прежний IP.
    """
    cf = CloudflareClient()
    if not domain.cf_zone_id:
        domain.cf_zone_id = await cf.find_zone_id(domain.name)

    # API иногда отвечает «ок», а запись не меняется — сверяем и при необходимости повторяем
    actual: str | None = None
    for _attempt in range(3):
        await _write_a_record(cf, domain, new_ip)
        actual = await _verify_a_record(cf, domain, new_ip)
        if actual == new_ip:
            break
        log.warning("%s: Cloudflare не применил смену на %s (сейчас %s), повторяю", domain.name, new_ip, actual)
    if actual != new_ip:
        raise CloudflareError(f"Cloudflare не применил смену: в A-записи {actual or 'пусто'}, а не {new_ip}")

    old_ip = domain.current_ip
    domain.current_ip = new_ip
    domain.last_switch_at = utcnow()

    entry = next((e for e in domain.ips if e.ip == new_ip), None)
    if entry is None or entry.is_blocked is None:
        domain.status, domain.status_message = DomainStatus.UNKNOWN, "IP ещё не проверен"
    elif entry.is_blocked:
        domain.status, domain.status_message = DomainStatus.BLOCKED, "Назначен IP, который числится в бане"
    else:
        domain.status, domain.status_message = DomainStatus.OK, ""
        domain.no_ips_alerted = False
    await db.commit()

    if log_event:
        await log_switch(db, domain, old_ip, new_ip, manual=manual, reason=reason, tg_text=tg_text)
    return old_ip


async def log_switch(
    db: AsyncSession, domain: Domain, old_ip: str | None, new_ip: str, *, manual: bool, reason: str = "",
    tg_text: str | None = None,
) -> None:
    kind = "ip_switched_manual" if manual else "ip_switched_auto"
    title = "Ручная смена IP" if manual else "IP заменён автоматически"
    msg = f"{domain.name}: {old_ip or '—'} → {new_ip} (A-запись в Cloudflare проверена)"
    if reason:
        msg += f"\nПричина: {reason}"
    await record(db, kind, title, msg, level="success" if not manual else "info",
                 domain=domain.name, ip=new_ip, emoji="🔁", tg_text=tg_text)


async def _find_candidate(
    db: AsyncSession, domain: Domain, current_ip: str | None, cache: IPCheckCache
) -> str | None:
    """Первый живой IP для замены.

    Порядок: сначала «зелёные» (при прошлой проверке были доступны), потом непроверенные,
    потом те, что были в бане (их могли разбанить) — внутри каждой группы по порядку списка.
    Каждый кандидат проверяется прямо перед подстановкой (результат кэшируется на цикл).
    """
    rank = {False: 0, None: 1, True: 2}
    ips = sorted(
        (e for e in domain.ips if e.ip != current_ip),
        key=lambda e: (rank.get(e.is_blocked, 1), e.position),
    )
    for entry in ips:
        res = await cache.get(entry.ip, domain.check_port, entry.checker_list)
        await _report_checker_errors(db, res)
        await _apply_result(db, domain, entry, res)
        await db.commit()
        if res.blocked is False:
            return entry.ip
    return None


async def detect_current_ip(name: str) -> tuple[str | None, str]:
    """Определяет текущий IP домена: сначала A-запись в Cloudflare, затем обычный DNS.

    Возвращает (ip, источник). Источник: cloudflare | dns | none.
    """
    if integrations.cloudflare_configured():
        try:
            cf = CloudflareClient()
            zone = await cf.find_zone_id(name)
            records = await cf.get_a_records(zone, name)
            if records:
                return records[0].content, "cloudflare"
        except CloudflareError as e:
            log.info("Cloudflare не дал IP для %s: %s", name, e)
    try:
        loop = asyncio.get_running_loop()
        infos = await asyncio.wait_for(
            loop.getaddrinfo(name, None, family=socket.AF_INET, type=socket.SOCK_STREAM), timeout=10
        )
        if infos:
            return infos[0][4][0], "dns"
    except (OSError, asyncio.TimeoutError):
        pass
    return None, "none"


IGNORED_KEY = "ignored_node_addresses"


async def get_ignored(db: AsyncSession) -> list[str]:
    return list(await settings_service.get_state(db, IGNORED_KEY, []))


async def set_ignored(db: AsyncSession, name: str, ignored: bool) -> None:
    items = set(await get_ignored(db))
    (items.add if ignored else items.discard)(name)
    await settings_service.set_state(db, IGNORED_KEY, sorted(items))
    await db.commit()


async def create_entry(
    db: AsyncSession,
    name: str,
    *,
    ips: list[str] | None = None,
    auto_switch: bool = False,
    enabled: bool = True,
    notes: str = "",
    source: str = DomainSource.MANUAL,
    check_port: int | None = None,
) -> tuple[Domain, str | None, str]:
    """Создаёт домен (или запись-IP). Текущий IP домена определяется автоматически
    и добавляется в список для проверки. Возвращает (домен, найденный IP, источник)."""
    ips = list(ips or [])
    if is_ipv4(name):
        kind, detected, src = DomainKind.IP, name, "ip"
        ips, auto_switch = [name], False
    else:
        kind = DomainKind.DOMAIN
        detected, src = await detect_current_ip(name)
        if detected and detected not in ips:
            ips.insert(0, detected)

    d = Domain(
        name=name, kind=kind, source=source, auto_switch=auto_switch, enabled=enabled,
        notes=notes, check_port=check_port, current_ip=detected,
    )
    d.ips = [DomainIP(ip=ip, position=i) for i, ip in enumerate(ips)]
    db.add(d)
    await db.commit()
    await db.refresh(d)
    return d, detected, src


# ---------------------------------------------------------------- проверка

async def _report_checker_errors(db: AsyncSession, res: AggregatedResult) -> None:
    registry = all_checkers()
    for r in res.results:
        cls = registry.get(r.checker)
        title = f"источник {cls.title if cls else r.checker}"
        if r.error:
            await errors.report(db, f"checker:{r.checker}", title, r.error)
        else:
            await errors.resolve(db, f"checker:{r.checker}", title)


async def _apply_result(db: AsyncSession, domain: Domain, entry: DomainIP, res: AggregatedResult) -> None:
    now = utcnow()
    entry.last_checked_at = now
    details = res.to_details()
    # ответы источников, которые в этот раз не спрашивали (выключены для IP), оставляем с пометкой
    try:
        old = json.loads(entry.details) if entry.details else {}
    except ValueError:
        old = {}
    for name, value in old.items() if isinstance(old, dict) else []:
        if name not in details and name != "none" and isinstance(value, dict):
            details[name] = {**value, "stale": True}
    entry.details = json.dumps(details, ensure_ascii=False)
    entry.last_error = "; ".join(res.errors) or None
    if res.blocked is None:
        return

    prev = entry.is_blocked
    entry.is_blocked = res.blocked
    is_current = entry.ip == domain.current_ip
    role = "текущий IP домена" if is_current else "резервный IP"

    if res.blocked and prev is not True:
        entry.blocked_since = now
        await notify_ip_change(
            db, domain, entry.ip, True, role,
            notify=not is_current,  # о текущем IP придёт отдельное уведомление: «Замена» / «Бан без замены»
        )
    elif not res.blocked and prev is True:
        entry.blocked_since = None
        await notify_ip_change(db, domain, entry.ip, False, role)


async def notify_ip_change(
    db: AsyncSession, domain: Domain, ip: str, blocked: bool, role: str, note: str = "", notify: bool = True
) -> None:
    """Событие «IP в бане» / «IP разбанен»; в Telegram — с доменом и нодой (ссылка на ноду в Cheker)."""
    from app.services import notices  # локально: notices импортирует модели

    suffix = f", {note}" if note else ""
    await record(
        db, "ip_blocked" if blocked else "ip_unblocked", "IP в бане" if blocked else "IP разбанен",
        f"{ip} — {domain.name} ({role}){suffix}",
        level=("error" if ip == domain.current_ip else "warning") if blocked else "success",
        domain=domain.name, ip=ip, emoji="⛔" if blocked else "🟢",
        tg_text=await notices.ip_status(db, domain, ip, blocked, role, note),
        notify=notify,
    )


async def _set_status(db: AsyncSession, domain: Domain, status: str, message: str = "") -> None:
    domain.status, domain.status_message = status, message
    await db.commit()


async def process_domain(
    db: AsyncSession, domain: Domain, cache: IPCheckCache, global_auto: bool, all_ips: bool = False
) -> None:
    async with domain_lock(domain.id):
        # список IP могли изменить из панели, пока шёл цикл
        await db.refresh(domain)
        if not domain.ip_check_enabled:
            return  # «Проверка IP» выключена — IP этого домена нигде не проверяются
        domain.last_checked_at = utcnow()

        if domain.kind == DomainKind.IP:
            await _process_ip_entry(db, domain, cache)
            return

        # 1. Текущий IP берём без Cloudflare: сохранённый, а если его нет — из обычного DNS.
        #    В Cloudflare идём только если IP в бане и его нужно менять.
        dns_ip = await resolve_dns(domain.name)
        if dns_ip:
            domain.current_ip = dns_ip
            # A-запись могли сменить у хостера — новый IP сразу в пул, иначе он только
            # в «Текущий IP» и не участвует в проверках/автосмене
            ensure_ip_in_pool(domain, dns_ip, front=True)
        if not domain.current_ip:
            await _set_status(db, domain, DomainStatus.NO_RECORD, "Домен не резолвится — нет текущего IP")
            return

        # пустой список — добавляем текущий IP домена, чтобы было что проверять
        if not domain.ips:
            ensure_ip_in_pool(domain, domain.current_ip, front=True)
            await db.commit()
            await db.refresh(domain)

        # 2. Проверяем только текущий IP — экономим запросы к источникам.
        #    Резервные IP проверяются, только когда нужно на что-то переключиться.
        current_entry = next((e for e in domain.ips if e.ip == domain.current_ip), None)
        res = await cache.get(domain.current_ip, domain.check_port, current_entry.checker_list if current_entry else None)
        await _report_checker_errors(db, res)
        if current_entry is not None:
            await _apply_result(db, domain, current_entry, res)
        # all_ips — проверить и резервные IP (новая нода или кнопка ↻ на вкладке «Ноды»).
        # Результаты попадают в тот же кэш, поэтому при смене IP повторно не тратятся запросы.
        if all_ips:
            for entry in domain.ips:
                if entry.ip == domain.current_ip:
                    continue
                other = await cache.get(entry.ip, domain.check_port, entry.checker_list)
                await _report_checker_errors(db, other)
                await _apply_result(db, domain, entry, other)
        await db.commit()

        # 3. решение
        if res.blocked is True:
            auto = domain.auto_switch and global_auto
            await handle_current_banned(db, domain, cache, auto)
        elif res.blocked is False:
            domain.no_ips_alerted = False
            await _set_status(db, domain, DomainStatus.OK, "")
        else:
            await _set_status(db, domain, DomainStatus.ERROR,
                              f"Не удалось проверить IP: {'; '.join(res.errors) or '—'}")


async def resolve_dns(name: str) -> str | None:
    """IPv4 домена через обычный DNS (без Cloudflare API)."""
    try:
        loop = asyncio.get_running_loop()
        infos = await asyncio.wait_for(
            loop.getaddrinfo(name, None, family=socket.AF_INET, type=socket.SOCK_STREAM), timeout=10
        )
        return infos[0][4][0] if infos else None
    except (OSError, asyncio.TimeoutError):
        return None


async def _ban_notice(db: AsyncSession, domain: Domain, title: str, text: str, tg_text: str) -> None:
    """Уведомление о бане текущего IP — один раз, пока домен снова не станет «в порядке»."""
    if domain.no_ips_alerted:
        return
    domain.no_ips_alerted = True
    await db.commit()
    await record(db, "no_available_ips", title, text, level="error", domain=domain.name,
                 ip=domain.current_ip, tg_text=tg_text)


async def _check_rest(db: AsyncSession, domain: Domain, cache: IPCheckCache) -> None:
    """Проверить все IP домена (уже проверенные в этом цикле берутся из кэша) — для точного «живых IP»."""
    for entry in domain.ips:
        res = await cache.get(entry.ip, domain.check_port, entry.checker_list)
        await _report_checker_errors(db, res)
        await _apply_result(db, domain, entry, res)
    await db.commit()


async def handle_current_banned(db: AsyncSession, domain: Domain, cache: IPCheckCache, auto: bool) -> str | None:
    """Текущий IP в бане: ищем следующий доступный и переключаем A-запись.

    Возвращает новый IP или None. Уведомления — в формате notices: «Замена», «Бан без замены»,
    «Нода забанена» (сменить нельзя).
    """
    from app.services import notices  # локально: notices импортирует модели

    async def no_switch(status: str, message: str, reason: str) -> None:
        await _set_status(db, domain, status, message)
        await _ban_notice(db, domain, "Нода забанена", f"{domain.name}: {reason}",
                          await notices.banned_no_switch(db, domain, reason))

    if domain.kind == DomainKind.IP:
        await no_switch(DomainStatus.BLOCKED, "IP в бане. Это IP-адрес, сменить его автоматически нельзя",
                        "это IP-адрес, сменить его автоматически нельзя")
        return None
    if not auto:
        await no_switch(DomainStatus.BLOCKED, "Текущий IP в бане, автосмена выключена", "автозамена не включена")
        return None
    # нет резервных IP — менять не на что, в Cloudflare не идём
    if not any(e.ip != domain.current_ip for e in domain.ips):
        await _set_status(db, domain, DomainStatus.NO_IPS, "IP в бане, резервных IP в списке нет")
        await _ban_notice(db, domain, "Бан без замены", f"{domain.name}: текущий IP в бане, резервных IP нет",
                          await notices.banned_no_ips(db, domain))
        return None
    if not integrations.cloudflare_configured():
        await no_switch(DomainStatus.BLOCKED, "IP в бане, но Cloudflare не настроен — сменить нечем",
                        "добавьте API Cloudflare (DNS-хостинга) в «Настройки → Интеграции»")
        return None

    # только теперь идём в Cloudflare: сверяем A-запись перед сменой
    banned_ip = domain.current_ip
    try:
        await sync_dns(db, domain)
        await errors.resolve(db, "cloudflare", "Cloudflare")
    except (CloudflareError, DnsConflictError) as e:
        domain.cf_zone_id = None
        await errors.report(db, "cloudflare", "Cloudflare", f"{domain.name}: {e}")
        await no_switch(DomainStatus.BLOCKED, f"IP {banned_ip} в бане, но сменить не удалось: {e}",
                        f"не удалось сменить A-запись: {e}")
        return None
    if domain.current_ip != banned_ip:
        # A-запись уже указывает на другой IP (сменили вручную) — проверим её в следующий раз
        await _set_status(db, domain, DomainStatus.UNKNOWN,
                          f"A-запись уже не {banned_ip}, а {domain.current_ip or 'пусто'} — проверьте снова")
        return None

    # 1) ищем первый живой IP по порядку — каждый кандидат проверяется прямо перед подстановкой
    candidate = await _find_candidate(db, domain, domain.current_ip, cache)
    if not candidate:
        # 2) живых не нашлось — перепроверяем все IP ещё раз заново (без кэша этого цикла)
        cache = IPCheckCache(cache.options)
        candidate = await _find_candidate(db, domain, domain.current_ip, cache)
    if candidate:
        # 3) сразу ставим живой IP (смена проверяется в Cloudflare), потом допроверяем остальные
        failed = await _safe_switch(db, domain, candidate, f"{banned_ip} в бане", log_event=False)
        if failed:
            await _ban_notice(db, domain, "Нода забанена", f"{domain.name}: {failed}",
                              await notices.banned_no_switch(db, domain, f"не удалось сменить A-запись: {failed}"))
            return None
        await _check_rest(db, domain, cache)
        await log_switch(db, domain, banned_ip, candidate, manual=False, reason=f"{banned_ip} в бане",
                         tg_text=await notices.switched(db, domain, banned_ip, candidate))
        return candidate
    await _check_rest(db, domain, cache)
    await _set_status(db, domain, DomainStatus.NO_IPS, "Все IP из списка в бане")
    await _ban_notice(db, domain, "Бан без замены", f"{domain.name}: все IP из списка в бане",
                      await notices.banned_no_ips(db, domain))
    return None


async def check_single_ip(db: AsyncSession, domain: Domain, ip: str) -> None:
    """Ручная проверка одного IP из списка домена (кнопка во фронте)."""
    entry = next((e for e in domain.ips if e.ip == ip), None)
    if entry is None:
        raise ValueError("IP нет в списке домена")
    if not domain.ip_check_enabled:
        raise IpCheckDisabled(IP_CHECK_OFF)
    cfg = await settings_service.get_all(db)
    cache = IPCheckCache(cfg)
    async with domain_lock(domain.id):
        res = await cache.get(ip, domain.check_port, entry.checker_list)
        await _report_checker_errors(db, res)
        await _apply_result(db, domain, entry, res)
        domain.last_checked_at = utcnow()  # «Проверен …» обновляется при любой проверке
        await db.commit()
        # проверили текущий IP — статус домена должен сразу показывать результат
        if ip == domain.current_ip:
            await _status_from_current(db, domain, res, cache, cfg)


async def set_ip_checkers(db: AsyncSession, domain: Domain, ip: str, checkers: list[str] | None) -> None:
    """Свои источники для одного IP (None — как в общих настройках).

    Итог сразу пересчитывается по уже сохранённым ответам выбранных источников — без новых запросов.
    """
    entry = next((e for e in domain.ips if e.ip == ip), None)
    if entry is None:
        raise ValueError("IP нет в списке домена")
    cfg = await settings_service.get_all(db)
    enabled = list(cfg["enabled_checkers"])
    if checkers is not None:
        checkers = [c for c in dict.fromkeys(checkers) if c in enabled]
        if not checkers:
            raise ValueError("Выберите хотя бы одну проверку")
    async with domain_lock(domain.id):
        entry.checkers = json.dumps(checkers) if checkers else None
        await db.commit()
        names = effective_checkers(checkers, enabled)
        try:
            stored = json.loads(entry.details) if entry.details else {}
        except ValueError:
            stored = {}
        res = aggregate_stored(ip, stored if isinstance(stored, dict) else {}, names)
        if res is None or res.blocked is None or res.blocked == entry.is_blocked:
            return
        prev = entry.is_blocked
        entry.is_blocked = res.blocked
        entry.blocked_since = (entry.blocked_since or utcnow()) if res.blocked else None
        role = "текущий IP домена" if ip == domain.current_ip else "резервный IP"
        if res.blocked and prev is not True:
            await notify_ip_change(db, domain, ip, True, role, "по выбранным проверкам")
        elif not res.blocked and prev is True:
            await notify_ip_change(db, domain, ip, False, role, "по выбранным проверкам")
        await db.commit()
        if ip == domain.current_ip:
            await _status_from_current(db, domain, res, IPCheckCache(cfg), cfg)


async def _status_from_current(
    db: AsyncSession, domain: Domain, res: AggregatedResult, cache: IPCheckCache, cfg: dict
) -> None:
    """Статус домена по результату проверки текущего IP (так же, как при полной проверке)."""
    if domain.kind == DomainKind.IP:
        if res.blocked is True:
            await handle_current_banned(db, domain, cache, False)
        elif res.blocked is False:
            domain.no_ips_alerted = False
            await _set_status(db, domain, DomainStatus.OK, "")
        return
    if res.blocked is True:
        await handle_current_banned(db, domain, cache, domain.auto_switch and cfg["auto_switch_enabled"])
    elif res.blocked is False:
        domain.no_ips_alerted = False
        await _set_status(db, domain, DomainStatus.OK, "")
    else:
        await _set_status(db, domain, DomainStatus.ERROR, f"Не удалось проверить IP: {'; '.join(res.errors) or '—'}")


async def _process_ip_entry(db: AsyncSession, domain: Domain, cache: IPCheckCache) -> None:
    """Запись-IP (например, нода, у которой адрес — голый IP): только мониторинг, без смены."""
    domain.current_ip = domain.name
    if not domain.ips:
        domain.ips = [DomainIP(ip=domain.name, position=0)]
        await db.commit()
        await db.refresh(domain)
    entry = domain.ips[0]
    res = await cache.get(entry.ip, domain.check_port, entry.checker_list)
    await _report_checker_errors(db, res)
    await _apply_result(db, domain, entry, res)
    if res.blocked is True:
        await handle_current_banned(db, domain, cache, False)  # статус + уведомление «Нода забанена»
    elif res.blocked is False:
        domain.no_ips_alerted = False
        await _set_status(db, domain, DomainStatus.OK, "")
    else:
        await _set_status(db, domain, DomainStatus.ERROR, f"Не удалось проверить IP: {'; '.join(res.errors) or '—'}")


async def _safe_switch(
    db: AsyncSession, domain: Domain, ip: str, reason: str, tg_text: str | None = None, log_event: bool = True
) -> str | None:
    """Смена IP без исключений. Возвращает текст ошибки или None, если всё получилось."""
    try:
        await switch_ip(db, domain, ip, manual=False, reason=reason, tg_text=tg_text, log_event=log_event)
        await errors.resolve(db, "cloudflare", "Cloudflare")
        return None
    except (CloudflareError, DnsConflictError) as e:
        await errors.report(db, "cloudflare", "Cloudflare", f"Не удалось сменить IP {domain.name}: {e}")
        await _set_status(db, domain, DomainStatus.ERROR, f"Не удалось сменить IP: {e}")
        return str(e)


# ---------------------------------------------------------------- цикл

async def hidden_domain_names(db: AsyncSession) -> set[str]:
    """Домены/IP нод, отключённых в Remnawave: в Cheker они не показываются и не проверяются.

    Если тот же адрес есть и у включённой ноды — домен остаётся.
    """
    from app.models import Node  # локальный импорт, чтобы не было цикла моделей

    rows = (await db.execute(select(Node.address, Node.is_disabled))).all()
    on = {(a or "").strip().lower().rstrip(".") for a, disabled in rows if not disabled}
    off = {(a or "").strip().lower().rstrip(".") for a, disabled in rows if disabled}
    return {a for a in off - on if a}


async def refresh_dns(db: AsyncSession) -> list[tuple[Domain, str | None, str]]:
    """Сверить текущий IP доменов с DNS (A-запись могли поменять у хостера/в Cloudflare вручную).

    Работает для всех включённых доменов — и с выключенной «Проверкой IP» тоже: новый IP
    записывается в базу в любом случае, проверяется он только если проверка включена.
    Возвращает домены, у которых IP изменился: (домен, старый IP, новый IP).
    """
    hidden = await hidden_domain_names(db)
    domains = (await db.execute(
        select(Domain).where(Domain.enabled.is_(True), Domain.kind == DomainKind.DOMAIN)
    )).scalars().all()
    changed: list[tuple[Domain, str | None, str]] = []
    for d in domains:
        if d.name in hidden:
            continue
        old = d.current_ip
        new = await sync_current_ip(db, d)
        if new:
            changed.append((d, old, new))
    return changed


async def sync_current_ip(db: AsyncSession, d: Domain) -> str | None:
    """Сверить текущий IP одного домена с DNS; изменился — записать в базу. Возвращает новый IP или None."""
    if d.kind != DomainKind.DOMAIN:
        return None
    ip = await resolve_dns(d.name)
    if not ip or ip == d.current_ip:
        return None
    async with domain_lock(d.id):
        await db.refresh(d)
        old = d.current_ip
        if ip == old:
            return None
        d.current_ip = ip
        ensure_ip_in_pool(d, ip, front=True)
        await db.commit()
        await record(
            db, "dns_changed", "A-запись изменилась",
            f"{d.name}: {old or '—'} → {ip} (изменили вне Cheker). "
            + ("Проверяю новый IP" if d.ip_check_enabled else "Проверка IP выключена — IP обновлён в базе"),
            level="info", domain=d.name, ip=ip, emoji="🔄",
        )
    return ip


async def unlinked_domain_ids(db: AsyncSession) -> list[int]:
    """Включённые домены/IP, адрес которых не совпадает ни с одной нодой Remnawave."""
    from app.models import Node  # локальный импорт, чтобы не было цикла моделей

    addresses = {
        (a or "").strip().lower().rstrip(".")
        for a in (await db.execute(select(Node.address))).scalars().all()
    }
    rows = (await db.execute(select(Domain.id, Domain.name).where(Domain.enabled.is_(True)))).all()
    return [i for i, name in rows if name not in addresses]


async def check_reserves() -> int:
    """Периодическая проверка резервных IP всех доменов: забаненные могли разбанить.

    Если у домена текущий IP в бане (или живых не было), а резервный ожил — сразу
    запускаем обычную проверку домена: она сменит IP (если включена автосмена).
    Возвращает, сколько IP проверено.
    """
    checked = 0
    revive: list[int] = []
    async with SessionLocal() as db:
        cfg = await settings_service.get_all(db)
        cache = IPCheckCache(cfg)
        hidden = await hidden_domain_names(db)
        domains = (await db.execute(
            select(Domain).where(Domain.enabled.is_(True), Domain.kind == DomainKind.DOMAIN).order_by(Domain.name)
        )).scalars().all()
        for d in domains:
            if d.name in hidden or len(d.ips) < 2 or not d.ip_check_enabled:
                continue
            try:
                async with domain_lock(d.id):
                    await db.refresh(d)
                    for entry in d.ips:
                        if entry.ip == d.current_ip:
                            continue
                        res = await cache.get(entry.ip, d.check_port, entry.checker_list)
                        await _report_checker_errors(db, res)
                        await _apply_result(db, d, entry, res)
                        checked += 1
                    await db.commit()
                    if d.status in (DomainStatus.BLOCKED, DomainStatus.NO_IPS) and any(
                        e.is_blocked is False for e in d.ips if e.ip != d.current_ip
                    ):
                        revive.append(d.id)
            except Exception:  # noqa: BLE001
                log.exception("Ошибка проверки резервных IP %s", d.name)
                await db.rollback()
    for domain_id in revive:
        await check_now(domain_id)
    return checked


async def recompute_stored(db: AsyncSession, current_changed_ids: list[int] | None = None) -> int:
    """Пересчитать итог IP по уже сохранённым ответам источников (без новых запросов).

    Нужно после смены правил: пометка «в реестре» в Red Atlas больше не бан,
    а итог по нескольким источникам считается большинством голосов.
    Уведомлений не шлёт и IP не меняет. Возвращает, у скольких IP поменялся итог.
    """
    cfg = await settings_service.get_all(db)
    threshold = float(cfg.get("atlas_fail_percent") or 50)
    hidden = await hidden_domain_names(db)
    changed = 0
    for d in (await db.execute(select(Domain))).scalars().all():
        current_changed = False
        for entry in d.ips:
            try:
                details = json.loads(entry.details) if entry.details else {}
            except ValueError:
                continue
            if not isinstance(details, dict) or not details:
                continue
            atlas = details.get("atlas")
            if (
                isinstance(atlas, dict) and atlas.get("blocked") is True and atlas.get("registry_blocked")
                and atlas.get("status") != "blocked" and atlas.get("ru_total")
            ):
                fail = (atlas["ru_total"] - (atlas.get("ru_ok") or 0)) * 100 / atlas["ru_total"]
                atlas["blocked"] = fail >= threshold
                atlas["verdict"] = "не открывается из России" if atlas["blocked"] else "открывается из России"
                entry.details = json.dumps(details, ensure_ascii=False)
            res = aggregate_stored(entry.ip, details, effective_checkers(entry.checker_list, cfg["enabled_checkers"]))
            if res is None or res.blocked is None or res.blocked == entry.is_blocked:
                continue
            entry.is_blocked = res.blocked
            entry.blocked_since = (entry.blocked_since or utcnow()) if res.blocked else None
            changed += 1
            if entry.ip == d.current_ip:
                current_changed = True
        if current_changed and d.name not in hidden:
            if current_changed_ids is not None:
                current_changed_ids.append(d.id)
            cur = next((e for e in d.ips if e.ip == d.current_ip), None)
            if cur is not None and cur.is_blocked is False and d.status in (
                DomainStatus.BLOCKED, DomainStatus.NO_IPS, DomainStatus.UNKNOWN
            ):
                d.status, d.status_message, d.no_ips_alerted = DomainStatus.OK, "", False
            elif cur is not None and cur.is_blocked is True and d.status == DomainStatus.OK:
                d.status, d.status_message = DomainStatus.BLOCKED, "Текущий IP в бане"
    await db.commit()
    return changed


async def check_many(domain_ids: list[int], all_ips: bool = False) -> None:
    """Проверить несколько доменов по очереди, не дожидаясь общего цикла (новые ноды и т.п.)."""
    for i in domain_ids:
        await check_now(i, all_ips=all_ips)


async def check_now(domain_id: int, all_ips: bool = False) -> None:
    """Проверка одного домена по кнопке — сразу, не дожидаясь, пока закончится общий цикл.

    Общий цикл может долго стоять в очереди лимита Red Atlas; кнопка не должна ждать его целиком.
    Одновременную проверку одного домена исключает domain_lock внутри process_domain.
    """
    async with SessionLocal() as db:
        cfg = await settings_service.get_all(db)
        d = await db.get(Domain, domain_id)
        if d is None:
            return
        try:
            await process_domain(db, d, IPCheckCache(cfg), cfg["auto_switch_enabled"], all_ips)
        except Exception as e:  # noqa: BLE001
            log.exception("Ошибка проверки домена %s", d.name)
            await db.rollback()
            await record(db, "integration_error", "Ошибка проверки домена",
                         f"{d.name}: {e}", level="error", domain=d.name)


async def run_cycle(domain_ids: list[int] | None = None, all_ips: bool = False) -> bool:
    """Полная проверка доменов. Возвращает False, если цикл уже идёт.

    all_ips — проверить не только текущий, но и все резервные IP каждого домена.
    """
    if domain_ids is None and _cycle_lock.locked():
        return False
    async with _cycle_lock:
        cycle_state.running = True
        cycle_state.last_started_at = time.time()
        count = 0
        try:
            async with SessionLocal() as db:
                cfg = await settings_service.get_all(db)
                cache = IPCheckCache(cfg)
                q = select(Domain).where(Domain.enabled.is_(True)).order_by(Domain.name)
                if domain_ids is not None:
                    q = select(Domain).where(Domain.id.in_(domain_ids))
                domains = (await db.execute(q)).scalars().all()
                if domain_ids is None:
                    hidden = await hidden_domain_names(db)
                    domains = [d for d in domains if d.name not in hidden]
                cycle_state.total = len(domains)
                cycle_state.checked_domains = 0
                # проверка всех доменов — фоновая: срочные проверки Red Atlas (падение скорости) идут вперёд.
                # Контекст создаётся заново для каждого домена: войти в один и тот же второй раз нельзя
                for d in domains:
                    bg = atlas_checker.background() if domain_ids is None else contextlib.nullcontext()
                    try:
                        with bg:
                            await process_domain(db, d, cache, cfg["auto_switch_enabled"], all_ips)
                        count += 1
                        cycle_state.checked_domains = count
                    except Exception as e:  # noqa: BLE001
                        log.exception("Ошибка проверки домена %s", d.name)
                        await db.rollback()
                        await record(db, "integration_error", "Ошибка проверки домена",
                                     f"{d.name}: {e}", level="error", domain=d.name)
                if domain_ids is None:
                    await settings_service.set_state(db, "last_check_at", utcnow().isoformat())
                    await db.commit()
        except asyncio.CancelledError:
            log.info("Проверка всех доменов отменена (проверено %d)", count)
            raise
        finally:
            cycle_state.running = False
            cycle_state.last_finished_at = time.time()
            cycle_state.last_duration = cycle_state.last_finished_at - (cycle_state.last_started_at or 0)
            cycle_state.checked_domains = count
    return True
