"""Мониторинг трафика пользователей Remnawave.

Храним не каждый снимок, а прирост: часовые итоги (несколько суток) и суточные (месяц).
Последнее значение счётчика — в TrafficUser, из него считается прирост при следующем опросе.
"""
from datetime import datetime

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, Float, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class TrafficUser(Base):
    __tablename__ = "traffic_users"

    uuid: Mapped[str] = mapped_column(String(64), primary_key=True)  # в Remnawave 3.x — числовой id
    username: Mapped[str] = mapped_column(String(255), default="")
    status: Mapped[str] = mapped_column(String(32), default="")
    telegram_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)        # создан в панели
    first_connected_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    online_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_node_uuid: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # последнее значение накопленного счётчика и когда оно снято
    counter: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    counter_ts: Mapped[float | None] = mapped_column(Float, nullable=True)
    first_seen_ts: Mapped[float | None] = mapped_column(Float, nullable=True)  # когда Cheker впервые его увидел

    # посчитанное на последнем опросе (для страницы «Трафик»)
    bytes_1h: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    bytes_24h: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    rate_bps: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")   # средняя за последний интервал
    rate_strikes: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # опросов подряд выше порога
    baseline_day: Mapped[int | None] = mapped_column(BigInteger, nullable=True)        # обычный расход за сутки

    # тревога
    flag: Mapped[str] = mapped_column(String(32), default="", server_default="")     # правило, если сейчас сработало
    flag_text: Mapped[str] = mapped_column(String(255), default="", server_default="")
    last_alert_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_alert_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)  # расход за сутки в момент тревоги
    muted: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")  # «не следить»


class TrafficNode(Base):
    """Последний снимок реального трафика пользователей через ноду с коэффициентом потребления меньше 1."""

    __tablename__ = "traffic_nodes"

    node_uuid: Mapped[str] = mapped_column(String(64), primary_key=True)
    day: Mapped[str] = mapped_column(String(10))    # сутки снимка, UTC — так их считает Remnawave
    ts: Mapped[float] = mapped_column(Float)        # когда снят
    totals: Mapped[dict] = mapped_column(JSON)      # {username: байт за эти сутки}


class TrafficHour(Base):
    """Прирост трафика пользователя за час (hour = unix-время // 3600)."""

    __tablename__ = "traffic_hours"
    __table_args__ = (Index("ix_traffic_hours_hour", "hour"),)

    user_uuid: Mapped[str] = mapped_column(String(64), primary_key=True)
    hour: Mapped[int] = mapped_column(Integer, primary_key=True)
    bytes: Mapped[int] = mapped_column(BigInteger, default=0)


class TrafficDay(Base):
    """Прирост трафика пользователя за сутки (day = 'YYYY-MM-DD' по часовому поясу панели)."""

    __tablename__ = "traffic_days"
    __table_args__ = (Index("ix_traffic_days_day", "day"),)

    user_uuid: Mapped[str] = mapped_column(String(64), primary_key=True)
    day: Mapped[str] = mapped_column(String(10), primary_key=True)
    bytes: Mapped[int] = mapped_column(BigInteger, default=0)
