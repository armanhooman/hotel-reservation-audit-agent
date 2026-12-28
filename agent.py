import csv
import json
import os
import re
from unicodedata import decimal

from count_reservations import (
    ANNUAL_REPORT,
    DATA_DIR,
    STAGE_FILES,
    ReservationDataError,
    compare_reservation_ids,
    count_reservations,
    inspect_rejections,
    list_run_ids,
    locate_reservation,
)
from local_ollama import LOCAL_URL, ensure_local_model
from monthly_bookings import MONTH_REPORTS, MONTHS
from reservation_answers import STAGES, STAGE_HELP, audit_id_label, audit_summary, comparison_text, fa, reason_facts, reservation_summary, response


MAX_TOOL_CALLS = 6
OLLAMA_MODEL = "qwen3:4b-instruct"
OLLAMA_URL = f"{LOCAL_URL}/v1/"
SYSTEM_PROMPT = """You are the tool-using assistant for a hotel reservation report. The user writes Persian.
Stages: site (سایت، سامانه) = source; initial list (فهرست اولیه، استخراج) = extracted;
manager report (گزارش مدیر، گزارش نهایی) = report.

Choose a workflow based on the question:
* Site versus report, whether the report is correct, or where reservations went missing:
  begin with compare_reservation_ids from source to extracted. Then call it from extracted to report.
  BOTH comparisons are required before finishing an end-to-end investigation, even if counts are equal.
* If the question is limited to one pair of stages, compare only that pair.
* Totals only: count_reservations. Rejection log only: inspect_rejections with scope="all".

After you receive an extracted-to-report result, read missing_count. If positive, request
inspect_rejections(scope="missing_from_report"). If zero, skip it. The scope requires a previous
comparison result, so do not call it in the same turn as that comparison.

Check which steps are still missing after each result. Do not repeat successful calls.
Once done, output only DONE. The app writes the answer from the tool results.
For unrelated questions, output only OUT_OF_SCOPE."""


TOOL_FUNCTIONS = {
    "count_reservations": count_reservations,
    "compare_reservation_ids": compare_reservation_ids,
    "inspect_rejections": inspect_rejections,
}

STAGE = {"type": "string", "enum": list(STAGE_FILES)}
TOOL_INPUTS = {
    "count_reservations": ("Count unique reservations when the user asks only for totals.", {}),
    "compare_reservation_ids": (
        "Find reservation IDs missing from or added to the destination stage.",
        {"from_stage": STAGE, "to_stage": STAGE},
    ),
    "inspect_rejections": (
        "Read documented rejection reasons for this run. Use null for all events.",
        {
            "stage": {"type": "string", "enum": ["validation"]},
            "reservation_ids": {"type": ["array", "null"], "items": {"type": "string"}},
        },
    ),
}

REJECTION_SCOPE = {"type": "string", "enum": ["missing_from_report", "all"]}
UPSTREAM = ("source", "extracted")
DOWNSTREAM = ("extracted", "report")


def _tool_definitions(run_ids):
    tools = []
    for name, (description, extra_fields) in TOOL_INPUTS.items():
        if name == "inspect_rejections":
            description = ("Read recorded rejection reasons. Scope missing_from_report uses the missing IDs "
                           "from a previous extracted-to-report comparison. Scope all reads all rejection records.")
            extra_fields = {"scope": REJECTION_SCOPE}
        properties = {"run_id": {"type": "string", "enum": run_ids}, **extra_fields}
        tools.append({
            "type": "function",
            "name": name,
            "description": description,
            "strict": True,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": list(properties),
                "additionalProperties": False,
            },
        })
    return tools


def _execute_tool(name, arguments, run_ids):
    if name not in TOOL_FUNCTIONS:
        return {"error": "Unknown tool."}

    fields = TOOL_INPUTS[name][1]
    if not isinstance(arguments, dict) or arguments.keys() != {"run_id", *fields}:
        return {"error": "Tool arguments do not match the expected fields."}
    if arguments["run_id"] not in run_ids:
        return {"error": "Unknown run ID.", "available_run_ids": run_ids}

    for field, schema in fields.items():
        value = arguments[field]
        if "enum" in schema and value not in schema["enum"]:
            return {"error": f"Invalid {field}.", "allowed_values": schema["enum"]}
        if field == "reservation_ids" and value is not None:
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                return {"error": "reservation_ids must be a list of strings or null."}

    if name == "compare_reservation_ids" and arguments["from_stage"] == arguments["to_stage"]:
        return {"error": "Choose two different stages."}

    try:
        return TOOL_FUNCTIONS[name](**arguments)
    except ReservationDataError as error:
        return {"error": str(error)}
    except (OSError, UnicodeError, csv.Error, KeyError) as error:
        return {"error": f"Could not read the data ({type(error).__name__})."}


