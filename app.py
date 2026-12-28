import csv
import re
import subprocess
import sys
from datetime import timedelta
from html import escape
from io import StringIO
from pathlib import Path

import streamlit as st
from openai import APIConnectionError, APIStatusError

from agent import OLLAMA_MODEL, report_follow_up, run_agent
from count_reservations import ANNUAL_REPORT, REJECTIONS_FILE, STAGE_FILES, ReservationDataError, list_run_ids, reservation_stages
from local_ollama import OllamaSetupError, find_ollama, installed_models
from monthly_agent import monthly_question, performance_question
from monthly_bookings import AUDIT_MONTHS, MONTH_REPORTS, MONTHS, YEAR, load_hotel_days, load_months, month_ranges, summarize_days
from reservation_answers import STAGES, STAGE_HELP, audit_id_label, fa

if __name__ == "__main__" and not st.runtime.exists():
    app_path = Path(__file__).resolve()
    raise SystemExit(subprocess.call(
        [sys.executable, "-m", "streamlit", "run", str(app_path), "--server.address", "127.0.0.1"],
        cwd=app_path.parent,
    ))


RUN_GUIDE = {
    "A": "چند رزرو وارد فهرست اولیه نشده‌اند",
    "B": "چند رزرو پیش از گزارش رد شده‌اند",
    "C": "تعداد برابر است، شماره‌ها فرق دارند",
    "D": "همهٔ رزروها در گزارش مدیر هستند",
    "E": "رزروها در دو جای مسیر جا افتاده‌اند",
}
SHORTCUTS = (
    "آیا همهٔ رزروهای سایت به گزارش مدیر رسیده‌اند؟",
    "در هر فهرست چند رزرو هست؟",
    "برای کدام رزروها دلیل رد ثبت شده است؟",
    "کدام رزروهای سایت در فهرست اولیه جا افتادند؟",
    "کدام رزروهای فهرست اولیه به گزارش مدیر نرسیدند؟",
    "چه شماره‌هایی بین سایت و گزارش مدیر فرق دارند؟",
)


def run_label(run_id):
    if run_id == ANNUAL_REPORT:
        return f"کل سال {fa(YEAR)}"
    if run_id in MONTH_REPORTS:
        return f"گزارش کل {MONTHS[MONTH_REPORTS[run_id] - 1]} {fa(YEAR)}"
    title = RUN_GUIDE.get(run_id, "بررسی رزروها")
    return f"نمونهٔ آموزشی \u2066{run_id}\u2069 · {title}"


def inline(value):
    # Escape user/data text before adding markup. Isolate Latin codes within RTL prose.
    parts = re.split(r"([a-zA-Z][a-zA-Z0-9._/-]*|[0-9]+)", str(value))
    return "".join(f'<bdi dir="ltr">{escape(fa(s))}</bdi>' if i % 2 else escape(s)
                   for i, s in enumerate(parts))


def panel(html):
    st.html(f'<div class="hotel-ui" dir="rtl" lang="fa">{html}</div>')


def download_csv(label, filename, headers, rows, *, key):
    buffer = StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow(headers)
    for row in rows:
        # Keep text from imported files from being interpreted as an Excel formula.
        writer.writerow([
            "'" + value if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")) else value
            for value in row
        ])
    st.download_button(label, data=buffer.getvalue().encode("utf-8-sig"), file_name=filename,
                       mime="text/csv", key=key, on_click="ignore")


def sample_question(run_id, stages):
    if run_id == ANNUAL_REPORT:
        return f"در کل سال {fa(YEAR)} چند رزرو به گزارش مدیر نرسید؟"
    report_name = MONTHS[MONTH_REPORTS[run_id] - 1] if run_id in MONTH_REPORTS else run_id
    source, extracted, report = (stages[key] for key in STAGES)
    for ids, template in (
        (extracted - report, "چرا رزرو {} به گزارش نرسیده است؟"),
        (source - extracted, "رزرو {} در کدام مرحله جا افتاده است؟"),
        (report - source, "رزرو {} در کدام مرحله ثبت شده است؟"),
        (source & extracted & report, "رزرو {} در کدام مراحل ثبت شده است؟"),
    ):
        if ids:
            return f"در گزارش {report_name}، " + template.format(fa(min(ids)))
    return f"تعداد رزروها در گزارش {report_name} چقدر است؟"


def show_header():
    models = installed_models()
    if models is not None and OLLAMA_MODEL in models:
        status, css = "دستیار آماده است", "online"
    elif models is None and find_ollama():
        status, css = "دستیار با اولین پرسش آماده می‌شود", ""
    else:
        status, css = "بررسی مستقیم از روی فایل‌ها", ""
    panel(f"""
        <header class="masthead">
          <div class="mast-copy"><h1>بررسی گزارش رزرو هتل</h1>
          <p>ببینید از رزروهایی که در سایت ثبت شده‌اند، کدام‌ها به گزارش مدیر رسیده‌اند.</p></div>
          <span class="service {css}"><i></i>{status}</span>
        </header>""")


