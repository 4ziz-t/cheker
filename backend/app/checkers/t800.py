"""Источник: T-800 — SSH-проверка (порт 22) из ваших локаций в России и из Европы, по образцу Red Atlas.

Локации:
  • Европа — встроенная: проверка идёт прямо с этого сервера (контрольная точка);
  • локации в России — сколько угодно ваших серверов с агентом check-ip. Добавляются в
    «Настройки → Интеграции → T-800»: по IP и паролю Cheker сам ставит агент (services/t800_installer.py),
    или вручную — URL и ключ уже работающего агента. Хранятся в core/t800_store.py.

Как проверяется точка: рукопожатие SSH как у клиента OpenSSH — до ответа сервера с host-ключом
(core/ssh_probe.py; та же копия — в агенте). Одного приветствия «SSH-…» мало: ТСПУ часто пропускает
его, а режет трафик на версии клиента или обмене ключами — тогда `ssh` молча висит.
  дошли до ответа сервера               → открывается
  таймаут/сброс на любом шаге           → не открывается (так выглядит бан)
  отказ / не SSH                        → нет ответа (порт закрыт или там не SSH — судить нельзя)
Агент старой версии (без «probe: handshake» в ответе) смотрит только приветствие — его «доступно»
не засчитывается, пока агент не переустановят.

Удалённый API: POST {url}/api/v1/check/ssh {"ip": "…"}, заголовок X-Api-Key;
поле conclusion: NOT_BLOCKED | BLOCKED | UNKNOWN.

Вердикт (как у Red Atlas):
  • из Европы не открывается и из локаций тоже → это не бан, а неработающий сервер
    (ошибка, в итог не засчитывается);
  • из Европы порт закрыт / не SSH → судить нельзя;
  • из Европы проверить не удалось (ошибка сети на этом сервере) → контроля нет, судим только по локациям;
  • иначе бан, если не открывается t800_fail_percent % ответивших локаций и больше
    (100 — из всех, 50 — из половины, 1 — хотя бы из одной).
Порт всегда 22 — порт сервиса из настроек домена для T-800 не используется.
"""
import asyncio
import time
from typing import Any

import httpx

from app.checkers.base import BaseChecker, CheckResult
from app.checkers.registry import register_checker
from app.core import ssh_probe, t800_store

SSH_PORT = 22
SSH_TIMEOUT = 5.0
REMOTE_TIMEOUT = 30.0  # полное рукопожатие SSH на агенте занимает до ~17 с (на одну попытку)
EUROPE_NAME = "Европа"
# Одна попытка иногда срывается и без бана (sshd под атакой ботов обрывает часть подключений,
# теряются пакеты), а иногда проходит и при бане. Поэтому каждая точка проверяется 3 раза:
# не подключилась 2 раза из 3 — «не открывается», иначе — «открывается».
ATTEMPTS = 3
FAILS_TO_BLOCK = 2
RETRY_PAUSE = 2.0  # с между попытками

OK, FAIL, NONE, ERROR = "ok", "fail", "none", "error"
OUTDATED_TEXT = "агент устарел — нажмите «Переустановить» в Интеграциях → T-800"


async def check_ssh_local(ip: str) -> dict[str, Any]:
    """Встроенная проверка с этого сервера (локация «Европа») — полным рукопожатием SSH."""
    try:
        r = await asyncio.wait_for(asyncio.to_thread(ssh_probe.probe, ip, SSH_PORT, SSH_TIMEOUT, 12.0), timeout=20)
    except asyncio.TimeoutError:
        return {"state": FAIL, "status": "timeout", "text": "таймаут"}
    out: dict[str, Any] = {k: r[k] for k in ("banner", "latency_ms", "stage", "note") if r.get(k) is not None}
    result = r["result"]
    if result == "ok":
        return {**out, "state": OK, "status": "open", "text": r["text"]}
    if result == "blocked":
        out.pop("latency_ms", None)
        return {**out, "state": FAIL, "status": r.get("reason", "timeout"), "text": r["text"]}
    out.pop("latency_ms", None)
    return {**out, "state": NONE, "status": {"closed": "closed", "no_ssh": "no_ssh_banner"}.get(result, "error"),
            "text": r["text"]}


def remote_locations() -> list[dict[str, str]]:
    """Рабочие локации в России (установленные или добавленные вручную, с URL)."""
    return [
        {
            "id": loc["id"],
            "name": (loc.get("name") or "").strip() or f"Локация {i}",
            "url": loc["url"].rstrip("/"),
            "token": loc.get("token") or "",
        }
        for i, loc in enumerate(t800_store.active(), start=1)
    ]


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
    if data.get("stage"):
        out["stage"] = data["stage"]
    if conclusion == "NOT_BLOCKED":
        if data.get("probe") != "handshake":
            # агент старой версии смотрит только приветствие сервера и показывает «доступно»,
            # даже когда ТСПУ режет SSH дальше — такому ответу не верим
            out.pop("latency_ms", None)
            return {**out, "state": NONE, "outdated": True, "text": OUTDATED_TEXT}
        return {**out, "state": OK, "text": str(data.get("text") or "SSH отвечает")}
    if conclusion in ("BLOCKED", "SUSPECTED_FILTERED_OR_UNREACHABLE", "FILTERED_OR_UNREACHABLE"):
        out.pop("latency_ms", None)
        return {**out, "state": FAIL, "text": str(data.get("text") or "таймаут")}
    out.pop("latency_ms", None)
    text = {"closed": "порт закрыт", "no_ssh_banner": "не SSH"}.get(status) or (data.get("error") or "нет ответа")
    return {**out, "state": NONE, "text": str(text)}