def _fallback_audit(run_id, trace, initiated_by):
    def check(name, **arguments):
        arguments = {"run_id": run_id, **arguments}
        result = _execute_tool(name, arguments, [run_id])
        trace.append({"tool": name, "arguments": arguments, "result": result,
                      "initiated_by": "audit_reservation_run", "audit_selected_by": initiated_by})
        return result

    upstream = check("compare_reservation_ids", from_stage="source", to_stage="extracted")
    downstream = check("compare_reservation_ids", from_stage="extracted", to_stage="report")
    events = None
    if downstream.get("missing_ids"):
        events = check("inspect_rejections", stage="validation", reservation_ids=downstream["missing_ids"])
    return audit_summary(run_id, trace, upstream, downstream, events)


def _track_reservation(run_id, reservation_id, asks_rejection):
    try:
        presence = locate_reservation(run_id, reservation_id)
    except ReservationDataError as error:
        presence = {"error": str(error)}
    trace = [{"tool": "locate_reservation", "arguments": {"run_id": run_id, "reservation_id": reservation_id},
              "result": presence, "initiated_by": "agent"}]
    events = None
    downstream_loss = presence.get("extracted") and not presence["report"]
    if downstream_loss or asks_rejection:
        arguments = {"run_id": run_id, "stage": "validation", "reservation_ids": [reservation_id]}
        events = _execute_tool("inspect_rejections", arguments, [run_id])
        trace.append({"tool": "inspect_rejections", "arguments": arguments, "result": events, "initiated_by": "agent"})
    result = reservation_summary(run_id, trace, reservation_id, presence, events)
    if asks_rejection and not downstream_loss:
        summary = result["summary"]
        if not events.get("file_available"):
            note = "فهرست دلایل رد در دسترس نیست."
        elif events["reasons"]:
            note = "دلیل ثبت‌شده برای رد این رزرو: " + "، ".join(events["reasons"]) + "."
        else:
            note = "برای این شمارهٔ رزرو هیچ مورد ردی ثبت نشده است."
        return response(run_id, trace, summary["title"], [*summary["facts"], note], summary["action"], summary["tone"])
    return result


def report_follow_up(question, run_id, previous_trace):
    """Filter the previous comparison of extraction with the manager's report."""
    normalized = question.strip().translate(str.maketrans("يك‌", "یک "))
    if not re.match(r"^(?:لطفاً\s+)?(?:فقط|تنها|از بین اینها|از بین این ها)", normalized):
        return None
    unknown = re.search(r"بدون\s+(?:دلیل|علت)|دلیل\s+(?:ثبت نشده|ندار)|علت\s+(?:نامشخص|مشخص نیست)", normalized)
    documented = re.search(r"دلیل\s+(?:دار|ثبت شده)|علت\s+(?:معلوم|ثبت شده)", normalized)
    if not (unknown or documented):
        return None
    if any(re.search(rf"(?<!\w){month}(?!\w)", normalized) for month in MONTHS) or re.search(
        r"\b(?:M\d{2}|Y\d{4})\b|(?:گزارش|اجرای?)\s+[A-E]\b|کل سال|سالانه", normalized, re.I
    ):
        return None

    comparison = None
    rejections = None
    for step in previous_trace:
        args, data = step.get("arguments") or {}, step["result"]
        if args.get("run_id") != run_id or "error" in data:
            continue
        if step["tool"] == "compare_reservation_ids" and (
            args.get("from_stage"), args.get("to_stage")
        ) == ("extracted", "report"):
            comparison = data
        elif step["tool"] == "inspect_rejections":
            rejections = (args, data)
    if comparison is None:
        return response(run_id, [], "اول گزارش را بررسی کنید",
                        ["مثلاً بپرسید «چرا رزروها به گزارش نرسیدند؟» و بعد نتیجه را فیلتر کنید."])
    missing = set(comparison["missing_ids"])
    reasons_by_id = {}
    if missing:
        if rejections is None or not rejections[1]["file_available"]:
            return response(run_id, [], "سوابق رد برای این نتیجه در دسترس نیست",
                            ["برای تشخیص موارد بدون دلیل، فایل سوابق رد لازم است."])
        args, data = rejections
        checked_ids = args.get("reservation_ids")
        if checked_ids is not None and not missing.issubset(checked_ids):
            return response(run_id, [], "سوابق همهٔ موارد جاافتاده بررسی نشده‌اند",
                            ["اول علت جاافتادگی رزروهای این گزارش را بررسی کنید."])
        for reason, details in data["reasons"].items():
            for identifier in missing.intersection(details["reservation_ids"]):
                reasons_by_id.setdefault(identifier, []).append(reason)

    selected = missing - reasons_by_id.keys() if unknown else set(reasons_by_id)
    rows = {identifier: reasons_by_id.get(identifier, []) for identifier in sorted(selected)}
    category = "بدون دلیل ثبت‌شده" if unknown else "با دلیل ثبت‌شده"
    trace = [{"tool": "filter_report_evidence", "arguments": {"run_id": run_id, "missing_reason": bool(unknown)},
              "result": {"reservations": rows}, "initiated_by": "follow_up"}]
    return response(run_id, trace, f"{fa(len(rows))} رزرو {category}",
                    ["این بررسی بر اساس نتیجهٔ قبلی، رزروهایی را پوشش می‌دهد که از فهرست اولیه به گزارش مدیر نرسیدند."])