def show_counts(stages):
    cards = []
    for stage, label in STAGES.items():
        count = len(stages[stage])
        cards.append(f'<li class="metric"><h3>{label}</h3><p>{STAGE_HELP[stage]}</p>'
                     f'<div class="metric-count"><strong>{fa(count)}</strong> رزرو</div></li>')
    site, manager = stages["source"], stages["report"]
    missing, extra = len(site - manager), len(manager - site)
    findings = []
    if missing:
        findings.append(f"{fa(missing)} رزرو سایت در گزارش مدیر نیست")
    if extra:
        findings.append(f"{fa(extra)} رزرو در گزارش مدیر هست که در سایت ثبت نشده")
    verdict = " و ".join(findings) + "." if findings else "شمارهٔ رزروهای سایت و گزارش مدیر یکسان است."
    tone = "difference" if findings else "match"
    panel('<h2 class="section-title">مسیر رزرو از سایت تا مدیر</h2>'
          '<ol class="metrics" aria-label="سه مرحلهٔ تهیهٔ گزارش">' + "".join(cards) + '</ol>'
          f'<p class="at-a-glance {tone}"><strong>مقایسهٔ سایت و گزارش مدیر</strong><span>{verdict}</span></p>')


def queue_typed(key):
    st.session_state.queued = st.session_state[key]


def queue_question(prompt):
    st.session_state.queued = prompt


def queue_booking(key):
    number = st.session_state[key].strip()
    if not number.isdecimal():
        st.session_state.booking_error = key
        return
    st.session_state.booking_error = None
    queue_question(f"رزرو {number} در کدام فهرست‌ها ثبت شده است؟")


def question_buttons(questions):
    for column, question in zip(st.columns(len(questions)), questions):
        column.button(question, on_click=queue_question, args=(question,), width="stretch")


def last_report_comparison(entries):
    for _, result in reversed(entries):
        trace = result["tool_trace"]
        if any(step["tool"] == "compare_reservation_ids" and "error" not in step["result"]
               and step["arguments"]["from_stage"] == "extracted"
               and step["arguments"]["to_stage"] == "report" for step in trace):
            return trace
    return []


def submit(prompt, selected, runs):
    pending = st.session_state.get("clarify")
    question = prompt
    reply = re.fullmatch(r"(?:اجرا(?:ی)?\s+|گزارش\s+)?([\w-]+)[.؟!]?", prompt.strip())
    if pending and pending[0] == selected and reply:
        chosen = next((r for r in runs if r.casefold() == reply[1].casefold()), None)
        if chosen:
            # Clarification replaces any invalid/ambiguous report reference in the old question.
            original = re.sub(r"(?:اجرا(?:ی)?|گزارش|سناریو(?:ی)?)\s+[A-Za-z][A-Za-z0-9_-]*",
                              "گزارش", pending[1])
            for rid in runs:
                original = re.sub(rf"(?<![\w-]){re.escape(rid)}(?![\w-])", "", original, flags=re.I)
            for month_name in MONTHS:
                original = re.sub(rf"(?<!\w){month_name}(?!\w)", "", original)
            question = f"{original}\nاجرای {chosen}"
    with st.spinner("در حال بررسی فایل‌های رزرو…"):
        previous = last_report_comparison(st.session_state.history.get(selected, []))
        result = report_follow_up(question, selected, previous)
        if result is None:
            try:
                result = run_agent(question, backend="ollama", default_run_id=selected)
            except (OllamaSetupError, APIConnectionError, APIStatusError):
                result = run_agent(question, backend="offline", default_run_id=selected)
                result["offline"] = True
    target = result.get("run_id", selected)
    if target in RUN_GUIDE:
        st.session_state.show_training_reports = True
    st.session_state.overview_run = target
    st.session_state.clarify = (target, question) if result.get("needs_run_id") else None
    st.session_state.history.setdefault(target, []).append((prompt, result))


def evidence_rows(trace):
    reasons = {}
    events_available = None
    for step in trace:
        if step["tool"] == "inspect_rejections":
            events = step["result"]
            events_available = events.get("file_available", False)
            for reason, details in events.get("reasons", {}).items():
                for rid in details["reservation_ids"]:
                    reasons.setdefault(rid, []).append(reason)
    rows = []
    for step in trace:
        result, args = step["result"], step["arguments"]
        if "error" in result:
            continue
        if step["tool"] == "compare_reservation_ids":
            before, after = args["from_stage"], args["to_stage"]
            path = f"{STAGES[before]} تا {STAGES[after]}"
            for key, status in (("missing_ids", f"در {STAGES[after]} نیست"), ("added_ids", f"فقط در {STAGES[after]}")):
                for rid in result[key]:
                    reason = "علت مشخص نیست"
                    if (before, after, key) == ("extracted", "report", "missing_ids"):
                        reason = "، ".join(reasons.get(rid, [])) or (
                            "دلیلی ثبت نشده" if events_available else "دلیل در دسترس نیست")
                    rows.append((audit_id_label(rid), path, status, reason))
        elif step["tool"] == "locate_reservation":
            for stage, present in result.items():
                rid = args["reservation_id"]
                reason = "، ".join(reasons.get(rid, [])) if stage == "report" and not present else ""
                rows.append((fa(rid), STAGES[stage], "ثبت شده" if present else "وجود ندارد", reason or "—"))
        elif step["tool"] == "filter_report_evidence":
            rows.extend(
                (audit_id_label(rid), "فهرست اولیه تا گزارش مدیر", "در گزارش مدیر نیست",
                 "، ".join(reasons) or "دلیلی ثبت نشده")
                for rid, reasons in result["reservations"].items()
            )
    if not rows:
        rows.extend((audit_id_label(rid), "کنترل پیش از گزارش", "رد شده", "، ".join(values))
                    for rid, values in reasons.items())
    return rows


