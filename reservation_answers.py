"""Write the manager's summary from the values returned by the reservation tools."""

from monthly_bookings import MONTH_REPORTS, MONTHS

STAGES = {"source": "سایت رزرو", "extracted": "فهرست اولیه", "report": "گزارش مدیر"}
STAGE_HELP = {
    "source": "رزروهایی که در سایت هتل ثبت شده‌اند.",
    "extracted": "فهرستی که از روی سایت برای ساخت گزارش تهیه می‌شود.",
    "report": "رزروهایی که مدیر در گزارش خود می‌بیند.",
}
PERSIAN_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def fa(value):
    return str(value).translate(PERSIAN_DIGITS)


def audit_id_label(identifier):
    month, separator, number = str(identifier).partition(":")
    if separator and month in MONTH_REPORTS:
        return f"{fa(number)} ({MONTHS[MONTH_REPORTS[month] - 1]})"
    return fa(identifier)


def response(run_id, trace, title, facts=(), action="", tone="neutral"):
    summary = {"title": title, "facts": list(facts), "action": action, "tone": tone}
    lines = [title, *facts]
    if action:
        lines.append(action)
    return {
        "run_id": run_id, "tool_trace": trace, "summary": summary,
        "answer": "\n\n".join(lines),
    }


def reason_facts(events):
    if not events or "error" in events or not events["file_available"]:
        return ["فهرست دلایل رد در دسترس نیست."], ["فهرست خطاهای همین گزارش را بررسی کنید."]
    facts = [
        f"برای {fa(details['count'])} رزرو این دلیل ثبت شده است: «{reason}»."
        for reason, details in events["reasons"].items()
    ]
    actions = []
    if any("تاریخ ورود" in reason and "خالی است" in reason for reason in events["reasons"]):
        actions.append("تاریخ ورود رزروهای ردشده را پیش از تهیهٔ دوبارهٔ گزارش بررسی کنید.")
    if any("نوع اتاق" in reason or "کانال فروش" in reason for reason in events["reasons"]):
        actions.append("تعریف نوع اتاق و کانال فروش را در تنظیمات گزارش بررسی کنید.")
    if any("وضعیت رزرو" in reason or "تاریخ خروج" in reason for reason in events["reasons"]):
        actions.append("وضعیت رزرو و ترتیب تاریخ‌های ورود و خروج را در فایل ارسالی بررسی کنید.")
    if events["ids_without_events"]:
        count = fa(len(events["ids_without_events"]))
        facts.append(f"برای {count} رزرو که در فهرست اولیه بودند و به گزارش مدیر نرسیدند، دلیلی ثبت نشده است.")
        actions.append("برای رزروهای بدون دلیل، سوابق تهیهٔ گزارش را بررسی کنید.")
    return facts, actions


def comparison_text(before, after, comparison):
    missing, added = comparison["missing_count"], comparison["added_count"]
    parts = []
    if missing:
        parts.append(f"{fa(missing)} رزرو از {STAGES[before]} به {STAGES[after]} نرسید")
    if added:
        parts.append(f"{fa(added)} رزرو در {STAGES[after]} وجود دارد که در {STAGES[before]} نبود")
    if not parts:
        return f"رزروهای {STAGES[before]} و {STAGES[after]} یکسان‌اند."
    return ". ".join(parts) + "."


