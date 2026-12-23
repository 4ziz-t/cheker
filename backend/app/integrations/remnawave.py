"""Клиент API панели Remnawave — ТОЛЬКО ЧТЕНИЕ.

Cheker ничего не меняет в Remnawave: клиент умеет делать только GET-запросы
(список нод, статистика скорости, пользователи и их трафик). Любой другой метод запрещён в _request.
"""
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any

import httpx

from app.core import integrations
from app.core.http import get_http


class RemnawaveError(Exception):
    pass


def _to_float(v: Any) -> float | None:
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _to_int(v: Any) -> int | None:
    try:
        return int(float(v)) if v is not None else None
    except (TypeError, ValueError):
        return None


# эндпоинты «скорости в реальном времени» в разных версиях панели
REALTIME_PATHS = ("/api/bandwidth-stats/nodes/realtime", "/api/nodes/usage/realtime")

USAGE_USERS_LIMIT = 1_000_000  # статистика ноды нужна по всем пользователям, а не по топ-100


@dataclass
class RemnaNode:
    uuid: str
    name: str
    address: str
    port: int | None
    country_code: str
    is_connected: bool
    is_disabled: bool
    is_connecting: bool
    users_online: int | None
    xray_version: str | None
    last_status_message: str | None
    traffic_used_bytes: int | None = None
    # коэффициент потребления: на него панель умножает трафик ноды в счётчиках пользователей
    consumption_multiplier: float = 1.0
    position: int = 0  # порядок в панели Remnawave (viewPosition, иначе — порядок в ответе)

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> "RemnaNode":
        multiplier = _to_float(d.get("consumptionMultiplier"))
        versions = d.get("versions") if isinstance(d.get("versions"), dict) else {}  # новые версии панели
        return cls(
            uuid=d["uuid"],
            name=d.get("name") or "",
            address=d.get("address") or "",
            port=d.get("port"),
            country_code=d.get("countryCode") or "",
            is_connected=bool(d.get("isConnected")),
            is_disabled=bool(d.get("isDisabled")),
            is_connecting=bool(d.get("isConnecting")),
            users_online=d.get("usersOnline"),
            xray_version=d.get("xrayVersion") or versions.get("xray"),
            last_status_message=d.get("lastStatusMessage"),
            traffic_used_bytes=_to_int(d.get("trafficUsedBytes")),
            consumption_multiplier=1.0 if multiplier is None else multiplier,
            position=_to_int(d.get("viewPosition")) or 0,
        )


class RemnawaveClient:
    def __init__(self, client: httpx.AsyncClient | None = None):
        self.client = client or get_http()
        self.base = integrations.get("remnawave_url").rstrip("/")
        self.headers = {
            "Authorization": f"Bearer {integrations.get('remnawave_token')}",
            # панель отклоняет запросы по http без этих заголовков
            "X-Forwarded-Proto": "https",
            "X-Forwarded-For": "127.0.0.1",
        }
        api_key = integrations.get("remnawave_api_key")
        if api_key:
            self.headers["X-Api-Key"] = api_key

    async def _request(self, method: str, path: str) -> Any:
        if method.upper() != "GET":
            raise RemnawaveError("Cheker работает с Remnawave только на чтение")
        if not self.base or not integrations.get("remnawave_token"):
            raise RemnawaveError("Remnawave не настроен: укажите URL и токен в Настройках")
        try:
            resp = await self.client.request(method, f"{self.base}{path}", headers=self.headers)
        except httpx.HTTPError as e:
            raise RemnawaveError(f"Сетевая ошибка Remnawave: {e}") from e
        if resp.status_code >= 400:
            msg = resp.text[:300]
            try:
                msg = resp.json().get("message", msg)
            except ValueError:
                pass
            raise RemnawaveError(f"Remnawave HTTP {resp.status_code}: {msg}")
        try:
            data = resp.json()
        except ValueError as e:
            raise RemnawaveError("Remnawave вернул не JSON") from e
        return data.get("response", data)

    async def get_nodes(self) -> list[RemnaNode]:
        data = await self._request("GET", "/api/nodes")
        if isinstance(data, dict):  # на случай обёртки вида {"nodes": [...]}
            data = data.get("nodes")
        if not isinstance(data, list):
            raise RemnawaveError("Remnawave вернул неожиданный ответ на список нод")
        try:
            nodes = [RemnaNode.from_api(n) for n in data if isinstance(n, dict)]
        except KeyError as e:
            raise RemnawaveError(f"В ответе Remnawave у ноды нет поля {e}") from e
        # порядок как в панели: по viewPosition, при равных — как пришли в ответе
        if not any(n.position for n in nodes):
            for i, n in enumerate(nodes):
                n.position = i
        return sorted(nodes, key=lambda n: n.position)

    async def get_realtime_speeds(self) -> dict[str, int] | None:
        """Скорость нод (байт/с) из realtime-статистики панели.

        Возвращает {uuid: bytes_per_sec} или None, если ни один эндпоинт не поддерживается
        (тогда скорость считается по приросту trafficUsedBytes).
        """
        for path in REALTIME_PATHS:
            try:
                data = await self._request("GET", path)
            except RemnawaveError:
                continue
            items = data if isinstance(data, list) else (data or {}).get("nodes") or []
            speeds: dict[str, int] = {}
            for it in items:
                if not isinstance(it, dict):
                    continue
                uuid = it.get("nodeUuid") or it.get("uuid")
                total = _to_int(it.get("totalSpeedBps"))
                if total is None:
                    down, up = _to_int(it.get("downloadSpeedBps")), _to_int(it.get("uploadSpeedBps"))
                    total = (down or 0) + (up or 0) if (down is not None or up is not None) else None
                if uuid and total is not None:
                    speeds[uuid] = total
            if speeds:
                return speeds
        return None

    async def get_node_users_usage(self, node_uuid: str, start: date, end: date) -> dict[str, int]:
        """Реальный трафик пользователей через ноду за дни [start, end] (UTC): {username: байт}.

        Это та же статистика, что в карточке пользователя в панели, — без коэффициента потребления.
        """
        paths = (
            # Remnawave 2.5+
            f"/api/bandwidth-stats/nodes/{node_uuid}/users?start={start}&end={end}&topUsersLimit={USAGE_USERS_LIMIT}",
            # Remnawave до 2.5
            f"/api/nodes/usage/{node_uuid}/users/range?start={start}T00:00:00.000Z&end={end}T23:59:59.999Z",
        )
        error: RemnawaveError | None = None
        for path in paths:
            try:
                data = await self._request("GET", path)
                items = data.get("topUsers") if isinstance(data, dict) else data
                if not isinstance(items, list):
                    raise RemnawaveError("Remnawave вернул неожиданный ответ на трафик пользователей ноды")
            except RemnawaveError as e:
                error = error or e
                continue
            usage: dict[str, int] = {}
            for it in items:
                total = _to_int(it.get("total")) if isinstance(it, dict) else None
                if total and it.get("username"):
                    name = str(it["username"])
                    usage[name] = usage.get(name, 0) + total  # старые версии отдают строку на каждый день
            return usage
        raise error

    async def get_users(self, page_size: int = 500, max_pages: int = 200) -> list["RemnaUser"]:
        """Все пользователи панели (постранично). Только чтение — для мониторинга трафика."""
        users: list[RemnaUser] = []
        start = 0
        for _ in range(max_pages):
            data = await self._request("GET", f"/api/users?size={page_size}&start={start}")
            if isinstance(data, list):  # старые версии отдают список целиком
                items, total = data, len(data)
            elif isinstance(data, dict):
                items = data.get("users") or []
                total = _to_int(data.get("total"))
            else:
                raise RemnawaveError("Remnawave вернул неожиданный ответ на список пользователей")
            users += [RemnaUser.from_api(u) for u in items if isinstance(u, dict) and _user_key(u)]
            if isinstance(data, list) or not items or len(items) < page_size:
                break
            start += len(items)
            if total is not None and start >= total:
                break
        return users