TOOL_LABELS = {
    "audit_reservation_run": "بررسی کامل گزارش",
    "count_reservations": "شمارش رزروها",
    "compare_reservation_ids": "مقایسهٔ شماره‌های رزرو",
    "inspect_rejections": "بررسی دلایل رد",
    "locate_reservation": "ردیابی یک شمارهٔ رزرو",
    "filter_report_evidence": "فیلتر شواهد پاسخ قبلی",
}


def show_tool_selection(label, route, detail=""):
    detail_html = f'<p class="tool-selection-detail">{inline(detail)}</p>' if detail else ""
    panel('<div class="tool-selection"><dl>'
          f'<div><dt>ابزار اجراشده</dt><dd>{inline(label)}</dd></div>'
          f'<div><dt>چه کسی ابزار را انتخاب کرد؟</dt><dd>{inline(route)}</dd></div>'
          f'</dl>{detail_html}</div>')


def show_report_tool_selection(trace, model_outcome=None):
    first = trace[0]
    tool = "audit_reservation_run" if first.get("initiated_by") == "audit_reservation_run" else first["tool"]
    selected_by = first.get("audit_selected_by", first.get("initiated_by"))
    route = {
        "model": "مدل محلی Qwen",
        "offline": "برنامه در حالت آفلاین",
        "fallback": "برنامه (انتخاب پشتیبان)",
        "follow_up": "برنامه (پیگیری پاسخ قبلی)",
    }.get(selected_by, "برنامه")
    explanation = {
        "offline": "مدل در دسترس نبود. ",
        "fallback": "بررسی مدل کامل نشد. برنامه از مسیر پشتیبان استفاده کرد. ",
    }.get(selected_by, "")
    completed = [step for step in trace if "error" not in step["result"]]
    comparisons = sum(step["tool"] == "compare_reservation_ids" for step in completed)
    if model_outcome == "finished":
        if len(trace) > 1:
            tool = "model_chain"
        detail = (f"مدل {fa(len(trace))} فراخوانی ابزار درخواست کرد. "
                  "نتیجهٔ هر درخواست به مدل برگشت و مدل پایان بررسی را انتخاب کرد.")
    elif tool == "audit_reservation_run":
        detail = f"{fa(comparisons)} مقایسه بین مراحل گزارش انجام شد."
        for step in completed:
            if step["tool"] == "inspect_rejections":
                if step["result"]["file_available"]:
                    count = len(step["arguments"]["reservation_ids"])
                    detail += f" سوابق رد برای {fa(count)} رزرو جاافتاده بررسی شد."
                else:
                    detail += " فایل سوابق رد در دسترس نبود."
                break
    elif tool == "count_reservations":
        detail = "شماره‌های یکتا در سایت، فهرست اولیه و گزارش مدیر شمرده شدند." if completed else ""
    elif tool == "filter_report_evidence":
        count = len(first["result"]["reservations"])
        detail = f"شواهد پاسخ قبلی فیلتر شد و {fa(count)} رزرو در نتیجه ماند."
    else:
        detail = ""
    if len(completed) < len(trace):
        detail += " بخشی از بررسی با خطا روبه‌رو شد."
    label = "بررسی چندمرحله‌ای گزارش" if tool == "model_chain" else TOOL_LABELS.get(tool, tool)
    show_tool_selection(label, route, (explanation + detail).strip())
    return tool