SCOPE = "می‌توانم رزروهای سایت را تا گزارش مدیر دنبال کنم، تعدادشان را بشمارم یا یک شمارهٔ رزرو را پیدا کنم."
STAGE_WORDS = {
    "source": r"سایت|وبسایت|سامانه|سیستم|پایگاه داده",
    "extracted": r"استخراج|خروجی اولیه|(?:فهرست|لیست|فایل)\s+(?:اولیه|اول|اولی)",
    "report": r"گزارش|آمار مدیر",
}


def _question_tool(question):
    question = re.sub(r"\s+", " ", question.replace("\u200c", " "))
    stages = [stage for stage, words in STAGE_WORDS.items() if re.search(words, question)]
    if not stages and not re.search(r"رزرو|\bرد\b|جا\s*افتاد|اختلاف|مغایر|استخراج|جا\s*م[او]ند", question):
        return None, {}
    if re.search(r"دلایل رد|دلیل رد|علت رد|خطاهای ثبت|رزروهای رد|رزرو[\w‌ ]{0,14} رد شد", question) and not ("extracted" in stages or "source" in stages):
        return "inspect_rejections", {"stage": "validation", "reservation_ids": None}
    discrepancy = re.search(r"جا\s*(?:افتاد|ماند|موند)|غایب|نرسید|نرفته|(?:درج|منتقل) نشد|نیست|اضافه|اختلاف|فرق|مغایر|کمتر|کم شد|افت |گم شد|درست|صحت|هم.?خوان|برابر|یکسان|تطبیق|نمی.?خوان|ناهماهنگ|چرا|همه.*رسید", question)
    asks_count = re.search(r"تعداد|چند|چنتا|شمارش|چقد", question)
    if len(stages) == 2 and (stages != ["source", "report"] or "بین" in question) and (
        "مقایسه" in question or "بین" in question or discrepancy
    ) and not (asks_count and not discrepancy and "مقایسه" not in question):
        return "compare_reservation_ids", {"from_stage": stages[0], "to_stage": stages[1]}
    if discrepancy:
        return "audit_reservation_run", {}
    if asks_count:
        return "count_reservations", {}
    if stages and re.search(r"بررسی|چک|وضعیت|مقایسه", question):
        return "audit_reservation_run", {}
    return None, {}


def _checked_answer(name, run_id, extra, initiated_by):
    if name == "audit_reservation_run":
        return _fallback_audit(run_id, [], initiated_by)
    arguments = {"run_id": run_id, **extra}
    result = _execute_tool(name, arguments, [run_id])
    trace = [{"tool": name, "arguments": arguments, "result": result, "initiated_by": initiated_by}]
    if (name == "compare_reservation_ids" and
            (extra["from_stage"], extra["to_stage"]) == DOWNSTREAM and result.get("missing_ids")):
        args = {"run_id": run_id, "stage": "validation", "reservation_ids": result["missing_ids"]}
        events = _execute_tool("inspect_rejections", args, [run_id])
        trace.append({"tool": "inspect_rejections", "arguments": args, "result": events, "initiated_by": initiated_by})
    return _answer_from_evidence(run_id, trace)


