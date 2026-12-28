"""Answer managers' questions using the selected months' historical records."""

import re

from monthly_bookings import MONTHS
from reservation_answers import fa
from weekly_agent import choose_check

TOOLS = {
    "compare_completed_stays": "مقایسهٔ تعداد رزروهای تکمیل‌شده",
    "compare_cancellations": "مقایسهٔ تعداد و نرخ لغو رزرو",
    "compare_room_capacity": "مقایسهٔ ظرفیت کل، ظرفیت باقی‌مانده و تعمیرات",
    "summarize_months": "خلاصهٔ رزروهای تکمیل‌شده، لغوها و ظرفیت دو ماه",
}


def cancellation_rate(month):
    total = month.completed + month.cancelled
    return f"{fa(f'{month.cancelled / total:.1%}'.replace('.', '٫').replace('%', '٪'))}" if total else "نامشخص"


def monthly_question(question, months, first, second):
    normalized = question.translate(str.maketrans("يك", "یک"))
    mentions = {index for index, name in enumerate(MONTHS, 1)
                if re.search(rf"(?<!\w){name}(?!\w)", normalized)}
    if mentions - {first, second} or re.search(r"امسال|پارسال|\d{4}", normalized):
        return "برای بررسی یک دوره، ابتدا ماه‌های آن را از بالای صفحه انتخاب کنید. دادهٔ نمونه مربوط به سال ۲۰۲۵ است.", None, ""
    return performance_question(normalized, months[first], months[second],
                                MONTHS[first - 1], MONTHS[second - 1])


def performance_question(normalized, a, b, first_label, second_label):
    if re.search(r"درآمد|سود|مبلغ|قیمت|پیش.?بینی|نام مهمان", normalized):
        return "این گزارش تعداد رزروها و ظرفیت اتاق‌ها را دارد. دربارهٔ رزروهای تکمیل‌شده، لغوها یا ظرفیت بپرسید.", None, ""

    matches = {
        name for name, pattern in (
            ("compare_completed_stays", r"تکمیل|انجام.?شده|تعداد رزرو|رزرو.? (?:بیشتر|کمتر)|اقامت"),
            ("compare_cancellations", r"لغو|کنسل"),
            ("compare_room_capacity", r"ظرفیت|اتاق|تعمیر"),
        ) if re.search(pattern, normalized)
    }
    if not matches and not re.search(r"رزرو|مقایسه|تغییر|اختلاف|عملکرد|فرق|افت|بهتر", normalized):
        return "مثلاً بپرسید «کدام ماه رزرو بیشتری داشت؟» یا «چقدر ظرفیت خالی داشتیم؟»", None, ""
    expected = next(iter(matches)) if len(matches) == 1 else "summarize_months"
    allowed = {expected} if matches else set(TOOLS)
    tool, route = choose_check(normalized, TOOLS, expected, allowed)
    period = f"{first_label} و {second_label}"
    completed = f"در {period} به‌ترتیب {fa(a.completed)} و {fa(b.completed)} رزرو تکمیل شد."
    diff = b.completed - a.completed
    if diff:
        direction = "بیشتر" if diff > 0 else "کمتر"
        completed += f" دورهٔ دوم {fa(abs(diff))} رزرو {direction} داشت."
    cancelled = (f"در {period} به‌ترتیب {fa(a.cancelled)} و {fa(b.cancelled)} رزرو لغو شد. "
                 f"سهم لغو از مجموع رزروهای تکمیل‌شده و لغوشده {cancellation_rate(a)} و {cancellation_rate(b)} بود.")
    capacity = (f"در {period} ظرفیت کل به‌ترتیب {fa(a.total)} و {fa(b.total)} اتاق‌ـ‌شب بود. "
                f"ظرفیت باقی‌مانده {fa(a.remaining)} و {fa(b.remaining)} و ظرفیت مسدود برای تعمیرات {fa(a.blocked)} و {fa(b.blocked)} اتاق‌ـ‌شب بود.")
    if a.blocked or b.blocked:
        capacity += " برای سنجش اثر تعمیرات بر تعداد رزروها، به سابقهٔ درخواست‌های بدون اتاق نیاز داریم."
    answer = {
        "compare_completed_stays": completed,
        "compare_cancellations": cancelled,
        "compare_room_capacity": capacity,
        "summarize_months": " ".join((completed, cancelled, capacity)),
    }
    return answer[tool], TOOLS[tool], route