def show_tool_trace(trace, tool, model_turns=()):
    with st.expander("ایجنت چطور به این نتیجه رسید؟"):
        if tool == "audit_reservation_run":
            panel("<p>ابزار بررسی کامل گزارش دو مرز مسیر رزرو را جداگانه بررسی می‌کند و برای شماره‌هایی که پس از استخراج جا افتاده‌اند، سوابق رد را می‌خواند.</p>")
        lines = []
        for step in trace:
            tool, data, args = step["tool"], step["result"], step["arguments"] or {}
            source = ""
            details = []
            if "error" in data:
                description = f"بررسی کامل نشد. {data['error']}"
            elif tool == "compare_reservation_ids":
                from_stage, to_stage = args["from_stage"], args["to_stage"]
                before, after = STAGES[from_stage], STAGES[to_stage]
                source = f"{STAGE_FILES[from_stage]} و {STAGE_FILES[to_stage]}"
                description = (f"شماره‌هایی که در «{before}» بودند و در «{after}» پیدا نشدند، جاافتاده محسوب شدند. "
                               "شماره‌هایی که فقط در مرحلهٔ دوم دیده شدند، اضافه محسوب شدند.")
                details = [f"نتیجهٔ این مقایسه: {fa(data['missing_count'])} جاافتاده و {fa(data['added_count'])} اضافه."]
                for label, field in (("جاافتاده", "missing_ids"), ("اضافه", "added_ids")):
                    if data[field]:
                        numbers = "، ".join(audit_id_label(rid) for rid in data[field][:3])
                        details.append(f"نمونهٔ شماره‌های {label}: {numbers}.")
            elif tool == "inspect_rejections":
                source = REJECTIONS_FILE
                if data["file_available"]:
                    requested = args.get("reservation_ids")
                    description = (f"سوابق رد فقط برای {fa(len(requested))} شمارهٔ درخواستی و در همان گزارش تطبیق داده شد."
                                   if requested is not None else "همهٔ سوابق رد در این گزارش بررسی شدند.")
                    details = [f"{fa(reason['count'])} رزرو با دلیل «{label}»."
                               for label, reason in data["reasons"].items()]
                    if data["ids_without_events"]:
                        details.append(f"برای {fa(len(data['ids_without_events']))} شماره در این فایل دلیلی ثبت نشده بود.")
                    elif not details:
                        details.append("هیچ دلیل ردی در محدودهٔ این بررسی پیدا نشد.")
                else:
                    description = "فایل سوابق رد در دسترس نبود."
            elif tool == "locate_reservation":
                source = "، ".join(STAGE_FILES.values())
                description = f"شمارهٔ رزرو {fa(args['reservation_id'])} در هر سه مرحله جست‌وجو شد."
                details = [f"{STAGES[stage]}: {'پیدا شد' if present else 'پیدا نشد'}." for stage, present in data.items()]
            elif tool == "count_reservations":
                source = "، ".join(STAGE_FILES.values())
                description = "تعداد شماره‌های یکتا در هر سه مرحله شمرده شد."
                details = [f"{STAGES[stage]}: {fa(count)} رزرو." for stage, count in data.items()]
            elif tool == "filter_report_evidence":
                condition = "بدون دلیل ثبت‌شده" if args["missing_reason"] else "با دلیل ثبت‌شده"
                description = (f"از میان شماره‌هایی که طبق پاسخ قبلی از فهرست اولیه به گزارش مدیر نرسیدند، "
                               f"{fa(len(data['reservations']))} مورد {condition} انتخاب شد.")
                if data["reservations"]:
                    numbers = "، ".join(audit_id_label(rid) for rid in list(data["reservations"])[:3])
                    details.append(f"نمونهٔ شماره‌های نتیجه: {numbers}.")
            else:
                continue
            detail_html = "".join(f"<p>{inline(item)}</p>" for item in details)
            source_html = f'<p class="trace-source">{inline(source)}</p>' if source else ""
            turn = step.get("model_turn")
            decision = (f'<p class="trace-source">{inline(f"انتخاب Qwen در نوبت {fa(turn)}")}</p>'
                        if turn else "")
            lines.append(f"<li><code>{escape(tool)}</code>{decision}<p>{inline(description)}</p>{source_html}{detail_html}</li>")
        panel('<div class="agent-trace"><ol>' + "".join(lines) + "</ol></div>")
        with st.expander("جزئیات فنی ابزارها"):
            st.json({"model_turns": model_turns, "executed_tools": trace} if model_turns else trace, expanded=False)


def show_result(prompt, result, export_key):
    report = result.get("summary", {"title": result["answer"], "tone": "neutral", "facts": [], "action": ""})
    facts = "".join(f"<li>{inline(fact)}</li>" for fact in report["facts"])
    action = report["action"]
    action_html = (f'<div class="next-action"><strong>پیشنهاد پیگیری</strong><p>{inline(action)}</p></div>'
                   if action else "")
    panel(f'<article class="verdict {report["tone"]}"><p class="asked">پرسش شما · {inline(prompt)}</p>'
          f'<h3>{inline(report["title"])}</h3>' + (f"<ul>{facts}</ul>" if facts else "") + action_html + "</article>")
    trace = result["tool_trace"]
    if not trace:
        if result.get("offline"):
            st.caption("مدل محلی در دسترس نبود. می‌توانید یکی از پرسش‌های آماده را انتخاب کنید.")
        return
    tool = show_report_tool_selection(trace, result.get("model_outcome"))
    rows = evidence_rows(trace)
    if rows:
        with st.expander("دیدن شماره‌های رزرو و جزئیات"):
            headers = ("شمارهٔ رزرو", "مرحلهٔ بررسی", "وضعیت", "دلیل")
            body = "".join("<tr>" + "".join(f"<td>{inline(cell)}</td>" for cell in row) + "</tr>" for row in rows)
            panel('<div class="ledger" role="region" aria-label="جزئیات رزروها" tabindex="0">'
                  '<table><thead><tr>' + "".join(f'<th scope="col">{h}</th>' for h in headers)
                  + "</tr></thead><tbody>" + body + "</tbody></table></div>")
            download_csv("دانلود جزئیات رزروها (CSV)", f"reservation-details-{export_key}.csv",
                         headers, rows, key=f"download_details_{export_key}")
    show_tool_trace(trace, tool, result.get("model_turns", ()))


