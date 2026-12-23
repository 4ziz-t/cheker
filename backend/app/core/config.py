"""Конфигурация приложения из переменных окружения (.env)."""
import re
from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- Доступ к панели ---
    app_password: str
    # домен панели (из .env, его же использует Caddy) — для ссылок в уведомлениях Telegram
    panel_domain: str = ""
    session_ttl_days: int = 7
    cookie_secure: bool = True
    login_max_attempts: int = 5          # неудачных попыток с одного IP
    login_window_minutes: int = 15       # окно подсчёта попыток
    login_lock_minutes: int = 15         # блокировка IP
    login_global_max_failures: int = 30  # всего неудачных попыток за час (защита от подбора с разных IP)
    login_global_lock_minutes: int = 30

    # --- Хранилище ---
    database_url: str = "sqlite+aiosqlite:///./data/cheker.db"

    # --- Часовой пояс для сводки и отображения ---
    tz: str = "Europe/Moscow"

    # --- Интеграции (значения из .env — запасные: из панели их можно переопределить) ---
    # --- Remnawave ---
    remnawave_url: str = ""
    remnawave_token: str = ""
    remnawave_api_key: str = ""   # X-Api-Key, если панель за Caddy с доп. защитой (необязательно)

    # --- Cloudflare ---
    cloudflare_api_token: str = ""
    cloudflare_account_id: str = ""   # нужен для токенов аккаунта (cfat_…)

    # --- Telegram ---
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    # отдельный бот и получатели для уведомлений о трафике (пусто — как у основного)
    telegram_traffic_bot_token: str = ""
    telegram_traffic_chat_id: str = ""
    telegram_api_url: str = "https://api.telegram.org"

    # --- Чекеры ---
    atlas_url: str = "https://atlas.redline.ac/api/v1"  # Red Atlas, без ключа
    latencylab_url: str = "https://console.latencylab.ru"
    latencylab_token: str = ""
    bschek_url: str = "https://bsbord.com/v1"
    bschek_token: str = ""
    # T-800: Европа встроена (этот сервер), локации 1 и 2 — ваши серверы с check-ip
    t800_name: str = ""    # название локации 1, например «Москва»
    t800_url: str = ""     # базовый URL API локации 1, например https://ru1.example.com
    t800_token: str = ""   # X-Api-Key локации 1
    t800_2_name: str = ""
    t800_2_url: str = ""
    t800_2_token: str = ""

    # --- Прочее ---
    http_timeout: float = 20.0
    log_level: str = "INFO"

    @field_validator("app_password")
    @classmethod
    def _validate_password(cls, v: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9]{4,6}", v or ""):
            raise ValueError("APP_PASSWORD должен состоять из 4–6 латинских букв или цифр")
        return v


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
