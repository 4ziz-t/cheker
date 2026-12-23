"""Отправка уведомлений в Telegram (только исходящие сообщения)."""
import html
import logging
import re

import httpx

from app.core import integrations
from app.core.config import get_settings
from app.core.http import get_http

log = logging.getLogger(__name__)


class TelegramError(Exception):
    pass


def esc(text: object) -> str:
    return html.escape(str(text), quote=False)


def bot_token(traffic: bool = False) -> str:
    """Токен бота; для уведомлений о трафике — отдельного, а если он не указан — основного."""
    return (traffic and integrations.get("telegram_traffic_bot_token")) or integrations.get("telegram_bot_token")


def chat_ids(traffic: bool = False) -> list[str]:
    """Все получатели: chat id через запятую, пробел или с новой строки.

    Для уведомлений о трафике — отдельные, а если они не указаны — основные.
    """
    raw = (traffic and integrations.get("telegram_traffic_chat_id")) or integrations.get("telegram_chat_id")
    ids: list[str] = []
    for part in re.split(r"[,;\s]+", raw or ""):
        part = part.strip()
        if part and part not in ids:
            ids.append(part)
    return ids


async def _send_one(
    client: httpx.AsyncClient, url: str, chat_id: str, text: str, button: tuple[str, str] | None = None
) -> str | None:
    """Отправляет одному получателю. Возвращает текст ошибки или None.

    button — (подпись, ссылка): кнопка под сообщением. Если Telegram её не принял
    (например, адрес панели ему не нравится), сообщение уходит без кнопки.
    """
    payload = {
        "chat_id": chat_id,
        "text": text[:4000],
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if button:
        payload["reply_markup"] = {"inline_keyboard": [[{"text": button[0], "url": button[1]}]]}
    try:
        resp = await client.post(url, json=payload)
        if button and resp.status_code == 400 and "button" in resp.text.lower():
            log.warning("Telegram не принял кнопку %s — отправляю без неё: %s", button[1], resp.text[:200])
            payload.pop("reply_markup")
            resp = await client.post(url, json=payload)
    except httpx.HTTPError as e:
        return f"сетевая ошибка: {e}"
    if resp.status_code != 200:
        try:
            desc = resp.json().get("description", "")
        except ValueError:
            desc = resp.text[:200]
        return f"HTTP {resp.status_code}: {desc}"
    return None


def _split(text: str, limit: int = 3900) -> list[str]:
    """Telegram принимает до 4096 символов — длинный отчёт режем по строкам."""
    if len(text) <= limit:
        return [text]
    parts, cur = [], ""
    for line in text.split("\n"):
        if cur and len(cur) + len(line) + 1 > limit:
            parts.append(cur)
            cur = ""
        cur = f"{cur}\n{line}" if cur else line
    if cur:
        parts.append(cur)
    return parts


async def send_message(
    text: str, client: httpx.AsyncClient | None = None, button: tuple[str, str] | None = None,
    traffic: bool = False,
) -> int:
    """Отправляет сообщение всем получателям. Возвращает, скольким дошло.

    traffic — уведомление о трафике: через отдельного бота, если он указан.

    Если хоть одному не дошло — TelegramError с подробностями (остальным всё равно отправлено).
    """
    s = get_settings()
    token, ids = bot_token(traffic), chat_ids(traffic)
    if not token or not ids:
        raise TelegramError("Telegram не настроен: укажите токен бота и chat id в Настройках")
    client = client or get_http()
    url = f"{s.telegram_api_url.rstrip('/')}/bot{token}/sendMessage"

    failed = []
    parts = _split(text)
    for chat_id in ids:
        for i, part in enumerate(parts):
            # кнопка — под последней частью длинного сообщения
            err = await _send_one(client, url, chat_id, part, button if i == len(parts) - 1 else None)
            if err:
                failed.append(f"{chat_id}: {err}")
                log.warning("Telegram %s: %s", chat_id, err)
                break
    if failed:
        raise TelegramError(f"Доставлено {len(ids) - len(failed)} из {len(ids)}. Ошибки — " + "; ".join(failed))
    return len(ids)