def _dt(v: Any) -> datetime | None:
    """ISO-время из панели → naive UTC (как хранится в SQLite)."""
    if not v or not isinstance(v, str):
        return None
    try:
        dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt


def _user_key(d: dict[str, Any]) -> str | None:
    """Идентификатор пользователя: uuid (Remnawave до 3.0) или числовой id (3.x, где uuid больше нет)."""
    v = d.get("uuid") or d.get("id")
    return str(v) if v else None


@dataclass
class RemnaUser:
    uuid: str  # в Remnawave 3.x — числовой id строкой, см. _user_key
    username: str
    status: str
    telegram_id: str | None
    created_at: datetime | None
    expire_at: datetime | None
    first_connected_at: datetime | None
    online_at: datetime | None
    last_node_uuid: str | None
    # накопленный трафик: lifetime (не сбрасывается), если панель его отдаёт, иначе used
    traffic_bytes: int | None
    lifetime: bool  # True — traffic_bytes это lifetimeUsedTrafficBytes

    def is_active(self, now: datetime) -> bool:
        """Подписка действует: статус ACTIVE и срок не истёк (now — naive UTC).

        DISABLED (отключён), EXPIRED (подписка кончилась), LIMITED (выбран лимит трафика) — не активны.
        """
        if self.status.upper() != "ACTIVE":
            return False
        return self.expire_at is None or self.expire_at > now

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> "RemnaUser":
        # Remnawave 2.x кладёт счётчики в userTraffic, 1.x — прямо в пользователя
        t = d.get("userTraffic") if isinstance(d.get("userTraffic"), dict) else d
        lifetime = _to_int(t.get("lifetimeUsedTrafficBytes"))
        used = _to_int(t.get("usedTrafficBytes"))
        node = t.get("lastConnectedNodeUuid")
        if not node and isinstance(d.get("lastConnectedNode"), dict):
            node = d["lastConnectedNode"].get("uuid")
        tg = d.get("telegramId")
        return cls(
            uuid=_user_key(d),
            username=str(d.get("username") or d.get("shortUuid") or _user_key(d)),
            status=str(d.get("status") or ""),
            telegram_id=str(tg) if tg not in (None, "") else None,
            created_at=_dt(d.get("createdAt")),
            expire_at=_dt(d.get("expireAt")),
            first_connected_at=_dt(t.get("firstConnectedAt")),
            online_at=_dt(t.get("onlineAt")),
            last_node_uuid=str(node) if node else None,
            traffic_bytes=lifetime if lifetime is not None else used,
            lifetime=lifetime is not None,
        )
