"""Источник: T-800 — SSH-проверка (порт 22) из трёх локаций, по образцу Red Atlas.

Локации:
  • Европа — встроенная: проверка идёт прямо с этого сервера (контрольная точка);
  • Локация 1 и 2 — ваши серверы с API Russian IP Check (github.com/4ziz-t/check-ip),
    название, URL и ключ задаются в «Настройки → Интеграции → T-800».

Как проверяется точка: TCP-подключение к IP:22 и чтение SSH-баннера.
  баннер «SSH-…»     → открывается
  таймаут            → не открывается (так обычно выглядит бан: пакеты молча режутся)
  отказ / не SSH     → нет ответа (порт закрыт или там не SSH — судить нельзя)

Удалённый API: POST {url}/api/v1/check/ssh {"ip": "…"}, заголовок X-Api-Key;
поле conclusion: NOT_BLOCKED | BLOCKED | UNKNOWN.

Вердикт (как у Red Atlas):
  • из Европы не открывается и из локаций тоже → это не бан, а неработающий сервер
    (ошибка, в итог не засчитывается);
  • из Европы порт закрыт / не SSH → судить нельзя;
  • иначе бан, если не открывается t800_fail_percent % ответивших локаций и больше
    (100 — из всех, 50 — хотя бы из одной из двух).
Порт всегда 22 — порт сервиса из настроек домена для T-800 не используется.
"""
import asyncio
import socket
import time
from typing import Any

import httpx

from app.checkers.base import BaseChecker, CheckResult
from app.checkers.registry import register_checker
from app.core import integrations

SSH_PORT = 22
SSH_TIMEOUT = 5.0
REMOTE_TIMEOUT = 20.0
EUROPE_NAME = "Европа"

# Ключи интеграций для удалённых локаций: (slot, name, url, token)
REMOTE_SLOTS = (
    ("1", "t800_name", "t800_url", "t800_token"),
    ("2", "t800_2_name", "t800_2_url", "t800_2_token"),
)

OK, FAIL, NONE, ERROR = "ok", "fail", "none", "error"


def _probe_ssh(ip: str) -> tuple[str, int]:
    """Подключиться к IP:22 и прочитать первую строку SSH-баннера (блокирующая функция).

    Возвращает баннер и время TCP-подключения в мс.
    """
    started = time.monotonic()
    with socket.create_connection((ip, SSH_PORT), timeout=SSH_TIMEOUT) as sock:
        connect_ms = round((time.monotonic() - started) * 1000)
        sock.settimeout(SSH_TIMEOUT)
        banner = bytearray()
        while len(banner) < 255:
            ch = sock.recv(1)
            if not ch or ch == b"\n":
                break
            if ch != b"\r":
                banner.extend(ch)
        return banner.decode("ascii", errors="replace"), connect_ms


async def check_ssh_local(ip: str) -> dict[str, Any]:
    """Встроенная проверка с этого сервера (локация «Европа")."""
    try:
        banner, latency = await asyncio.wait_for(asyncio.to_thread(_probe_ssh, ip), timeout=SSH_TIMEOUT * 2 + 1)
    except (socket.timeout, TimeoutError, asyncio.TimeoutError):
        return {"state": FAIL, "status": "timeout", "text": "таймаут"}
    except ConnectionRefusedError:
        return {"state": NONE, "status": "closed", "text": "порт закрыт"}
    except OSError as e:
        return {"state": NONE, "status": "error", "text": f"ошибка сети: {e.strerror or e}"}
    if banner.startswith("SSH-"):
        return {"state": OK, "status": "open", "text": "SSH отвечает", "banner": banner[:120], "latency_ms": latency}
    return {"state": NONE, "status": "no_ssh_banner", "text": "не SSH", "banner": banner[:120], "latency_ms": latency}


def remote_locations() -> list[dict[str, str]]:
    """Настроенные удалённые локации (с непустым URL)."""
    result = []
    for slot, name_key, url_key, token_key in REMOTE_SLOTS:
        url = (integrations.get(url_key) or "").rstrip("/")
        if not url:
            continue
        result.append({
            "slot": slot,
            "name": (integrations.get(name_key) or "").strip() or f"Локация {slot}",
            "url": url,
            "token": integrations.get(token_key) or "",
        })
    return result


def _headers(token: str) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Api-Key"] = token
    return headers


def _api_error(resp: httpx.Response) -> str:
    if resp.status_code == 401:
        return "неверный API-ключ"
    try:
        data = resp.json()
        msg = data.get("detail") or data.get("error") or resp.reason_phrase
    except ValueError:
        msg = resp.reason_phrase
    if isinstance(msg, list):
        msg = "; ".join(str(x) for x in msg)
    return f"HTTP {resp.status_code}: {msg}"