def audit_summary(run_id, trace, upstream, downstream, events):
    facts, actions = [], []
    if "error" in upstream or "error" in downstream:
        for before, after, result in (("source", "extracted", upstream), ("extracted", "report", downstream)):
            if "error" not in result:
                facts.append(comparison_text(before, after, result))
        return response(run_id, trace, "بررسی مسیر رزروها کامل نشد", facts,
                        "دسترسی به فایل‌های رزرو را بررسی کنید و دوباره سؤال بپرسید.", "warning")

    stages_match = all(not (r["missing_ids"] or r["added_ids"]) for r in (upstream, downstream))
    if stages_match:
        return response(run_id, trace, "همهٔ رزروهای سایت به گزارش مدیر رسیدند",
                        ["شمارهٔ تک‌تک رزروها در هر سه مرحله یکسان است."], tone="good")

    # A reservation can disappear in extraction and reappear in the final report.
    lost_first, extra_first = set(upstream["missing_ids"]), set(upstream["added_ids"])
    lost_last, extra_last = set(downstream["missing_ids"]), set(downstream["added_ids"])
    missing = (lost_first - extra_last) | (lost_last - extra_first)
    added = (extra_first - lost_last) | (extra_last - lost_first)
    if missing and added:
        title = f"{fa(len(missing))} رزرو جا افتاده و {fa(len(added))} رزرو اضافه در گزارش دیده می‌شود"
    elif missing:
        title = f"{fa(len(missing))} رزروِ سایت به گزارش مدیر نرسید"
    elif added:
        title = f"{fa(len(added))} رزرو در گزارش مدیر سابقه‌ای در سایت ندارد"
    else:
        title = "رزروهای سایت و گزارش مدیر یکسان‌اند. اختلاف در فهرست اولیه است"
    if lost_first or extra_first:
        facts.append(comparison_text("source", "extracted", upstream))
        actions.append("بررسی کنید فهرست اولیه چطور از روی رزروهای سایت تهیه شده است.")
        if lost_first:
            facts[-1] += " علت این جاافتادگی مشخص نیست."
    if len(missing) == len(added) == 1 and not (lost_first or extra_first):
        facts.append(f"شمارهٔ {audit_id_label(next(iter(missing)))} در گزارش نیست و شمارهٔ {audit_id_label(next(iter(added)))} فقط در گزارش دیده می‌شود.")
    elif lost_last or extra_last:
        facts.append(comparison_text("extracted", "report", downstream))
    if lost_last:
        reasons, next_steps = reason_facts(events)
        facts.extend(reasons)
        actions.extend(next_steps)
    if extra_last:
        actions.append("منبع رزروهای اضافه در گزارش را پیگیری کنید.")
    return response(run_id, trace, title, facts, " ".join(actions), "warning")


def reservation_summary(run_id, trace, reservation_id, presence, events):
    subject = f"رزرو {fa(reservation_id)}"
    if "error" in presence:
        return response(run_id, trace, f"ردیابی {subject} کامل نشد",
                        action="دسترسی به فایل‌های رزرو را بررسی کنید.", tone="warning")
    path = [STAGES[stage] for stage, found in presence.items() if found]
    facts = ["محل ثبت: " + "، ".join(path) + "."] if path else []
    action = ""
    if all(presence.values()):
        return response(run_id, trace, f"{subject} در هر سه مرحله ثبت شده است", tone="good")
    if not path:
        return response(run_id, trace, f"{subject} در این نمونه پیدا نشد",
                        ["این شماره در هیچ‌یک از سه فهرست وجود ندارد."], "شمارهٔ رزرو و نمونهٔ انتخاب‌شده را بررسی کنید.")
    if not presence["source"]:
        title = f"{subject} در سایت رزرو سابقه ندارد"
        action = "بررسی کنید این شماره از کجا وارد فهرست رزروها شده است."
    elif not presence["extracted"]:
        title = f"{subject} در فهرست اولیه جا افتاده است"
        action = "برای یافتن علت، بررسی کنید فهرست اولیه چطور از روی سایت تهیه شده است."
    else:
        title = f"{subject} به گزارش مدیر نرسیده است"
    if presence["extracted"] and not presence["report"]:
        if events and events.get("file_available") and events["reasons"]:
            facts.extend(f"دلیل ثبت‌شده: «{reason}»." for reason in events["reasons"])
            if any("تاریخ ورود" in reason and "خالی است" in reason for reason in events["reasons"]):
                action = "تاریخ ورود این رزرو را پیش از تهیهٔ دوبارهٔ گزارش بررسی کنید."
        else:
            reasons, next_steps = reason_facts(events)
            facts.extend(reasons)
            action = " ".join(next_steps)
    return response(run_id, trace, title, facts, action, "warning")