async def _with_retry(run) -> dict[str, Any]:
    """Проверить точку 3 раза: не подключилась 2 раза из 3 — «не открывается», иначе — «открывается».

    Как только исход ясен (2 неудачи или 2 успеха), третью попытку не делаем — она ничего не изменит.
    Агент не ответил — попытка не засчитывается ни туда, ни сюда.
    Порт закрыт / не SSH / устаревший агент — судить нельзя, сразу возвращаем как есть.
    """
    results: list[dict[str, Any]] = []
    for i in range(ATTEMPTS):
        if i:
            await asyncio.sleep(RETRY_PAUSE)
        r = await run()
        if r["state"] == NONE:
            r["attempts"] = i + 1
            return r
        results.append(r)
        fails = sum(1 for x in results if x["state"] == FAIL)
        oks = sum(1 for x in results if x["state"] == OK)
        if fails >= FAILS_TO_BLOCK or oks > ATTEMPTS - FAILS_TO_BLOCK:
            break

    fails = [x for x in results if x["state"] == FAIL]
    oks = [x for x in results if x["state"] == OK]
    n = len(results)
    if len(fails) >= FAILS_TO_BLOCK:
        out = dict(fails[-1])
        out["text"] = f"{out.get('text') or 'не открывается'} ({len(fails)} из {n} попыток не прошли)"
    elif oks:
        out = dict(oks[-1])
        if fails:
            out["text"] = f"{out.get('text') or 'SSH отвечает'} ({len(fails)} из {n} попыток не прошла)"
    else:
        out = dict(results[-1])  # агент так и не ответил
    out["attempts"] = n
    out["attempts_ok"] = len(oks)
    out["attempts_fail"] = len(fails)
    return out


@register_checker
class T800Checker(BaseChecker):
    name = "t800"
    title = "T-800"
    enabled_by_default = True

    async def check(self, ip: str, port: int | None = None) -> CheckResult:
        locs = remote_locations()
        tasks = [
            _with_retry(lambda: check_ssh_local(ip)),
            *(_with_retry(lambda loc=loc: check_ssh_remote(self.client, loc, ip)) for loc in locs),
        ]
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
                error="не добавлены локации в РФ (Настройки → Интеграции → T-800)",
            )

        if not answered:
            details["status"] = "unknown"
            errs = "; ".join(f"{p['name']}: {p['text']}" for p in points if p["kind"] == "remote")
            return CheckResult(self.name, None, details=details, error=f"локации не ответили — {errs}")

        fail_pct = (len(answered) - r_ok) * 100 / len(answered)
        threshold = float(self.options.get("t800_fail_percent") or 100)
        failing = fail_pct >= threshold

        # из Европы сервер прислал приветствие SSH, но дальше трафик встал/сброшен — сервер жив,
        # просто SSH режется и оттуда тоже. Это бан, а не «сервер не работает»
        eu_alive = europe["state"] == FAIL and europe.get("stage") in ("version", "kex_reply")
        details["europe_alive"] = eu_alive

        if failing and eu_alive:
            details["status"] = "blocked"
            details["verdict"] = "SSH отвечает, но дальше приветствия режется — из ваших локаций и из Европы"
            return CheckResult(self.name, True, details=details)

        if europe["state"] == FAIL:
            if failing:
                details["status"] = "down"
                return CheckResult(
                    self.name, None, details=details,
                    error="SSH не отвечает ни из ваших локаций, ни из Европы — похоже, не работает сам сервер",
                )
        elif europe["state"] == NONE and europe.get("status") == "error" and failing:
            # проблема с сетью на самом этом сервере (например, Network is unreachable) — о целевом IP
            # это ничего не говорит; контрольной точки нет, решают ваши локации
            details["status"] = "blocked"
            details["europe_unavailable"] = True
            details["verdict"] = "SSH не открывается из ваших локаций (из Европы проверить не удалось)"
            return CheckResult(self.name, True, details=details)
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
            if resp.status_code not in (200, 400, 422):
                return False, f"{loc['name']}: {_api_error(resp)}"
            # версия агента: старый проверяет только приветствие SSH и даёт ложное «доступно»
            try:
                info = (await self.client.get(f"{loc['url']}/", timeout=10)).json()
            except (httpx.HTTPError, ValueError):
                info = {}
            if not isinstance(info, dict) or info.get("ssh_probe") != "handshake":
                return False, f"{loc['name']}: {OUTDATED_TEXT}"
            return True, f"{loc['name']}: ок"

        results = await asyncio.gather(*(ping(loc) for loc in locs))
        text = " · ".join(msg for _, msg in results) + f" · {EUROPE_NAME}: этот сервер"
        if all(ok for ok, _ in results):
            return text
        return f"Ошибка: {text}"
