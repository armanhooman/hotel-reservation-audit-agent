"""Seeded sample for a 36-room hotel with seasonal demand and planned repairs."""

from datetime import date, timedelta
from random import Random

from generate_sample_data import DATA_DIR, write_audit_exports, write_csv
from monthly_bookings import AUDIT_MONTHS, BOOKINGS_FILE, INVENTORY_FILE, MONTH_REPORTS, YEAR

DEMAND = (.52, .48, .63, .67, .72, .79, .87, .92, .74, .66, .55, .81)
CANCEL_RATES = (.10, .09, .12, .10, .10, .12, .10, .11, .26, .12, .10, .14)
ROOMS = 36


def blocked_rooms(day):
    if day.month == 11 and 4 <= day.day <= 23:
        return 9
    if day.month == 3 and 5 <= day.day <= 10:
        return 4
    return 0


def generate_monthly_sample():
    rng = Random(2025)
    year_end = date(YEAR + 1, 1, 1)
    occupied_until = [date(YEAR, 1, 1)] * ROOMS
    inventory, bookings = [], []
    audit_ids = {9: [], 11: []}
    audit_starts = {9: 1001, 11: 3001}
    day = date(YEAR, 1, 1)
    while day < year_end:
        allowed = ROOMS - blocked_rooms(day)
        demand = min(.97, DEMAND[day.month - 1] + (.09 if day.weekday() in (4, 5) else 0))
        for room in range(allowed):
            if occupied_until[room] > day or rng.random() >= demand:
                continue
            if rng.random() < CANCEL_RATES[day.month - 1]:
                bookings.append((10000 + len(bookings), day, day + timedelta(days=1), "cancelled"))
                continue
            nights = rng.choices((1, 2, 3), (55, 33, 12))[0]
            for offset in range(1, nights):
                next_day = day + timedelta(days=offset)
                if next_day >= year_end or room >= ROOMS - blocked_rooms(next_day):
                    nights = offset
                    break
            occupied_until[room] = day + timedelta(days=nights)
            batch = audit_ids.get(day.month)
            identifier = 10000 + len(bookings)
            if batch is not None and len(batch) < 120:
                identifier = audit_starts[day.month] + len(batch)
                batch.append(identifier)
            bookings.append((identifier, day, occupied_until[room], "completed"))
        inventory.append((day, ROOMS, ROOMS - allowed))
        day += timedelta(days=1)
    DATA_DIR.mkdir(exist_ok=True)
    if any(len(ids) != 120 for ids in audit_ids.values()):
        raise ValueError("Not enough completed reservations for the audit samples.")
    write_csv(BOOKINGS_FILE, ("reservation_id", "arrival", "departure", "status"), bookings)
    write_csv(INVENTORY_FILE, ("date", "total", "blocked"), inventory)
    completed_by_month = {month: [] for month in MONTH_REPORTS.values()}
    for identifier, arrival, _, status in bookings:
        if status == "completed":
            completed_by_month[arrival.month].append(identifier)
    write_audit_exports(
        {run: audit_ids[month] for run, month in AUDIT_MONTHS.items()},
        {run: completed_by_month[month] for run, month in MONTH_REPORTS.items()},
    )


if __name__ == "__main__":
    generate_monthly_sample()
