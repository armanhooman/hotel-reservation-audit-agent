"""Historical monthly performance from daily hotel records."""

import csv
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, timedelta

from count_reservations import DATA_DIR, MONTH_REPORTS

YEAR = 2025
MONTHS = ("ژانویه", "فوریه", "مارس", "آوریل", "مه", "ژوئن", "ژوئیه", "اوت", "سپتامبر", "اکتبر", "نوامبر", "دسامبر")
INVENTORY_FILE = "hotel_daily_room_capacity.csv"
BOOKINGS_FILE = "hotel_booking_history.csv"
AUDIT_MONTHS = {"A": 9, "B": 9, "C": 9, "D": 9, "E": 11}
FIELDS = ("completed", "cancelled", "total", "blocked", "occupied")


@dataclass(frozen=True)
class Month:
    completed: int
    cancelled: int
    total: int
    blocked: int
    occupied: int

    @property
    def sellable(self):
        return self.total - self.blocked

    @property
    def remaining(self):
        return self.sellable - self.occupied


def days_between(start, end):
    return (start + timedelta(days=offset) for offset in range((end - start).days))


def load_hotel_days(directory=DATA_DIR):
    """Derive booking counts and occupied nights from the hotel's booking records."""
    calendar = {day: [0, 0, 0] for day in days_between(date(YEAR, 1, 1), date(YEAR + 1, 1, 1))}
    seen = set()
    with (directory / BOOKINGS_FILE).open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file, strict=True)
        if not {"reservation_id", "arrival", "departure", "status"}.issubset(reader.fieldnames or ()):
            raise ValueError("Missing booking columns.")
        for row in reader:
            arrival, departure = date.fromisoformat(row["arrival"]), date.fromisoformat(row["departure"])
            identifier = row["reservation_id"]
            if not identifier or identifier in seen or arrival not in calendar or not arrival < departure <= date(YEAR + 1, 1, 1):
                raise ValueError(f"Invalid booking on {arrival}.")
            seen.add(identifier)
            if row["status"] == "completed":
                calendar[arrival][0] += 1
                for day in days_between(arrival, departure):
                    calendar[day][2] += 1
            elif row["status"] == "cancelled":
                calendar[arrival][1] += 1
            else:
                raise ValueError(f"Invalid booking status on {arrival}.")

    daily = {}
    with (directory / INVENTORY_FILE).open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file, strict=True)
        if not {"date", "total", "blocked"}.issubset(reader.fieldnames or ()):
            raise ValueError("Missing daily inventory columns.")
        for row in reader:
            day = date.fromisoformat(row["date"])
            if day not in calendar or day in daily:
                raise ValueError(f"Invalid inventory date {day}.")
            completed, cancelled, occupied = calendar[day]
            record = Month(completed, cancelled, int(row["total"]), int(row["blocked"]), occupied)
            if min(record.total, record.blocked, record.remaining) < 0:
                raise ValueError(f"Invalid capacity on {day}.")
            daily[day] = record
    if daily.keys() != calendar.keys():
        raise ValueError("Incomplete daily inventory.")
    return daily


def summarize_days(daily, start, end):
    records = [daily[day] for day in days_between(start, end)]
    return Month(*(sum(getattr(record, field) for record in records) for field in FIELDS))


def month_ranges(month):
    start = date(YEAR, month, 1)
    last_day = monthrange(YEAR, month)[1]
    return [(start + timedelta(days=offset), start + timedelta(days=min(offset + 7, last_day)))
            for offset in range(0, last_day, 7)]


def load_months(directory=DATA_DIR, *, daily=None):
    if daily is None:
        daily = load_hotel_days(directory)
    months = {}
    for month in range(1, 13):
        ranges = month_ranges(month)
        months[month] = summarize_days(daily, ranges[0][0], ranges[-1][1])
    return months
