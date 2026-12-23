"""Мониторинг трафика пользователей Remnawave: кто вдруг стал качать очень много.

Следим только за активными пользователями (статус ACTIVE и подписка не истекла).

Как считается:
  • раз в N минут забираем у панели накопленный счётчик каждого пользователя
    (lifetimeUsedTrafficBytes; если панель его не отдаёт — usedTrafficBytes);
  • панель умножает этот счётчик на коэффициент потребления ноды: при 0 трафик в него не попадает совсем.
    Поэтому по нодам с коэффициентом меньше 1 берём реальный трафик из подробной статистики панели
    и добавляем недостающую часть;
  • прирост с прошлого опроса раскладываем по часам (и суткам), которые он покрывает —
    так перерыв в опросах не превращается в «всплеск за 5 минут»;
  • счётчик уменьшился — значит, его сбросили: считаем прирост с нуля;
  • первый опрос только запоминает счётчики — уведомлений нет.

Правила (порог 0 — правило выключено), срабатывает любое:
  new    новый пользователь (создан меньше traffic_new_days дней назад) и за сутки > traffic_new_day_gb;
  rate   средняя скорость > traffic_rate_mbps traffic_rate_polls опросов подряд — долгая закачка;
  hour   за последний час > traffic_hour_gb;
  day    за последние сутки > traffic_day_gb;
  spike  за сутки в traffic_spike_factor раз больше обычного (медиана за 14 дней, нужно ≥ 3 дней истории)
         и не меньше traffic_spike_min_gb.

Антиспам: по одному пользователю — не чаще traffic_cooldown_hours; раньше — только если расход
за сутки вырос вдвое с прошлого уведомления. Пользователя можно заглушить («не следить»).
Cheker ничего не меняет в Remnawave — решение (лимит, блокировка) остаётся за админом.
"""
import asyncio
import logging
import statistics
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import SessionLocal
from app.core.timeutils import local_tz, utcnow
from app.integrations.remnawave import RemnaNode, RemnaUser, RemnawaveClient, RemnawaveError
from app.integrations.telegram import esc
from app.models import Node, TrafficDay, TrafficHour, TrafficNode, TrafficUser
from app.services import settings_service
from app.services.events import errors, record
from app.services.notices import TgMessage, panel_url

log = logging.getLogger(__name__)

GB = 1024**3
HOURS_KEEP = 72            # часовые итоги — 3 суток
DAYS_KEEP = 35             # суточные — 5 недель
BASELINE_DAYS = 14         # «обычный расход» — медиана за 14 дней
BASELINE_MIN_DAYS = 3      # меньше истории — правило «скачок» не применяется
MAX_GAP_SEC = 7 * 86400    # опросов не было дольше недели — прирост не учитываем, просто запоминаем счётчик
MAX_ALERTS_PER_POLL = 10   # больше — остальные одной сводкой

RULE_TITLES = {
    "new": "новый пользователь",
    "rate": "долгая закачка",
    "hour": "много за час",
    "day": "много за сутки",
    "spike": "резкий рост",
}


def fmt_bytes(n: float | None) -> str:
    if n is None:
        return "—"
    n = float(n)
    for unit, size in (("ТБ", 1024**4), ("ГБ", GB), ("МБ", 1024**2)):
        if n >= size:
            v = n / size
            return f"{v:.1f} {unit}" if v < 100 else f"{v:.0f} {unit}"
    return f"{n / 1024:.0f} КБ"


def fmt_rate(bps: float | None) -> str:
    mbit = (bps or 0) * 8 / 1_000_000
    return f"{mbit:.0f} Мбит/с" if mbit >= 10 else f"{mbit:.1f} Мбит/с"


def _local_day(ts: float) -> str:
    return datetime.fromtimestamp(ts, local_tz()).date().isoformat()