MONTH_PRESETS = {
    "دلخواه": (7, 8, ""),
    "اوج تابستان": (2, 8, "فوریه و اوت را مقایسه کنید و ببینید در ماه پرتردد چقدر ظرفیت خالی مانده است."),
    "افزایش لغو": (8, 9, "اوت و سپتامبر را کنار هم بگذارید و تعداد و نرخ لغو را بررسی کنید."),
    "اتاق‌های خارج از فروش": (10, 11, "اکتبر و نوامبر را مقایسه کنید و اثر تعمیرات را روی ظرفیت ببینید."),
    "بازگشت ظرفیت": (11, 12, "نوامبر و دسامبر را مقایسه کنید و ببینید بعد از پایان تعمیرات چقدر ظرفیت برگشته است."),
}


def apply_month_preset():
    choice = st.session_state.month_preset
    if choice != "دلخواه":
        st.session_state.month_first, st.session_state.month_second, _ = MONTH_PRESETS[choice]
        st.session_state.shared_week_month = st.session_state.month_second


def clear_month_preset():
    st.session_state.month_preset = "دلخواه"


def sync_week_month():
    clear_month_preset()
    st.session_state.shared_week_month = st.session_state.month_second


PERFORMANCE_METRICS = (
    ("رزرو تکمیل‌شده", "completed", "رزرو"),
    ("رزرو لغوشده", "cancelled", "رزرو"),
    ("ظرفیت باقی‌مانده", "remaining", "اتاق‌ـ‌شب"),
    ("ظرفیت کل", "total", "اتاق‌ـ‌شب"),
)