def _answer_from_evidence(run_id, trace):
    first = trace[0]
    name, extra, result = first["tool"], first["arguments"], first["result"]
    if "error" in result:
        return response(run_id, trace, "اطلاعات لازم برای این بررسی در دسترس نیست",
                        action="فایل‌های این گزارش را بررسی کنید و دوباره سؤال بپرسید.", tone="warning")
    if name == "count_reservations":
        return response(run_id, trace, "تعداد رزروهای هر مرحله",
                        [f"{label}: {fa(result[stage])} رزرو" for stage, label in STAGES.items()])
    if name == "compare_reservation_ids":
        before, after = extra["from_stage"], extra["to_stage"]
        title = comparison_text(before, after, result)
        examples = []
        for field, label in (("missing_ids", "شماره‌های جاافتاده"), ("added_ids", "شماره‌های اضافه")):
            ids = result[field]
            if ids:
                numbers = "، ".join(audit_id_label(rid) for rid in ids[:3])
                prefix = "چند نمونه از " if len(ids) > 3 else ""
                examples.append(f"{prefix}{label}: {numbers}")
        if len(trace) > 1:
            facts, actions = reason_facts(trace[1]["result"])
            return response(run_id, trace, title, [*examples, *facts], " ".join(actions), "warning")
        return response(run_id, trace, title, examples, tone="warning" if examples else "good")
    if not result["file_available"]:
        return response(run_id, trace, "فهرست دلایل رد در دسترس نیست",
                        action="فایل خطاهای این گزارش را بررسی کنید.", tone="warning")
    if not result["reasons"]:
        return response(run_id, trace, "برای این گزارش دلیلی برای رد رزرو ثبت نشده است")
    facts, actions = reason_facts(result)
    rejected = {rid for details in result["reasons"].values() for rid in details["reservation_ids"]}
    label = "چند نمونه از شماره‌ها" if len(rejected) > 3 else "شماره‌های رزرو"
    facts.append(f"{label}: " + "، ".join(audit_id_label(rid) for rid in sorted(rejected)[:3]))
    return response(run_id, trace, f"برای {fa(len(rejected))} رزرو دلیل رد ثبت شده است", facts, " ".join(actions))


def _comparison_results(trace):
    return {
        (step["arguments"]["from_stage"], step["arguments"]["to_stage"]): step["result"]
        for step in trace if step["tool"] == "compare_reservation_ids"
    }


def _model_arguments(name, raw_arguments, run_id, comparisons):
    """Translate a model call to arguments for an existing Python tool."""
    try:
        args = json.loads(raw_arguments)
    except (ValueError, TypeError):
        return None, "Arguments must be a JSON object."
    if not isinstance(args, dict) or args.get("run_id") != run_id or name not in TOOL_INPUTS:
        return None, "Choose an available tool and use the selected run_id."
    if name != "inspect_rejections":
        return args, None
    if args.keys() != {"run_id", "scope"} or args["scope"] not in REJECTION_SCOPE["enum"]:
        return None, "Choose a valid rejection scope."
    missing = None
    if args["scope"] == "missing_from_report":
        missing = comparisons.get(DOWNSTREAM, {}).get("missing_ids")
        if not missing:
            return None, "This scope requires a previous extracted-to-report result with missing IDs."
    return {"run_id": run_id, "stage": "validation", "reservation_ids": missing}, None


def _run_model_tools(client, model, tools, messages, options, run_id):
    """Return each tool result to the model and wait for its next decision."""
    trace, turns = [], []
    cached = {}
    attempts = 0
    for turn_number in range(1, MAX_TOOL_CALLS + 2):
        reply = client.responses.create(model=model, input=messages, tools=tools, **options)
        calls = [item for item in reply.output if item.type == "function_call"]
        turn = {"turn": turn_number, "calls": [], "text": getattr(reply, "output_text", "")}
        turns.append(turn)
        if not calls:
            return trace, turns, True
        if attempts + len(calls) > MAX_TOOL_CALLS:
            turn["limit_reached"] = True
            turn["calls"] = [{"tool": call.name, "request": call.arguments} for call in calls]
            break
        attempts += len(calls)
        comparisons = _comparison_results(trace)
        # Replay calls with their IDs so the API can pair each answer with its request.
        messages.extend({"type": "function_call", "name": call.name, "arguments": call.arguments,
                         "call_id": call.call_id} for call in calls)
        for call in calls:
            args, error = _model_arguments(call.name, call.arguments, run_id, comparisons)
            if error:
                result = {"error": error}
            else:
                signature = (call.name, json.dumps(args, sort_keys=True))
                if signature in cached:
                    result = cached[signature]
                else:
                    result = _execute_tool(call.name, args, [run_id])
                    if "error" not in result:
                        cached[signature] = result
                        trace.append({"tool": call.name, "arguments": args, "result": result,
                                      "initiated_by": "model", "model_turn": turn_number, "call_id": call.call_id})
            turn["calls"].append({"tool": call.name, "request": call.arguments, "call_id": call.call_id,
                                  "result": result})
            messages.append({"type": "function_call_output", "call_id": call.call_id,
                             "output": json.dumps(result, ensure_ascii=False)})
    return trace, turns, False


