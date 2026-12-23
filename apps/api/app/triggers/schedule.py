from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ScheduleConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    frequency: Literal["interval", "hourly", "daily", "weekly"]
    interval_minutes: int | None = Field(default=None, ge=1, le=1440)
    at: str | None = Field(default=None, pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    weekday: int | None = Field(default=None, ge=0, le=6)
    timezone: str = Field(default="UTC", min_length=1, max_length=64)

    @model_validator(mode="after")
    def validate_frequency_fields(self) -> "ScheduleConfig":
        try:
            ZoneInfo(self.timezone)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("Schedule timezone is invalid.") from exc
        if self.frequency == "interval":
            if self.interval_minutes is None or self.at is not None or self.weekday is not None:
                raise ValueError("Interval schedules require interval_minutes only.")
        elif self.frequency == "hourly":
            if self.interval_minutes is not None or self.at is not None or self.weekday is not None:
                raise ValueError("Hourly schedules do not accept additional timing fields.")
        elif self.frequency == "daily":
            if self.at is None or self.interval_minutes is not None or self.weekday is not None:
                raise ValueError("Daily schedules require at and do not accept other timing fields.")
        elif self.frequency == "weekly":
            if self.at is None or self.weekday is None or self.interval_minutes is not None:
                raise ValueError("Weekly schedules require at and weekday.")
        return self


def current_occurrence(config: ScheduleConfig, now: datetime) -> datetime | None:
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    local_now = now.astimezone(ZoneInfo(config.timezone))
    if config.frequency == "interval":
        interval_seconds = int(config.interval_minutes or 1) * 60
        epoch = int(now.timestamp())
        return datetime.fromtimestamp(epoch - epoch % interval_seconds, timezone.utc)
    if config.frequency == "hourly":
        return local_now.replace(minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    hour, minute = (int(part) for part in (config.at or "00:00").split(":"))
    scheduled_time = time(hour, minute)
    day = local_now.date()
    if config.frequency == "weekly":
        day -= timedelta(days=(local_now.weekday() - int(config.weekday)) % 7)
    candidate = datetime.combine(day, scheduled_time, ZoneInfo(config.timezone))
    if candidate > local_now:
        day -= timedelta(days=7 if config.frequency == "weekly" else 1)
        candidate = datetime.combine(day, scheduled_time, ZoneInfo(config.timezone))
    return candidate.astimezone(timezone.utc)