def show_monthly_analysis(months):
    with st.container(key="monthly"):
        panel(f'<h2 class="section-title">مقایسهٔ ماه‌به‌ماه هتل</h2>'
              f'<p>دادهٔ شبیه‌سازی‌شدهٔ یک هتل ۳۶ اتاقه در سال {fa(YEAR)} میلادی</p>')
        preset = st.selectbox("می‌خواهید چه چیزی را بررسی کنید؟", MONTH_PRESETS, key="month_preset",
                              on_change=apply_month_preset)
        if preset != "دلخواه":
            panel(f'<p class="month-note">{MONTH_PRESETS[preset][2]} هر دو ماه را می‌توانید تغییر دهید.</p>')
        first_column, second_column = st.columns(2)
        first = first_column.selectbox("ماه مبنا", list(months), index=6, key="month_first",
                                      format_func=lambda month: MONTHS[month - 1], on_change=clear_month_preset)
        second = second_column.selectbox("ماه مقایسه", list(months), index=7, key="month_second",
                                        format_func=lambda month: MONTHS[month - 1], on_change=sync_week_month)
        st.session_state.setdefault("shared_week_month", second)
        if first == second:
            st.info("برای دیدن اختلاف، دو ماه متفاوت انتخاب کنید.")
        else:
            a, b = months[first], months[second]
            cards = []
            comparison_rows = []
            for label, field, unit in PERFORMANCE_METRICS:
                before, after = getattr(a, field), getattr(b, field)
                diff = after - before
                comparison_rows.append((label, unit, before, after, diff))
                change = f"{fa(abs(diff))} {unit} " + ("بیشتر" if diff > 0 else "کمتر") if diff else "بدون تغییر"
                cards.append(f'<div class="weekly-stat"><h3>{label}</h3>'
                             f'<p>{MONTHS[first - 1]} <strong>{fa(before)}</strong></p>'
                             f'<p>{MONTHS[second - 1]} <strong>{fa(after)}</strong></p>'
                             f'<div class="month-delta">{change}</div></div>')
            panel('<div class="weekly-stats month-stats">' + "".join(cards) + "</div>")
            download_csv("دانلود مقایسهٔ دو ماه (CSV)", f"monthly-comparison-{YEAR}-{first:02}-{second:02}.csv",
                         ("شاخص", "واحد", f"{MONTHS[first - 1]} {YEAR}", f"{MONTHS[second - 1]} {YEAR}", "اختلاف"),
                         comparison_rows, key="download_monthly_comparison")
            with st.expander("ظرفیت باقی‌مانده چطور حساب می‌شود؟"):
                panel("<p>هر اتاق برای هر شب یک اتاق‌ـ‌شب است. ظرفیت کل برابر است با تعداد اتاق‌ها ضربدر تعداد شب‌های ماه. برای ظرفیت باقی‌مانده، شب‌های اشغال‌شده و شب‌های مسدود برای تعمیرات از ظرفیت کل کم می‌شوند.</p>"
                      "<p>در این گزارش تاریخی، ظرفیت باقی‌مانده یعنی ظرفیت قابل‌فروشی که در آن ماه استفاده نشده است. رزروهای تکمیل‌شده و لغوشده بر اساس ماه ورود برنامه‌ریزی‌شده شمرده می‌شوند. شب‌های اقامت در ماهی حساب می‌شوند که اتاق اشغال بوده است.</p>")

            panel('<h3 class="section-title">از دستیار دربارهٔ همین دو ماه بپرسید</h3>')
            prompts = ("کدام ماه رزرو بیشتری داشت؟", "در کدام ماه لغو بیشتر بود؟", "چقدر ظرفیت خالی داشتیم؟")
            requested = None
            for column, prompt in zip(st.columns(3), prompts):
                if column.button(prompt, key=f"monthly_{prompt}", width="stretch"):
                    requested = prompt
            typed = st.chat_input("سؤال خود را دربارهٔ این دو ماه بنویسید…", key="monthly_chat", max_chars=500)
            requested = typed or requested
            period = (first, second)
            if requested and requested.strip():
                with st.spinner("در حال بررسی داده‌های دو ماه…"):
                    answer, check, route = monthly_question(requested, months, first, second)
                st.session_state.monthly_answer = (period, requested, answer, check, route)
            saved = st.session_state.get("monthly_answer")
            if saved and saved[0] == period:
                _, asked, answer, check, route = saved
                panel(f'<article class="verdict weekly-answer"><p class="asked">{inline(asked)}</p>'
                      f'<h3>پاسخ دستیار</h3><p>{inline(answer)}</p></article>')
                if check:
                    show_tool_selection(check, route)
                    with st.expander("دستیار از چه داده‌ای استفاده کرد؟"):
                        panel("<p>منبع اعداد، ثبت روزانهٔ رزروها، اتاق‌های اشغال‌شده و ظرفیت مسدود برای تعمیرات است.</p>")

        panel('<h3 class="section-title">تعداد رزروها در ۱۲ ماه</h3>'
              '<p class="month-note">ارتفاع ستون‌ها تعداد رزرو را نشان می‌دهد. برای دیدن مقدار دقیق، روی ستون مکث کنید.</p>')
        series = ("تکمیل‌شده", "لغوشده")
        chart_rows = [
            {"ماه": MONTHS[month - 1], "وضعیت": label, "تعداد": getattr(value, field),
             "ماه انتخاب‌شده": month in (first, second)}
            for month, value in months.items()
            for label, field in zip(series, ("completed", "cancelled"))
        ]
        dark = st.session_state.get("dark_theme", False)
        chart_ink = "#e2edf0" if dark else "#173a42"
        chart_colors = ["#60d4be", "#f0ac70"] if dark else ["#147b72", "#bc6933"]
        legend = "".join(f'<span><i style="background:{color}"></i>{label}</span>'
                         for label, color in zip(series, chart_colors))
        panel(f'<div class="hotel-chart-legend" aria-label="راهنمای نمودار">{legend}</div>')
        st.vega_lite_chart(chart_rows, {
            "background": "transparent",
            "mark": {"type": "bar", "cornerRadiusEnd": 3},
            "height": 285,
            "encoding": {
                "x": {"field": "ماه", "type": "nominal", "sort": list(MONTHS), "title": None,
                      "axis": {"labelAngle": -50, "labelPadding": 10, "labelAlign": "right",
                               "labelBaseline": "middle", "labelOverlap": False}},
                "xOffset": {"field": "وضعیت", "sort": list(series)},
                "y": {"field": "تعداد", "type": "quantitative", "title": "تعداد رزرو",
                      "axis": {"labelPadding": 8, "titlePadding": 14}},
                "color": {"field": "وضعیت", "scale": {"domain": list(series), "range": chart_colors},
                          "legend": None},
                "opacity": {"condition": {"test": "datum['ماه انتخاب‌شده']", "value": 1}, "value": .62},
                "tooltip": [{"field": "ماه"}, {"field": "وضعیت"}, {"field": "تعداد", "type": "quantitative"}],
            },
            "config": {"font": "Vazirmatn",
                       "axis": {"labelColor": chart_ink, "titleColor": chart_ink,
                                "gridColor": "#304751" if dark else "#d6e2e1",
                                "labelFont": "Vazirmatn", "titleFont": "Vazirmatn"}},
        }, width="stretch", theme=None)
        download_csv("دانلود آمار ۱۲ ماه (CSV)", f"monthly-performance-{YEAR}.csv",
                     ("ماه", "نام ماه", *(f"{label} ({unit})" for label, _, unit in PERFORMANCE_METRICS)),
                     ((f"{YEAR}-{month:02}", MONTHS[month - 1],
                       *(getattr(value, field) for _, field, _ in PERFORMANCE_METRICS))
                      for month, value in months.items()), key="download_monthly_year")