def _answer_from_model_run(run_id, trace, expected_tool, expected_args):
    """Check that the resulting evidence is sufficient before presenting a verdict."""
    if not trace:
        return None
    comparisons = _comparison_results(trace)
    downstream = comparisons.get(DOWNSTREAM)
    missing = downstream["missing_ids"] if downstream else []
    rejections = [step for step in trace if step["tool"] == "inspect_rejections"]
    scoped = [step for step in rejections if missing and step["arguments"]["reservation_ids"] == missing]

    if set(comparisons) == {UPSTREAM, DOWNSTREAM} and expected_tool in (None, "audit_reservation_run"):
        if len(trace) == 2 + bool(missing) and len(scoped) == bool(missing):
            events = scoped[0]["result"] if scoped else None
            return audit_summary(run_id, trace, comparisons[UPSTREAM], downstream, events)
    if len(comparisons) == 1 and expected_tool in (None, "compare_reservation_ids"):
        if expected_tool and (expected_args["from_stage"], expected_args["to_stage"]) not in comparisons:
            return None
        if trace[0]["tool"] == "compare_reservation_ids" and len(trace) == 1 + bool(missing) and len(scoped) == bool(missing):
            return _answer_from_evidence(run_id, trace)
    if len(trace) == 1 and trace[0]["tool"] in ("count_reservations", "inspect_rejections"):
        tool = trace[0]["tool"]
        if expected_tool not in (None, tool):
            return None
        if tool == "inspect_rejections" and trace[0]["arguments"]["reservation_ids"] is not None:
            return None
        return _answer_from_evidence(run_id, trace)
    return None


