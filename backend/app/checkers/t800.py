"""Источник: T-800 — личная SSH-проверка доступности IP:22.

API (Russian IP Check): POST /api/v1/check/ssh  {"ip": "…"}.
Решение берётся из поля conclusion:
  NOT_BLOCKED                         → доступен
  SUSPECTED_FILTERED_OR_UNREACHABLE   → подозрение на фильтр / недоступен
  иначе                               → неизвестно

Результат только для наблюдения: в голосование источников (decide) не входит.
"""
from typing import Any

import httpx

from app.checkers.base import BaseChecker, CheckResult
from app.checkers.registry import register_checker
from app.core import integrations
from app.core.config import get_settings


class T800Error(Exception):
    pass


@register_checker
class T800Checker(BaseChecker):
    name = "t800"
    title = "T-800"
    description = (
        "Личная SSH-проверка (порт 22) через ваш API. "
        "Пока только для наблюдения — в итог по источникам не входит"
    )
    enabled_by_default = False
    observation_only = True

    @property
    def _base(self) -> str:
        return (integrations.get("t800_url") or get_settings().t800_url or "").rstrip("/")

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        token = integrations.get("t800_token") or get_settings().t800_token
        if token:
            headers["X-Api-Key"] = token
        return headers

    async def check(self, ip: str, port: int | None = None) -> CheckResult:
        if not self._base:
            return CheckResult(
                self.name, None,
                error="не задан URL T-800 (Настройки → Интеграции)",
            )

        try:
            resp = await self.client.post(
                f"{self._base}/api/v1/check/ssh",
                headers=self._headers(),
                json={"ip": ip},
                timeout=30,
            )
        except httpx.HTTPError as e:
            return CheckResult(
                self.name, None,
                error=f"сетевая ошибка: {e.__class__.__name__}: {e}",
            )

        try:
            data = resp.json()
        except ValueError:
            return CheckResult(
                self.name, None,
                error=f"HTTP {resp.status_code}: ответ не JSON",
            )

        if resp.status_code == 401:
            return CheckResult(self.name, None, error="неверный API-ключ T-800")
        if resp.status_code >= 400:
            msg = data.get("detail") or data.get("error") or resp.reason_phrase
            if isinstance(msg, list):
                msg = "; ".join(str(x) for x in msg)
            return CheckResult(self.name, None, error=f"HTTP {resp.status_code}: {msg}")

        conclusion = (data.get("conclusion") or "").upper()
        status = data.get("status")
        details: dict[str, Any] = {
            "conclusion": conclusion,
            "status": status,
            "port": data.get("port") or 22,
            "type": data.get("type") or "ssh",
            "banner": data.get("banner"),
            "latency_ms": data.get("latency_ms"),
            "observation_only": True,
        }
        if data.get("error"):
            details["api_error"] = data["error"]

        if conclusion == "NOT_BLOCKED":
            details["verdict"] = "SSH доступен"
            return CheckResult(self.name, False, details=details)

        if conclusion in ("SUSPECTED_FILTERED_OR_UNREACHABLE", "FILTERED_OR_UNREACHABLE", "BLOCKED"):
            details["verdict"] = "SSH недоступен / фильтр"
            return CheckResult(self.name, True, details=details)

        details["verdict"] = "неизвестно"
        return CheckResult(self.name, None, details=details)

    async def status(self) -> str | None:
        if not self._base:
            return "URL не задан"
        token = integrations.get("t800_token") or get_settings().t800_token
        if not token and get_settings().t800_url:
            # API_KEY может быть выключен на стороне T-800
            return f"{self._base} · без ключа"
        if not token:
            return "ключ не задан"
        return f"{self._base} · ключ задан"