def show_weekly_analysis(daily):
    with st.container(key="weekly"):
        panel('<h2 class="section-title">جزئیات هفتگی ماه</h2>'
              '<p>ماه مقایسهٔ نمای ماهانه اینجا باز می‌شود. می‌توانید ماه را از همین بخش هم عوض کنید.</p>')
        month = st.selectbox("ماه بررسی هفتگی", range(1, 13), key="shared_week_month",
                             format_func=lambda value: MONTHS[value - 1])
        periods = month_ranges(month)
        summaries = [summarize_days(daily, start, end) for start, end in periods]
        labels = [f"{fa(start.day)} تا {fa((end - timedelta(days=1)).day)} {MONTHS[month - 1]}"
                  for start, end in periods]
        headers = ("بازه", *(label for label, _, _ in PERFORMANCE_METRICS))
        rows = [f"<tr><th scope='row'>{label}</th><td>{fa(item.completed)}</td>"
                f"<td>{fa(item.cancelled)}</td><td>{fa(item.remaining)}</td><td>{fa(item.total)}</td></tr>"
                for label, item in zip(labels, summaries)]
        panel('<div class="ledger weekly-ledger" role="region" aria-label="آمار هفتگی" tabindex="0">'
              '<table><thead><tr>' + "".join(f'<th scope="col">{label}</th>' for label in headers)
              + '</tr></thead><tbody>' + "".join(rows) + '</tbody></table></div>'
              '<p class="month-note">ظرفیت بر حسب اتاق‌ـ‌شب است. بازهٔ آخر ماه ممکن است کمتر از هفت روز باشد.</p>')
        download_csv("دانلود جدول هفتگی (CSV)", f"weekly-performance-{YEAR}-{month:02}.csv",
                     ("شروع بازه", "پایان بازه", *(f"{label} ({unit})" for label, _, unit in PERFORMANCE_METRICS)),
                     ((start.isoformat(), (end - timedelta(days=1)).isoformat(),
                       *(getattr(value, field) for _, field, _ in PERFORMANCE_METRICS))
                      for (start, end), value in zip(periods, summaries)), key="download_weekly")
        runs = [run for run, audit_month in AUDIT_MONTHS.items() if audit_month == month]
        if runs:
            panel(f'<p class="month-note">نمونه‌های بررسی گزارش برای رزروهای همین ماه: {inline("، ".join(runs))}.</p>')
        panel('<h3 class="section-title">از دستیار دربارهٔ دو هفته بپرسید</h3>')
        first_col, second_col = st.columns(2)
        first = first_col.selectbox("بازهٔ مبنا", range(4), index=0, key="shared_week_first", format_func=labels.__getitem__)
        second = second_col.selectbox("بازهٔ مقایسه", range(4), index=1, key="shared_week_second", format_func=labels.__getitem__)
        if first == second:
            st.info("دو بازهٔ متفاوت انتخاب کنید.")
            return
        asked = st.chat_input("مثلاً بپرسید کدام هفته لغو بیشتری داشت؟", key="shared_week_chat", max_chars=500)
        pair = (month, first, second)
        if asked and asked.strip():
            with st.spinner("در حال بررسی دو هفته…"):
                answer, check, route = performance_question(
                    asked.strip(), summaries[first], summaries[second], labels[first], labels[second])
            st.session_state.shared_week_answer = (pair, asked, answer, check, route)
        saved = st.session_state.get("shared_week_answer")
        if saved and saved[0] == pair:
            _, question, answer, check, route = saved
            panel(f'<article class="verdict weekly-answer"><p class="asked">{inline(question)}</p>'
                  f'<h3>پاسخ دستیار</h3><p>{inline(answer)}</p></article>')
            if check:
                show_tool_selection(check, route)
                with st.expander("دستیار از چه داده‌ای استفاده کرد؟"):
                    panel("<p>رزروها بر اساس تاریخ ورود شمارش می‌شوند. ظرفیت از جمع اتاق‌ـ‌شب‌های روزهای هر بازه به‌دست می‌آید.</p>")


