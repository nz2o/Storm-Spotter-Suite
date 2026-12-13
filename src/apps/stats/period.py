"""A date range in the viewer's time zone: whole local days, "to" inclusive."""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from django.utils import timezone

DEFAULT_DAYS = 30
MAX_DAYS = 366


@dataclass
class Period:
    start: datetime  # inclusive, aware
    end: datetime  # exclusive, aware
    start_date: date
    end_date: date
    zone: str

    @classmethod
    def from_query(cls, query, zone):
        tz = ZoneInfo(zone)
        today = timezone.now().astimezone(tz).date()

        def day(name, default):
            try:
                return datetime.strptime(query.get(name, ""), "%Y-%m-%d").date()
            except ValueError:
                return default

        end_date = day("to", today)
        start_date = day("from", end_date - timedelta(days=DEFAULT_DAYS - 1))
        if start_date > end_date:
            start_date, end_date = end_date, start_date
        if (end_date - start_date).days >= MAX_DAYS:
            start_date = end_date - timedelta(days=MAX_DAYS - 1)
        return cls(
            start=datetime.combine(start_date, time.min, tz),
            end=datetime.combine(end_date + timedelta(days=1), time.min, tz),
            start_date=start_date,
            end_date=end_date,
            zone=zone,
        )

    @property
    def tz(self):
        return ZoneInfo(self.zone)

    def local(self, when, fmt="%Y-%m-%d %H:%M"):
        return when.astimezone(self.tz).strftime(fmt) if when else ""

    def querystring(self):
        return urlencode({"from": self.start_date.isoformat(), "to": self.end_date.isoformat()})

    def filename(self, what):
        return f"{what}-{self.start_date:%Y%m%d}-{self.end_date:%Y%m%d}.csv"