async def check_ssh_remote(client: httpx.AsyncClient, loc: dict[str, str], ip: str) -> dict[str, Any]:
    try:
        resp = await client.post(
            f"{loc['url']}/api/v1/check/ssh",
            headers=_headers(loc["token"]),
            json={"ip": ip},
            timeout=REMOTE_TIMEOUT,
        )
    except httpx.HTTPError as e:
        return {"state": ERROR, "text": f"API недоступен: {e.__class__.__name__}"}
    if resp.status_code >= 400:
        return {"state": ERROR, "text": _api_error(resp)}
    try:
        data = resp.json()
    except ValueError:
        return {"state": ERROR, "text": f"HTTP {resp.status_code}: ответ не JSON"}

    conclusion = str(data.get("conclusion") or "").upper()
    status = data.get("status") or ""
    out: dict[str, Any] = {"conclusion": conclusion, "status": status}
    if data.get("banner"):
        out["banner"] = str(data["banner"])[:120]
    # время SSH берём только из ответа API (время HTTP-запроса — не то же самое)
    latency = data.get("latency_ms")
    if isinstance(latency, (int, float)):
        out["latency_ms"] = round(latency)
    if conclusion == "NOT_BLOCKED":
        return {**out, "state": OK, "text": "SSH отвечает"}
    if conclusion in ("BLOCKED", "SUSPECTED_FILTERED_OR_UNREACHABLE", "FILTERED_OR_UNREACHABLE"):
        out.pop("latency_ms", None)
        return {**out, "state": FAIL, "text": "таймаут"}
    out.pop("latency_ms", None)
    text = {"closed": "порт закрыт", "no_ssh_banner": "не SSH"}.get(status) or (data.get("error") or "нет ответа")
    return {**out, "state": NONE, "text": str(text)}


@register_checker
class T800Checker(BaseChecker):
    name = "t800"
    title = "T-800"
    description = (
        "SSH-проверка порта 22 из трёх локаций, как у Red Atlas: две ваши локации "
        "(обычно в России) и контрольная точка в Европе — сам этот сервер. Если из Европы SSH отвечает, "
        "а из ваших локаций нет — это бан. Если не отвечает нигде — это не бан, а неработающий сервер. "
        "Входит в общий итог и по расписанию проверяет все IP в базе. "
        "Локации добавляются в «Настройки → Интеграции → T-800»"
    )
    enabled_by_default = True

    async def check(self, ip: str, port: int | None = None) -> CheckResult:
        locs = remote_locations()
        tasks = [check_ssh_local(ip), *(check_ssh_remote(self.client, loc, ip) for loc in locs)]
        europe, *remote = await asyncio.gather(*tasks)

        points: list[dict[str, Any]] = [{"name": EUROPE_NAME, "kind": "control", **europe}]
        points += [{"name": loc["name"], "kind": "remote", **r} for loc, r in zip(locs, remote)]

        answered = [p for p in points if p["kind"] == "remote" and p["state"] in (OK, FAIL)]
        r_ok = sum(1 for p in answered if p["state"] == OK)
        details: dict[str, Any] = {
            "port": SSH_PORT,
            "points": points,
            "remote_total": len(locs),
            "remote_answered": len(answered),
            "remote_ok": r_ok,
            "europe": europe["state"],
            "checked_at": time.time(),
        }

        if not locs:
            details["status"] = "no_locations"
            return CheckResult(
                self.name, None, details=details,
                error="не добавлены локации (Настройки → Интеграции → T-800)",
            )

        if not answered:
            details["status"] = "unknown"
            errs = "; ".join(f"{p['name']}: {p['text']}" for p in points if p["kind"] == "remote")
            return CheckResult(self.name, None, details=details, error=f"локации не ответили — {errs}")

        fail_pct = (len(answered) - r_ok) * 100 / len(answered)
        threshold = float(self.options.get("t800_fail_percent") or 100)
        failing = fail_pct >= threshold

        if europe["state"] == FAIL:
            if failing:
                details["status"] = "down"
                return CheckResult(
                    self.name, None, details=details,
                    error="SSH не отвечает ни из ваших локаций, ни из Европы — похоже, не работает сам сервер",
                )
        elif europe["state"] == NONE and failing:
            details["status"] = "unknown"
            return CheckResult(
                self.name, None, details=details,
                error=f"из Европы: {europe['text']} — по SSH судить нельзя",
            )

        if failing:
            details["status"] = "blocked"
            details["verdict"] = "SSH не открывается из ваших локаций, из Европы открывается"
            return CheckResult(self.name, True, details=details)

        details["status"] = "open" if r_ok == len(answered) else "partial"
        details["verdict"] = (
            "SSH открывается из всех локаций" if r_ok == len(answered)
            else f"SSH открывается из {r_ok} из {len(answered)} локаций"
        )
        return CheckResult(self.name, False, details=details)

    async def status(self) -> str | None:
        """Короткая проверка локаций: доступен ли API и подходит ли ключ (без проверки IP)."""
        locs = remote_locations()
        if not locs:
            return "Локации не заданы · Европа (этот сервер) готова"

        async def ping(loc: dict[str, str]) -> tuple[bool, str]:
            # пустой ip: при неверном ключе API вернёт 401, при верном — 400 (адрес не прошёл проверку)
            try:
                resp = await self.client.post(
                    f"{loc['url']}/api/v1/check/ssh", headers=_headers(loc["token"]), json={"ip": ""}, timeout=10,
                )
            except httpx.HTTPError as e:
                return False, f"{loc['name']}: недоступен ({e.__class__.__name__})"
            if resp.status_code in (200, 400, 422):
                return True, f"{loc['name']}: ок"
            return False, f"{loc['name']}: {_api_error(resp)}"

        results = await asyncio.gather(*(ping(loc) for loc in locs))
        text = " · ".join(msg for _, msg in results) + f" · {EUROPE_NAME}: этот сервер"
        if all(ok for ok, _ in results):
            return text
        return f"Ошибка: {text}"