def run_agent(question: str, *, client=None, model: str | None = None, backend: str = "openai",
              default_run_id: str | None = None) -> dict:
    """Resolve the report, select a check, then answer only from the actual files."""
    if backend not in {"openai", "ollama", "offline"}:
        raise ValueError(f"Unknown model backend: {backend!r}")
    question = question.strip().replace("ي", "ی").replace("ك", "ک")
    if not question:
        return {"answer": "لطفاً سؤال خود را بنویسید.", "tool_trace": []}
    definition = re.fullmatch(
        r"(?:منظور از\s+)?(سایت(?: رزرو)?|سامانه|(?:فهرست|لیست) (?:اولیه|اول)|فایل استخراج|گزارش (?:مدیر|نهایی))"
        r"\s+(?:یعنی\s*(?:چی|چه)|چیه|چیست)[؟?!. ]*", question,
    )
    if definition:
        stage = next(key for key, words in STAGE_WORDS.items() if re.search(words, definition[1]))
        return response(default_run_id, [], STAGES[stage], [STAGE_HELP[stage]])
    try:
        run_ids = list_run_ids(DATA_DIR)
    except ReservationDataError as error:
        return {"answer": str(error), "tool_trace": []}
    if not run_ids:
        return {"answer": "هیچ گزارشی در فهرست سامانه پیدا نشد.", "tool_trace": []}

    explicit = re.findall(r"(?:اجرا(?:ی)?|گزارش|سناریو(?:ی)?)\s+([A-Za-z][A-Za-z0-9_-]*)\b", question)
    mentioned = [
        rid for rid in run_ids
        if re.search(rf"(?<![\w-]){re.escape(rid)}(?![\w-])", question, re.I)
        or (rid in MONTH_REPORTS and re.search(rf"(?<!\w){MONTHS[MONTH_REPORTS[rid] - 1]}(?!\w)", question))
    ]
    annual_request = re.search(r"کل سال|سالانه", question) or (
        not mentioned and re.search(r"سال\s+(?:2025|۲۰۲۵)\b", question)
    )
    if annual_request and ANNUAL_REPORT in run_ids and ANNUAL_REPORT not in mentioned:
        mentioned.append(ANNUAL_REPORT)
    unknown = [word for word in explicit if word.casefold() not in {rid.casefold() for rid in run_ids}]
    choices = "، ".join(run_ids)
    if unknown:
        return {"answer": f"گزارش «{unknown[0]}» در فهرست نیست. یکی از گزارش‌های {choices} را انتخاب کنید.",
                "tool_trace": [], "needs_run_id": True}
    dated = re.search(r"امروز|دیروز|هفته|ماه گذشته|تاریخ\s+\d|\d+[/-]\d+", question)
    if len(mentioned) == 1:
        run_id = mentioned[0]
    elif not mentioned and not dated and default_run_id in run_ids:
        run_id = default_run_id
    else:
        return {"answer": f"کدام گزارش را بررسی کنم؟ یکی از {choices} را مشخص کنید.",
                "tool_trace": [], "needs_run_id": True}

    if re.search(r"درآمد|فروش|قیمت|هزینه|نرخ|اشغال|ظرفیت|تعمیر|لغو|کنسل|هفته|پیش.?بینی|آب.?وهوا|نام مهمان|اسم مهمان|چه کسی|شماره اتاق", question):
        return response(run_id, [], "این پرسش به اطلاعات دیگری نیاز دارد", [SCOPE])
    # In "از ۱۲۰ رزرو ۸۰ تا ...", both numbers are totals, not booking identifiers.
    id_question = re.sub(r"\d+\s+رزرو\b", "", question)
    numbers = re.findall(r"(?:رزرو(?:ی|های)?|شناسه(?:ٔ)?|شماره)\s+(?:شماره\s+)?[«#]?(\d+)\b", id_question)
    if len(set(numbers)) > 1 or (numbers and re.search(r"\d\s*(?:و|یا|،|,)\s*\d", id_question)):
        return response(run_id, [], "کدام رزرو را بررسی کنم؟", ["هر بار یک شمارهٔ رزرو وارد کنید."])
    if numbers:
        rid = "".join(str(decimal(digit)) for digit in numbers[0])
        return _track_reservation(run_id, rid, bool(re.search(r"\bرد\b", question)))
    # A report code sets the context; it need not name a stage of the comparison.
    intent_question = re.sub(rf"(?:در\s+)?(?:اجرای?|گزارش|نمونهٔ?)\s+{re.escape(run_id)}(?![\w-])", " ", question, flags=re.I)
    name, extra = _question_tool(intent_question)
    if not name and not re.search(r"رزرو|گزارش|سامانه|استخراج|رد شد|اعتبارسنجی", question):
        return response(run_id, [], "موضوع این پرسش در اطلاعات رزروها پوشش داده نشده است", [SCOPE])
    if backend == "offline":
        if name:
            return _checked_answer(name, run_id, extra, "offline")
        return response(run_id, [], "برای بررسی دقیق‌تر، موضوع سؤال را مشخص کنید", [SCOPE])

    model = model or (OLLAMA_MODEL if backend == "ollama" else os.getenv("OPENAI_MODEL"))
    if not model:
        raise ValueError("Set OPENAI_MODEL to the name of a model available to your API account.")
    if client is None:
        from openai import DefaultHttpxClient, OpenAI
        if backend == "ollama":
            ensure_local_model(model)
            client = OpenAI(base_url=OLLAMA_URL, api_key="ollama", timeout=120, max_retries=0,
                            http_client=DefaultHttpxClient(trust_env=False))
        else:
            client = OpenAI()

    tools = _tool_definitions([run_id])
    messages = [{"role": "user", "content": f"گزارش انتخاب‌شده: {run_id}\n{question}"}]
    if backend == "ollama":
        messages.insert(0, {"role": "system", "content": SYSTEM_PROMPT})
        options = {"temperature": 0, "max_output_tokens": 160, "extra_body": {"think": False}}
    else:
        options = {"instructions": SYSTEM_PROMPT, "parallel_tool_calls": False, "store": False}
    trace, turns, finished = _run_model_tools(client, model, tools, messages, options, run_id)
    result = _answer_from_model_run(run_id, trace, name, extra) if finished else None
    if result is None:
        result = (_checked_answer(name, run_id, extra, "fallback") if name else
                  response(run_id, [], "برای بررسی دقیق‌تر، موضوع سؤال را مشخص کنید", [SCOPE]))
        result["model_outcome"] = "fallback" if name else "insufficient"
    else:
        result["model_outcome"] = "finished"
    result["model_turns"] = turns
    return result