def show_report_analysis():
    try:
        runs = list_run_ids()
    except ReservationDataError as error:
        st.error(str(error))
        return
    if not runs:
        st.info("هیچ گزارشی در فهرست سامانه پیدا نشد.")
        return

    st.session_state.setdefault("history", {})
    if st.session_state.get("overview_run") not in runs:
        st.session_state.overview_run = "M09" if "M09" in runs else runs[0]

    if queued := st.session_state.pop("queued", None):
        submit(queued, st.session_state.overview_run, runs)

    show_header()
    with st.container(key="overview"):
        monthly_runs = [run for run in runs if run in MONTH_REPORTS or run == ANNUAL_REPORT]
        options = monthly_runs
        if monthly_runs:
            with st.expander("نمونه‌های آموزشی A تا E"):
                st.caption("این تمرین‌های ۱۲۰ رزروی برای نمایش خطاهای مشخص و آزمودن پاسخ دستیار هستند. نمونهٔ D حالت سالم را نشان می‌دهد.")
                if st.checkbox("نمایش نمونه‌ها در فهرست گزارش", key="show_training_reports"):
                    options = monthly_runs + [run for run in runs if run not in monthly_runs]
        else:
            options = runs
        if st.session_state.overview_run not in options:
            st.session_state.overview_run = "M09" if "M09" in options else options[0]
        run_id = st.selectbox("ماه یا کل سال", options, format_func=run_label, key="overview_run")
        report_name = (MONTHS[MONTH_REPORTS[run_id] - 1] if run_id in MONTH_REPORTS
                       else run_label(run_id) if run_id == ANNUAL_REPORT else run_id)
        if run_id == ANNUAL_REPORT:
            panel('<p class="month-note">تعداد هر مرحله، جمع تعداد همان مرحله در ۱۲ ماه است.</p>')
        if run_id in MONTH_REPORTS:
            panel('<p class="month-note">مبنای مقایسه همهٔ رزروهای تکمیل‌شده با تاریخ ورود در این ماه است. همین تعداد در نمای عملکرد ماهانه دیده می‌شود.</p>')
        if run_id in AUDIT_MONTHS:
            month_name = MONTHS[AUDIT_MONTHS[run_id] - 1]
            panel(f'<p class="month-note">این نمونه، بخشی از رزروهای {month_name} {fa(YEAR)} همین هتل است. نمای عملکرد آمار کل ماه را نشان می‌دهد.</p>')
        example = f"تعداد رزروها در گزارش {run_id} چقدر است؟"
        try:
            stages = reservation_stages(run_id)
        except ReservationDataError as error:
            st.warning(str(error))
        else:
            show_counts(stages)
            download_csv("دانلود شمارش مراحل (CSV)", f"reservation-counts-{run_id}.csv",
                         ("گزارش", "مرحله", "تعداد رزرو"),
                         ((run_label(run_id), STAGES[stage], len(ids)) for stage, ids in stages.items()),
                         key="download_report_counts")
            example = sample_question(run_id, stages)

    entries = st.session_state.history.get(run_id, [])
    if entries:
        with st.container(key="results"):
            panel('<h2 class="section-title">نتیجهٔ بررسی</h2>')
            show_result(*entries[-1], export_key=f"{run_id}-{len(entries)}")
            if len(entries) > 1:
                with st.expander(f"پرسش‌های قبلی این گزارش ({fa(len(entries) - 1)})"):
                    for index, (prompt, result) in reversed(list(enumerate(entries[:-1], 1))):
                        show_result(prompt, result, export_key=f"{run_id}-{index}")

    with st.container(key="questions"):
        panel('<h2 class="section-title">چه چیزی را می‌خواهید بدانید؟</h2>')
        question_buttons(SHORTCUTS[:3])
        with st.expander("۳ سؤال دیگر برای پیدا کردن شماره‌های جاافتاده یا اضافه"):
            question_buttons(SHORTCUTS[3:])
        with st.expander("یک شمارهٔ رزرو دارم"):
            number_key = f"booking_{run_id}"
            with st.form(f"track_{run_id}"):
                st.text_input("شمارهٔ رزرو", key=number_key, placeholder="شماره را با رقم فارسی یا انگلیسی بنویسید")
                st.form_submit_button("پیدا کردن رزرو", on_click=queue_booking, args=(number_key,))
            if st.session_state.get("booking_error") == number_key:
                st.warning("یک شمارهٔ رزرو وارد کنید. فقط رقم فارسی یا انگلیسی بنویسید.")
        panel(f'<p class="example">نمونهٔ سؤال آزاد <span>{inline(example)}</span></p>')
        key = f"prompt_{run_id}"
        st.chat_input(f"سؤال خود را دربارهٔ گزارش \u2066{report_name}\u2069 بنویسید…",
                      key=key, on_submit=queue_typed, args=(key,))
        if last_report_comparison(entries):
            follow_up = "فقط موارد بدون دلیل ثبت‌شده را نشان بده"
            st.button("پیگیری نتیجه · فقط رزروهای بدون دلیل", on_click=queue_question,
                      args=(follow_up,), key="follow_up_without_reason")


def toggle_theme():
    st.session_state.dark_theme = not st.session_state.get("dark_theme", False)


st.set_page_config(page_title="بررسی رزرو هتل", page_icon=":material/hotel:", layout="wide")
st.html(Path(__file__).resolve().parent / "static" / "dashboard.css")
with st.container(key="appearance"):
    dark_theme = st.session_state.get("dark_theme", False)
    if dark_theme:
        st.html('<span id="hotel-dark-theme" hidden></span>')
    st.button(":material/light_mode:" if dark_theme else ":material/dark_mode:",
              help="رفتن به حالت روشن" if dark_theme else "رفتن به حالت تاریک",
              key="theme_switch", on_click=toggle_theme)
reports_tab, performance_tab = st.tabs(["رزروهای جاافتاده در گزارش", "عملکرد رزروها"])
with reports_tab:
    show_report_analysis()
with performance_tab:
    try:
        hotel_days = load_hotel_days()
    except (OSError, ValueError, TypeError, csv.Error) as error:
        st.error("دادهٔ هتل در دسترس نیست یا همهٔ روزهای سال را پوشش نمی‌دهد.")
        with st.expander("جزئیات خطا"):
            st.text(str(error))
    else:
        monthly_tab, weekly_tab = st.tabs(["ماهانه", "هفتگی"], default="ماهانه")
        with monthly_tab:
            show_monthly_analysis(load_months(daily=hotel_days))
        with weekly_tab:
            show_weekly_analysis(hotel_days)

