import argparse
import csv
from pathlib import Path


DATA_DIR = Path(__file__).resolve().parent / "data"
STAGE_FILES = {
    "source": "audit_site_bookings.csv",
    "extracted": "audit_extracted_bookings.csv",
    "report": "audit_manager_report_bookings.csv",
}
REJECTIONS_FILE = "audit_booking_rejection_reasons.csv"
ANNUAL_REPORT = "Y2025"
MONTH_REPORTS = {f"M{month:02}": month for month in range(1, 13)}
RESERVATION_COLUMNS = ("run_id", "reservation_id")


class ReservationDataError(ValueError):
    """A missing or invalid CSV prevents a data check."""


def _read_csv(data_dir, filename, columns, *, optional=False):
    try:
        with (data_dir / filename).open(encoding="utf-8-sig", newline="") as file:
            reader = csv.DictReader(file, strict=True)
            header = reader.fieldnames or []
            if not set(columns).issubset(header) or len(header) != len(set(header)):
                raise ReservationDataError(f"ستون‌های فایل `{filename}` نامعتبرند.")
            for row in reader:
                if None in row or any(value is None for value in row.values()):
                    raise ReservationDataError(f"ردیف {reader.line_num} فایل `{filename}` تعداد ستون درست ندارد.")
                for column in columns:
                    row[column] = row[column].strip()
                    if not row[column]:
                        raise ReservationDataError(
                            f"در خط {reader.line_num} فایل `{filename}` ستون `{column}` خالی است."
                        )
                yield row
    except FileNotFoundError:
        if optional:
            raise
        raise ReservationDataError(f"فایل `{filename}` در دسترس نیست.") from None
    except (OSError, UnicodeError, csv.Error):
        raise ReservationDataError(f"خواندن فایل `{filename}` ممکن نیست.") from None


def list_run_ids(data_dir=None):
    directory = DATA_DIR if data_dir is None else data_dir
    rows = _read_csv(directory, STAGE_FILES["source"], RESERVATION_COLUMNS)
    runs = {row["run_id"] for row in rows}
    if MONTH_REPORTS.keys() <= runs:
        runs.add(ANNUAL_REPORT)
    return sorted(runs)


def _read_reservation_ids(run_id: str, stage: str) -> set[str]:
    if stage not in STAGE_FILES:
        valid_stages = ", ".join(STAGE_FILES)
        raise ValueError(f"Unknown stage {stage!r}. Choose from {valid_stages}.")

    filename = STAGE_FILES[stage]
    rows = _read_csv(DATA_DIR, filename, RESERVATION_COLUMNS)
    if run_id == ANNUAL_REPORT:
        # A report row belongs to its month, even if an erroneous ID repeats.
        return {f'{row["run_id"]}:{row["reservation_id"]}' for row in rows if row["run_id"] in MONTH_REPORTS}
    return {row["reservation_id"] for row in rows if row["run_id"] == run_id}


def reservation_stages(run_id: str) -> dict[str, set[str]]:
    return {stage: _read_reservation_ids(run_id, stage) for stage in STAGE_FILES}


def count_reservations(run_id: str) -> dict[str, int]:
    """Count unique reservation IDs in each stage for the given run."""
    return {stage: len(ids) for stage, ids in reservation_stages(run_id).items()}


def locate_reservation(run_id: str, reservation_id: str) -> dict[str, bool]:
    """Check actual membership, including reservations that appear only in the report."""
    return {
        stage: (any(key.partition(":")[2] == reservation_id for key in ids)
                if run_id == ANNUAL_REPORT else reservation_id in ids)
        for stage, ids in reservation_stages(run_id).items()
    }


def compare_reservation_ids(
    run_id: str, from_stage: str, to_stage: str
) -> dict[str, int | list[str]]:
    """Find IDs missing from or added to the destination stage."""
    from_ids = _read_reservation_ids(run_id, from_stage)
    to_ids = _read_reservation_ids(run_id, to_stage)

    missing_ids = sorted(from_ids - to_ids)
    added_ids = sorted(to_ids - from_ids)

    return {
        "missing_count": len(missing_ids),
        "missing_ids": missing_ids,
        "added_count": len(added_ids),
        "added_ids": added_ids,
    }


def inspect_rejections(
    run_id: str, stage: str, reservation_ids: list[str] | None = None
) -> dict:
    """Find recorded rejection reasons for a run and stage."""
    requested_ids = None if reservation_ids is None else set(reservation_ids)
    result = {
        "file_available": True,
        "reasons": {},
        "ids_without_events": [],
    }

    ids_by_reason = {}
    found_ids = set()
    try:
        rows = _read_csv(
            DATA_DIR, REJECTIONS_FILE, (*RESERVATION_COLUMNS, "stage", "reason"), optional=True
        )
        for row in rows:
            row_run = row["run_id"]
            if row["stage"] != stage or not (row_run == run_id or (run_id == ANNUAL_REPORT and row_run in MONTH_REPORTS)):
                continue
            reservation_id = row["reservation_id"]
            if run_id == ANNUAL_REPORT:
                scoped_id = f"{row_run}:{reservation_id}"
                if requested_ids is None or reservation_id not in requested_ids:
                    reservation_id = scoped_id
            if requested_ids is not None and reservation_id not in requested_ids:
                continue

            reason = row["reason"]
            ids_by_reason.setdefault(reason, set()).add(reservation_id)
            found_ids.add(reservation_id)
    except FileNotFoundError:
        result["file_available"] = False
        return result

    for reason, ids in sorted(ids_by_reason.items()):
        result["reasons"][reason] = {
            "count": len(ids),
            "reservation_ids": sorted(ids),
        }
    if requested_ids is not None:
        result["ids_without_events"] = sorted(requested_ids - found_ids)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Count unique reservations by stage.")
    parser.add_argument("run_id")
    args = parser.parse_args()
    print(count_reservations(args.run_id))
