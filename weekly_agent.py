"""Select the evidence for a weekly question and explain the verified result."""

import re

from openai import APIError, DefaultHttpxClient, OpenAI

from agent import OLLAMA_MODEL, OLLAMA_URL
from local_ollama import OllamaSetupError, ensure_local_model
from reservation_answers import fa


CHECKS = {
    "explain_active_change": "بررسی تغییر رزروهای فعال و عوامل آن",
    "check_cancellations": "بررسی تعداد لغوها و اثر آن بر رزروهای فعال",
    "check_capacity": "بررسی ظرفیت فروش و سوابق تعمیرات",
}


def weekly_question(question, baseline, comparison):
    question = question.strip().translate(str.maketrans("يك", "یک"))
    if re.search(r"درآمد|قیمت|مبلغ|سود|رقیب|پیش.?بینی|\d+[/-]\d+", question):
        return "داده‌های این بخش تعداد رزروها، لغوها و ظرفیت دو هفتهٔ انتخاب‌شده را پوشش می‌دهد.", None, ""
    if not re.search(r"رزرو|لغو|کنسل|ظرفیت|تعمیر|اتاق|افت|کاهش|تغییر|هفته|فروش", question):
        return "دربارهٔ تغییر رزروهای فعال، تعداد لغوها یا ظرفیت اتاق‌ها بپرسید.", None, ""

    cancellations = re.search(r"لغو|کنسل", question)
    capacity = re.search(r"ظرفیت|تعمیر|اتاق", question)
    expected = "explain_active_change"
    if cancellations and not capacity:
        expected = "check_cancellations"
    elif capacity and not cancellations:
        expected = "check_capacity"
    allowed = {expected} if capacity or cancellations else set(CHECKS)
    if re.search(r"رزروهای فعال|تعداد تأیید|چرا.*افت", question) and not (capacity or cancellations):
        allowed = {expected}
    check, route = choose_check(question, CHECKS, expected, allowed)
    verified = {
        "explain_active_change": active_evidence,
        "check_cancellations": cancellation_evidence,
        "check_capacity": capacity_evidence,
    }
    return verified[check](baseline, comparison), CHECKS[check], route


def choose_check(question, checks, expected, allowed):
    check, route = expected, "بررسی مستقیم برنامه"
    try:
        ensure_local_model(OLLAMA_MODEL)
        with OpenAI(base_url=OLLAMA_URL, api_key="ollama", timeout=12, max_retries=0,
                    http_client=DefaultHttpxClient(trust_env=False)) as client:
            result = client.responses.create(
                model=OLLAMA_MODEL,
                input=[{"role": "system", "content": "برای سؤال کاربر دقیقاً یک ابزار بررسی هتل را انتخاب کن."},
                       {"role": "user", "content": question}],
                tools=[{"type": "function", "name": name, "description": desc,
                        "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}
                       for name, desc in checks.items()],
                temperature=0, extra_body={"think": False},
            )
        choice = next((call.name for call in result.output if call.type == "function_call" and call.name in allowed), None)
        if choice:
            check = choice
            route = "ابزار انتخاب‌شده توسط مدل محلی"
    except (OllamaSetupError, APIError):
        route = "بررسی مستقیم برنامه در نبود پاسخ مدل"

    return check, route


def cancellation_evidence(before, after):
    difference = before.cancelled - after.cancelled
    if difference < 0:
        detail = f"افزایش لغوها تعداد رزروهای فعال هفتهٔ دوم را {fa(-difference)} مورد کاهش داد."
    elif difference > 0:
        detail = f"کاهش لغوها به تعداد رزروهای فعال هفتهٔ دوم {fa(difference)} مورد اضافه کرد."
    else:
        detail = "تعداد لغوها در هر دو هفته برابر است."
    return f"لغوها از {fa(before.cancelled)} به {fa(after.cancelled)} رسیدند. {detail}"


def capacity_evidence(before, after):
    text = (f"ظرفیت قابل‌فروش از {fa(before.sellable_room_nights)} به "
            f"{fa(after.sellable_room_nights)} اتاق‌ـ‌شب رسید.")
    if before.maintenance_room_nights is None or after.maintenance_room_nights is None:
        return text + " سوابق تعمیرات در دسترس نیست."
    return (text + f" اتاق‌ـ‌شب‌های مسدود برای تعمیرات از {fa(before.maintenance_room_nights)} "
            f"به {fa(after.maintenance_room_nights)} رسید. برای سنجش اثر تعمیرات بر رزروها، سابقهٔ درخواست‌های بدون اتاق لازم است.")


def active_evidence(before, after):
    confirmed_change = after.confirmed - before.confirmed
    change_note = ""
    if confirmed_change > 0:
        change_note = f"افزایش تأییدها {fa(confirmed_change)} مورد به تعداد رزروهای فعال اضافه کرد. "
    elif confirmed_change < 0:
        change_note = f"کاهش تأییدها {fa(-confirmed_change)} مورد از تعداد رزروهای فعال کم کرد. "
    return (f"رزروهای فعال از {fa(before.active)} به {fa(after.active)} رسیدند. "
            f"تعداد تأییدها از {fa(before.confirmed)} به {fa(after.confirmed)} رسید. "
            + change_note + cancellation_evidence(before, after) + " " + capacity_evidence(before, after))
