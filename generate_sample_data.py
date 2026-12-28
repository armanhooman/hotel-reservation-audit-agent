import csv
from count_reservations import DATA_DIR, REJECTIONS_FILE, STAGE_FILES

ARRIVAL = "تاریخ ورود در دادهٔ ارسالی گزارش خالی است"
ROOM_TYPE = "نوع اتاق در فهرست گزارش تعریف نشده است"
STATUS = "وضعیت رزرو در فایل ارسالی برای گزارش قابل‌شناسایی نیست"
DEPARTURE = "تاریخ خروج در نسخهٔ ارسالی قبل از تاریخ ورود است"
CHANNEL = "کانال فروش در فهرست گزارش تعریف نشده است"

# Missing at extraction, missing after extraction, documented reasons, and extra IDs.
MONTHLY_ISSUES = {
    "M01": (7, 0, (), 0),
    "M02": (0, 9, ((ROOM_TYPE, 9),), 0),
    "M03": (0, 3, ((STATUS, 3),), 3),
    "M04": (4, 8, ((DEPARTURE, 5), (STATUS, 2)), 0),
    "M05": (0, 11, ((CHANNEL, 11),), 0),
    "M06": (13, 0, (), 0),
    "M07": (0, 14, ((ROOM_TYPE, 8), (ARRIVAL, 4)), 0),
    "M08": (0, 0, (), 5),
    "M09": (12, 18, ((ARRIVAL, 10), (CHANNEL, 8)), 0),
    "M10": (0, 7, ((STATUS, 4), (DEPARTURE, 3)), 0),
    "M11": (9, 14, ((ARRIVAL, 5), (ROOM_TYPE, 3)), 0),
    "M12": (5, 6, ((CHANNEL, 3), (DEPARTURE, 3)), 2),
}


def write_csv(filename, columns, rows, *, encoding="utf-8"):
    with (DATA_DIR / filename).open("w", encoding=encoding, newline="") as file:
        writer = csv.writer(file)
        writer.writerow(columns)
        writer.writerows(rows)


def write_audit_exports(source, monthly_source):
    """Write full monthly exports and retain the five teaching cases."""
    rejected_b = source["B"][40:80]
    ids_e = source["E"]
    rejected_e = ids_e[80:92]

    extracted = {**source, "A": source["A"][:80], "E": ids_e[:100]}
    report = {
        "A": extracted["A"],
        "B": [reservation_id for reservation_id in source["B"] if reservation_id not in rejected_b],
        "C": source["C"][:-1] + [2001],
        "D": source["D"],
        "E": ids_e[:80],
    }

    rejections = [
        (run, identifier, "تاریخ ورود خالی است")
        for run, ids in (("B", rejected_b), ("E", rejected_e))
        for identifier in ids
    ]
    for run, ids in monthly_source.items():
        upstream, downstream, reasons, extra = MONTHLY_ISSUES[run]
        extracted[run] = ids[upstream:]
        report[run] = extracted[run][downstream:] + list(range(90001, 90001 + extra))
        offset = 0
        for reason, count in reasons:
            rejections.extend((run, identifier, reason) for identifier in extracted[run][offset:offset + count])
            offset += count
    source = {**source, **monthly_source}
    columns = ("run_id", "reservation_id")
    for filename, runs in (
        (STAGE_FILES["source"], source),
        (STAGE_FILES["extracted"], extracted),
        (STAGE_FILES["report"], report),
    ):
        rows = [
            (run_id, reservation_id)
            for run_id, reservation_ids in runs.items()
            for reservation_id in reservation_ids
        ]
        write_csv(filename, columns, rows)

    write_csv(
        REJECTIONS_FILE,
        (*columns, "stage", "reason"),
        [
            (run_id, reservation_id, "validation", reason)
            for run_id, reservation_id, reason in rejections
        ],
        encoding="utf-8-sig",
    )


def generate_sample_data():
    from generate_monthly_sample import generate_monthly_sample

    generate_monthly_sample()


if __name__ == "__main__":
    generate_sample_data()