def spread(start: float, end: float, total: int) -> tuple[dict[int, float], dict[str, float]]:
    """Разложить прирост total за отрезок [start, end] по часам и местным суткам пропорционально времени."""
    hours: dict[int, float] = {}
    days: dict[str, float] = {}
    if total <= 0:
        return hours, days
    if end <= start:
        start = end - 1
    span = end - start
    t = start
    while t < end:
        h = int(t // 3600)
        nxt = min((h + 1) * 3600, end)
        part = total * (nxt - t) / span
        hours[h] = hours.get(h, 0.0) + part
        d = _local_day((t + nxt) / 2)
        days[d] = days.get(d, 0.0) + part
        t = nxt
    return hours, days


def window_sum(buckets: dict[int, int], now: float, hours: int) -> int:
    """Сумма за последние `hours` часов по часовым итогам: полные часы + доля самого старого."""
    cur = int(now // 3600)
    frac = (now - cur * 3600) / 3600  # сколько прошло текущего часа
    total = sum(buckets.get(cur - i, 0) for i in range(hours))
    total += buckets.get(cur - hours, 0) * (1 - frac)
    return int(total)


@dataclass
class Alert:
    user: TrafficUser
    rules: list[str]
    texts: list[str]
    escalated: bool = False
    node: str = ""


@dataclass
class PollResult:
    users: int = 0
    active: int = 0
    alerts: list[Alert] = field(default_factory=list)
    error: str | None = None


def evaluate(u: TrafficUser, cfg: dict[str, Any], now: float, history_days: int) -> tuple[list[str], list[str]]:
    """Какие правила сработали для пользователя: (коды, пояснения)."""
    rules: list[str] = []
    texts: list[str] = []

    def gb(key: str) -> float:
        return float(cfg.get(key) or 0) * GB

    new_days = int(cfg.get("traffic_new_days") or 0)
    age_days = user_age_days(u, now)
    if age_days is not None:
        if new_days and age_days < new_days and gb("traffic_new_day_gb") and u.bytes_24h >= gb("traffic_new_day_gb"):
            rules.append("new")
            texts.append(f"новый ({_age(age_days)}) и уже {fmt_bytes(u.bytes_24h)} за сутки")

    rate_mbps = float(cfg.get("traffic_rate_mbps") or 0)
    polls = int(cfg.get("traffic_rate_polls") or 1)
    if rate_mbps and u.rate_strikes >= polls:
        minutes = int(cfg.get("traffic_poll_minutes") or 5) * u.rate_strikes
        texts.append(f"качает со скоростью {fmt_rate(u.rate_bps)} уже ~{minutes} мин")
        rules.append("rate")

    if gb("traffic_hour_gb") and u.bytes_1h >= gb("traffic_hour_gb"):
        rules.append("hour")
        texts.append(f"{fmt_bytes(u.bytes_1h)} за час")

    if gb("traffic_day_gb") and u.bytes_24h >= gb("traffic_day_gb"):
        rules.append("day")
        texts.append(f"{fmt_bytes(u.bytes_24h)} за сутки")

    factor = float(cfg.get("traffic_spike_factor") or 0)
    if (
        factor
        and u.baseline_day
        and history_days >= BASELINE_MIN_DAYS
        and u.bytes_24h >= max(gb("traffic_spike_min_gb"), factor * u.baseline_day)
    ):
        rules.append("spike")
        texts.append(f"в {u.bytes_24h / u.baseline_day:.0f} раз больше обычного ({fmt_bytes(u.baseline_day)}/сут)")
    return rules, texts


def user_age_days(u: TrafficUser, now: float) -> float | None:
    """Сколько дней пользователю: по дате создания в панели, иначе — с момента, как его увидел Cheker."""
    if u.created_at:  # naive UTC
        return (utcnow() - u.created_at).total_seconds() / 86400
    if u.first_seen_ts:
        return (now - u.first_seen_ts) / 86400
    return None


def _age(days: float) -> str:
    if days < 1:
        return f"создан {max(int(days * 24), 1)} ч назад"
    return f"создан {int(days)} д назад"


def should_alert(u: TrafficUser, now_dt: datetime, cooldown_hours: int) -> tuple[bool, bool]:
    """(слать ли, это повтор из-за роста)."""
    if u.last_alert_at is None:
        return True, False
    if now_dt - u.last_alert_at >= timedelta(hours=cooldown_hours):
        return True, False
    if u.last_alert_bytes and u.bytes_24h >= 2 * u.last_alert_bytes:
        return True, True
    return False, False


def usage_delta(prev: dict[str, int], closed: dict[str, int], today: dict[str, int], same_day: bool) -> dict[str, int]:
    """Прирост по пользователям с прошлого снимка ноды.

    prev — итоги за сутки прошлого снимка, today — за текущие сутки,
    closed — за сутки от прошлого снимка до вчера включительно (если с тех пор сменились сутки).
    """
    res: dict[str, int] = {}
    for name in today.keys() | closed.keys():
        cur, before = today.get(name, 0), prev.get(name, 0)
        base = cur if same_day else closed.get(name, 0)
        delta = base - before if base >= before else base  # уменьшился — статистику в панели очистили
        if not same_day:
            delta += cur
        if delta > 0:
            res[name] = delta
    return res


# username → [(с какого момента, сколько байт не попало в счётчик пользователя)]
Uncounted = dict[str, list[tuple[float, int]]]


async def _uncounted_traffic(db: AsyncSession, client: RemnawaveClient) -> tuple[Uncounted, str | None]:
    """Трафик, который панель не засчитала пользователям из-за коэффициента ноды меньше 1.

    Возвращает (трафик, ошибка). Нода, по которой статистику получить не удалось, свой прошлый снимок
    сохраняет — недостающее доберётся при следующем опросе.
    """
    extra: Uncounted = {}
    try:
        nodes = [n for n in await client.get_nodes() if n.consumption_multiplier < 1]
    except RemnawaveError as e:
        return extra, str(e)

    snaps = {s.node_uuid: s for s in (await db.execute(select(TrafficNode))).scalars().all()}
    # коэффициент вернули к обычному или ноду удалили — снимок больше не нужен
    current = {n.uuid for n in nodes}
    for uuid, s in snaps.items():
        if uuid not in current:
            await db.delete(s)

    limit = asyncio.Semaphore(4)

    async def fetch(n: RemnaNode) -> tuple[float, date, dict[str, int], dict[str, int]]:
        async with limit:
            ts = time.time()
            today = datetime.fromtimestamp(ts, timezone.utc).date()
            s = snaps.get(n.uuid)
            closed: dict[str, int] = {}
            if s and s.day < today.isoformat() and ts - s.ts <= MAX_GAP_SEC:
                closed = await client.get_node_users_usage(
                    n.uuid, date.fromisoformat(s.day), today - timedelta(days=1)
                )
            return ts, today, closed, await client.get_node_users_usage(n.uuid, today, today)

    failed: list[str] = []
    for n, r in zip(nodes, await asyncio.gather(*(fetch(n) for n in nodes), return_exceptions=True)):
        if isinstance(r, RemnawaveError):
            failed.append(f"{n.name}: {r}")
            continue
        if isinstance(r, BaseException):
            raise r
        ts, today, closed, totals = r
        s = snaps.get(n.uuid)
        if s is None:  # первый снимок — только запоминаем
            db.add(TrafficNode(node_uuid=n.uuid, day=today.isoformat(), ts=ts, totals=totals))
            continue
        if 0 < ts - s.ts <= MAX_GAP_SEC:
            share = 1 - max(n.consumption_multiplier, 0)
            for name, b in usage_delta(s.totals, closed, totals, s.day == today.isoformat()).items():
                extra.setdefault(name, []).append((s.ts, int(b * share)))
        s.day, s.ts, s.totals = today.isoformat(), ts, totals
    return extra, "; ".join(failed) or None


async def _adopt_new_ids(db: AsyncSession, remote: list[RemnaUser]) -> None:
    """Панель обновили до Remnawave 3.x: вместо uuid у пользователей числовой id.

    Переносим накопленное (счётчик, историю, «не следить») на новый id по имени — оно в панели уникально.
    """
    ids = {r.username[:255]: r.uuid for r in remote if r.uuid.isdigit()}
    if not ids:
        return
    rows = (await db.execute(select(TrafficUser.uuid, TrafficUser.username))).all()
    known = {uuid for uuid, _ in rows}
    for old, username in rows:
        new = ids.get(username)
        if old.isdigit() or new is None or new in known:
            continue
        known.add(new)
        await db.execute(update(TrafficUser).where(TrafficUser.uuid == old).values(uuid=new))
        for model in (TrafficHour, TrafficDay):
            await db.execute(update(model).where(model.user_uuid == old).values(user_uuid=new))


async def _apply_counters(
    db: AsyncSession, remote: list[RemnaUser], known: dict[str, TrafficUser], now: float, poll_sec: float,
    uncounted: Uncounted,
) -> tuple[dict[tuple[str, int], float], dict[tuple[str, str], float], set[str]]:
    """Обновить пользователей и посчитать прирост.

    Возвращает приросты по часам и суткам и тех, у кого интервал опроса обычный (по ним судим о скорости).
    """
    hour_add: dict[tuple[str, int], float] = {}
    day_add: dict[tuple[str, str], float] = {}
    regular: set[str] = set()
    for r in remote:
        u = known.get(r.uuid)
        if u is None:
            u = TrafficUser(uuid=r.uuid, first_seen_ts=now, rate_strikes=0, bytes_1h=0, bytes_24h=0, rate_bps=0)
            db.add(u)
            known[r.uuid] = u
        u.username = r.username[:255]
        u.status = r.status[:32]
        u.telegram_id = r.telegram_id
        u.created_at = r.created_at
        u.first_connected_at = r.first_connected_at
        u.online_at = r.online_at
        u.last_node_uuid = r.last_node_uuid

        cur = r.traffic_bytes
        if cur is None:
            continue
        prev, prev_ts = u.counter, u.counter_ts
        u.counter, u.counter_ts = cur, now
        if prev is None or prev_ts is None:
            continue  # первый снимок — только запоминаем
        dt = now - prev_ts
        if dt <= 0 or dt > MAX_GAP_SEC:
            u.rate_strikes = 0
            continue
        delta = cur - prev if cur >= prev else cur  # уменьшился — счётчик сбросили, считаем с нуля
        # (начало отрезка, байт): счётчик пользователя и то, что в него не попало из-за коэффициента нод
        parts = [(prev_ts, delta), *uncounted.get(r.username, [])]
        u.rate_bps = int(sum(b / max(now - start, 1) for start, b in parts))
        # скорость оцениваем только на обычном интервале (после долгого перерыва это средняя за часы)
        if dt <= poll_sec * 2.5:
            regular.add(u.uuid)
        else:
            u.rate_strikes = 0
        for start, b in parts:
            hours, days = spread(start, now, b)
            for h, v in hours.items():
                hour_add[(u.uuid, h)] = hour_add.get((u.uuid, h), 0) + v
            for d, v in days.items():
                day_add[(u.uuid, d)] = day_add.get((u.uuid, d), 0) + v
    return hour_add, day_add, regular


async def _upsert(db: AsyncSession, model, key: str, items: dict[tuple[str, Any], float]) -> None:
    if not items:
        return
    rows = [{"user_uuid": k[0], key: k[1], "bytes": int(round(v))} for k, v in items.items()]
    for i in range(0, len(rows), 500):
        stmt = insert(model).values(rows[i:i + 500])
        stmt = stmt.on_conflict_do_update(
            index_elements=["user_uuid", key], set_={"bytes": model.bytes + stmt.excluded.bytes}
        )
        await db.execute(stmt)


async def poll_traffic() -> PollResult:
    """Один опрос: снять счётчики, обновить итоги, проверить правила, разослать уведомления."""
    res = PollResult()
    async with SessionLocal() as db:
        cfg = await settings_service.get_all(db)
        client = RemnawaveClient()
        try:
            remote = await client.get_users()
        except RemnawaveError as e:
            res.error = str(e)
            await errors.report(db, "remnawave_users", "Remnawave (трафик пользователей)", str(e))
            await settings_service.set_state(db, "traffic_last_error", str(e))
            await db.commit()
            return res
        await errors.resolve(db, "remnawave_users", "Remnawave (трафик пользователей)")

        uncounted, usage_error = await _uncounted_traffic(db, client)
        if usage_error:
            usage_error = f"трафик нод с коэффициентом меньше 1 сейчас не учтён — {usage_error}"

        now = time.time()
        now_dt = utcnow()
        poll_sec = max(int(cfg.get("traffic_poll_minutes") or 5), 1) * 60
        await _adopt_new_ids(db, remote)
        known = {u.uuid: u for u in (await db.execute(select(TrafficUser))).scalars().all()}

        # следим только за активными: отключённые, с истёкшей подпиской или выбранным лимитом
        # не показываются и не проверяются (уходят из базы так же, как удалённые из панели;
        # после продления подписки первый опрос снова только запомнит счётчик)
        fetched = len(remote)
        remote = [r for r in remote if r.is_active(now_dt)]

        hour_add, day_add, regular = await _apply_counters(db, remote, known, now, poll_sec, uncounted)
        res.active = len({uuid for uuid, _ in hour_add})
        await _upsert(db, TrafficHour, "hour", hour_add)
        await _upsert(db, TrafficDay, "day", day_add)

        # пользователи, которых больше нет в панели или которые стали неактивными
        seen = {r.uuid for r in remote}
        gone = [uuid for uuid in known if uuid not in seen]
        if gone and fetched:
            for i in range(0, len(gone), 500):
                part = gone[i:i + 500]
                await db.execute(delete(TrafficUser).where(TrafficUser.uuid.in_(part)))
                await db.execute(delete(TrafficHour).where(TrafficHour.user_uuid.in_(part)))
                await db.execute(delete(TrafficDay).where(TrafficDay.user_uuid.in_(part)))
            for uuid in gone:
                known.pop(uuid, None)

        # окна «за час» и «за сутки»
        cur_hour = int(now // 3600)
        rows = (await db.execute(
            select(TrafficHour.user_uuid, TrafficHour.hour, TrafficHour.bytes).where(TrafficHour.hour >= cur_hour - 24)
        )).all()
        buckets: dict[str, dict[int, int]] = {}
        for uuid, h, b in rows:
            buckets.setdefault(uuid, {})[h] = b

        rate_limit = float(cfg.get("traffic_rate_mbps") or 0) * 1_000_000 / 8
        for u in known.values():
            b = buckets.get(u.uuid, {})
            u.bytes_1h = window_sum(b, now, 1)
            u.bytes_24h = window_sum(b, now, 24)
            if u.uuid in regular:
                u.rate_strikes = (u.rate_strikes or 0) + 1 if rate_limit and u.rate_bps >= rate_limit else 0

        # обычный расход — только тем, кто сейчас тратит заметно (экономим запросы)
        spike_min = float(cfg.get("traffic_spike_min_gb") or 0) * GB
        today = _local_day(now)
        start_day = (date.fromisoformat(today) - timedelta(days=BASELINE_DAYS)).isoformat()
        candidates = [u for u in known.values() if u.bytes_24h >= max(spike_min, GB)]
        history: dict[str, int] = {}
        if candidates:
            ids = [u.uuid for u in candidates]
            per_user: dict[str, dict[str, int]] = {}
            for i in range(0, len(ids), 500):
                for uuid, d, bts in (await db.execute(
                    select(TrafficDay.user_uuid, TrafficDay.day, TrafficDay.bytes).where(
                        TrafficDay.user_uuid.in_(ids[i:i + 500]), TrafficDay.day >= start_day, TrafficDay.day < today
                    )
                )).all():
                    per_user.setdefault(uuid, {})[d] = bts
            for u in candidates:
                first_day = _local_day(u.first_seen_ts or now)
                days = []
                d = max(date.fromisoformat(start_day), date.fromisoformat(first_day))
                end = date.fromisoformat(today)
                # первый (неполный) день Cheker в историю не берём
                if d.isoformat() == first_day:
                    d += timedelta(days=1)
                while d < end:
                    days.append(per_user.get(u.uuid, {}).get(d.isoformat(), 0))
                    d += timedelta(days=1)
                history[u.uuid] = len(days)
                u.baseline_day = int(statistics.median(days)) if len(days) >= BASELINE_MIN_DAYS else None

        # правила
        node_names = {n.uuid: n.name for n in (await db.execute(select(Node))).scalars().all()}
        cooldown = int(cfg.get("traffic_cooldown_hours") or 24)
        for u in known.values():
            rules, texts = evaluate(u, cfg, now, history.get(u.uuid, 0)) if u.counter_ts == now else ([], [])
            u.flag = rules[0] if rules else ""
            u.flag_text = "; ".join(texts)[:255]
            if not rules or u.muted:
                continue
            send, escalated = should_alert(u, now_dt, cooldown)
            if not send:
                continue
            u.last_alert_at = now_dt
            u.last_alert_bytes = u.bytes_24h
            res.alerts.append(Alert(u, rules, texts, escalated, node_names.get(u.last_node_uuid or "", "")))

        # чистка старых итогов
        await db.execute(delete(TrafficHour).where(TrafficHour.hour < cur_hour - HOURS_KEEP))
        old_day = (date.fromisoformat(today) - timedelta(days=DAYS_KEEP)).isoformat()
        await db.execute(delete(TrafficDay).where(TrafficDay.day < old_day))

        res.users = len(known)
        await settings_service.set_state(db, "traffic_last_poll", now)
        await settings_service.set_state(db, "traffic_last_error", usage_error)
        await db.commit()

        if usage_error:
            await errors.report(db, "remnawave_node_usage", "Remnawave (трафик по нодам)", usage_error)
        else:
            await errors.resolve(db, "remnawave_node_usage", "Remnawave (трафик по нодам)")
        await _notify(db, res.alerts)
    return res


def alert_message(a: Alert, poll_minutes: int) -> TgMessage:
    u = a.user
    head = "📈 <b>Расход трафика растёт</b>" if a.escalated else "🧲 <b>Пользователь качает много трафика</b>"
    # <code> — в Telegram такой текст копируется одним нажатием
    who = f"👤 <b><code>{esc(u.username)}</code></b>"
    if u.telegram_id:
        who += f" · TG <code>{esc(u.telegram_id)}</code>"
    lines = [head, "", who]
    if u.created_at:
        lines.append(f"🗓 Создан: {u.created_at:%d.%m.%Y} ({_age(user_age_days(u, time.time()) or 0)})")
    lines.append(f"📊 За час: <b>{fmt_bytes(u.bytes_1h)}</b> · за сутки: <b>{fmt_bytes(u.bytes_24h)}</b>")
    if u.baseline_day:
        lines.append(f"📉 Обычно: {fmt_bytes(u.baseline_day)} в сутки")
    lines.append(f"⚡ Скорость: {fmt_rate(u.rate_bps)} (средняя за {poll_minutes} мин)")
    if a.node:
        lines.append(f"🖥 Нода: {esc(a.node)}")
    lines.append("")
    lines.append("Почему: " + esc("; ".join(a.texts)))
    url = panel_url("/traffic", {"user": u.uuid})
    return TgMessage("\n".join(lines), ("Открыть в Cheker", url) if url else None)


async def _notify(db: AsyncSession, alerts: list[Alert]) -> None:
    if not alerts:
        return
    poll_minutes = int(await settings_service.get(db, "traffic_poll_minutes") or 5)
    alerts.sort(key=lambda a: a.user.bytes_24h, reverse=True)
    for a in alerts[:MAX_ALERTS_PER_POLL]:
        u = a.user
        plain = f"{u.username}: за час {fmt_bytes(u.bytes_1h)}, за сутки {fmt_bytes(u.bytes_24h)} — " + "; ".join(a.texts)
        await record(
            db, "traffic_heavy", f"Большой расход: {u.username}", plain,
            level="warning", node=a.node or None, tg_text=alert_message(a, poll_minutes),
        )
    rest = alerts[MAX_ALERTS_PER_POLL:]
    if rest:
        names = ", ".join(a.user.username for a in rest[:30])
        tg = (
            f"🧲 <b>Большой расход ещё у {len(rest)} пользователей</b>\n"
            + ", ".join(f"<code>{esc(a.user.username)}</code>" for a in rest[:30])
        )
        await record(
            db, "traffic_heavy", f"Большой расход ещё у {len(rest)} пользователей", names, level="warning", tg_text=tg,
        )


# ------------------------------------------------------------------ для API и отчёта

def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat(timespec="seconds") + "Z" if dt else None


async def user_rows(
    db: AsyncSession, sort: str = "24h", q: str = "", flagged: bool = False, limit: int = 100
) -> dict[str, Any]:
    stmt = select(TrafficUser)
    if q:
        like = f"%{q.lower()}%"
        stmt = stmt.where(func.lower(TrafficUser.username).like(like) | TrafficUser.telegram_id.like(like))
    if flagged:
        stmt = stmt.where(TrafficUser.flag != "")
    order = {
        "1h": TrafficUser.bytes_1h.desc(),
        "rate": TrafficUser.rate_bps.desc(),
        "new": TrafficUser.created_at.desc(),
    }.get(sort, TrafficUser.bytes_24h.desc())
    users = (await db.execute(stmt.order_by(order).limit(limit))).scalars().all()
    total = (await db.execute(select(func.count()).select_from(TrafficUser))).scalar_one()
    flagged_count = (await db.execute(
        select(func.count()).select_from(TrafficUser).where(TrafficUser.flag != "")
    )).scalar_one()

    now = time.time()
    cur_hour = int(now // 3600)
    ids = [u.uuid for u in users]
    spark: dict[str, list[int]] = {i: [0] * 24 for i in ids}
    week: dict[str, int] = {}
    if ids:
        for uuid, h, b in (await db.execute(
            select(TrafficHour.user_uuid, TrafficHour.hour, TrafficHour.bytes).where(
                TrafficHour.user_uuid.in_(ids), TrafficHour.hour > cur_hour - 24
            )
        )).all():
            idx = 23 - (cur_hour - h)
            if 0 <= idx < 24:  # часы сервера могли уйти назад — такие точки пропускаем
                spark[uuid][idx] = b
        week_start = (date.fromisoformat(_local_day(now)) - timedelta(days=6)).isoformat()
        week = dict((await db.execute(
            select(TrafficDay.user_uuid, func.sum(TrafficDay.bytes)).where(
                TrafficDay.user_uuid.in_(ids), TrafficDay.day >= week_start
            ).group_by(TrafficDay.user_uuid)
        )).all())
    node_names = {n.uuid: n.name for n in (await db.execute(select(Node))).scalars().all()}
    cfg = await settings_service.get_all(db)
    new_days = int(cfg.get("traffic_new_days") or 0)

    def is_new(u: TrafficUser) -> bool:
        age = user_age_days(u, now)
        return bool(new_days and age is not None and age < new_days)

    return {
        "total": total,
        "flagged": flagged_count,
        "items": [
            {
                "uuid": u.uuid,
                "username": u.username,
                "status": u.status,
                "telegram_id": u.telegram_id,
                "created_at": _iso(u.created_at),
                "online_at": _iso(u.online_at),
                "node": node_names.get(u.last_node_uuid or "", ""),
                "is_new": is_new(u),
                "bytes_1h": u.bytes_1h,
                "bytes_24h": u.bytes_24h,
                "bytes_7d": int(week.get(u.uuid) or 0),
                "rate_bps": u.rate_bps,
                "baseline_day": u.baseline_day,
                "flag": u.flag,
                "flag_title": RULE_TITLES.get(u.flag, ""),
                "flag_text": u.flag_text,
                "last_alert_at": _iso(u.last_alert_at),
                "muted": u.muted,
                "spark": spark.get(u.uuid, []),
            }
            for u in users
        ],
    }


async def top_for_summary(db: AsyncSession, n: int) -> list[str]:
    """Строки «топ по расходу за сутки» для ежедневного отчёта."""
    users = (await db.execute(
        select(TrafficUser).where(TrafficUser.bytes_24h > 0).order_by(TrafficUser.bytes_24h.desc()).limit(n)
    )).scalars().all()
    return [
        f"   {i}. <code>{esc(u.username)}</code> — <b>{fmt_bytes(u.bytes_24h)}</b>" + (" 🚩" if u.flag else "") + (" 🔕" if u.muted else "")
        for i, u in enumerate(users, 1)
    ]
