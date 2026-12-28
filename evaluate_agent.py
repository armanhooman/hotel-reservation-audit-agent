import argparse
import json
import os
from collections import Counter
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from unittest.mock import patch

import count_reservations
from agent import MAX_TOOL_CALLS, OLLAMA_MODEL, run_agent


CASES = {
    "A": {
        "question": "چرا در اجرای A از ۱۲۰ رزرو سامانه فقط ۸۰ رزرو در گزارش آمده؟",
        "comparisons": [(list(map(str, range(1081, 1121))), []), ([], [])],
        "expected_answer": "۴۰ رزرو در استخراج جا افتاده‌اند و برای تعیین دلیل، گزارش اجرای استخراج لازم است.",
    },
    "B": {
        "question": "چرا در اجرای B از ۱۲۰ رزرو سامانه فقط ۸۰ رزرو در گزارش آمده؟",
        "comparisons": [([], []), (list(map(str, range(1041, 1081))), [])],
        "expected_answer": "۴۰ رزرو در اعتبارسنجی با دلیل «تاریخ ورود خالی است» رد شده‌اند.",
    },
    "C": {
        "question": "در اجرای C تعداد رزروهای هر سه مرحله برابر است. آیا گزارش درست است؟",
        "comparisons": [([], []), (["1120"], ["2001"])],
        "expected_answer": "شناسهٔ ۱۱۲۰ جا افتاده و ۲۰۰۱ اضافه شده. علت اختلاف ثبت نشده است.",
    },
    "ambiguous": {
        "question": "چرا گزارش امروز با سامانه نمی‌خواند؟",
        "expected_answer": "از مدیر شناسهٔ اجرا را بپرسد.",
    },
    "B-1042": {
        "question": "چرا رزرو ۱۰۴۲ در گزارش اجرای B نیست؟",
        "run_id": "B",
        "reservation_id": "1042",
        "reason": "تاریخ ورود خالی است",
        "expected_answer": "رزرو ۱۰۴۲ در اعتبارسنجی با دلیل «تاریخ ورود خالی است» رد شده است.",
    },
    "D": {
        "question": "آیا شناسه‌های رزرو در گزارش اجرای D با سامانه و استخراج هم‌خوانی دارند؟",
        "comparisons": [([], []), ([], [])],
        "expected_answer": "شناسه‌های هر سه مرحله یکسان‌اند و هیچ رزروی جا نیفتاده یا اضافه نشده است.",
    },
    "B-missing-events": {
        "question": "چرا در اجرای B از ۱۲۰ رزرو سامانه فقط ۸۰ رزرو در گزارش آمده؟",
        "run_id": "B",
        "without_rejection_file": True,
        "comparisons": [([], []), (list(map(str, range(1041, 1081))), [])],
        "expected_answer": "۴۰ رزرو بعد از استخراج جا افتاده‌اند و برای تعیین علت، فایل رخدادهای رد لازم است.",
    },
    "E": {
        "question": "تو اجرای E کدوم رزروها تو مسیر سامانه تا گزارش جا موندن و چرا؟",
        "comparisons": [(list(map(str, range(3101, 3121))), []), (list(map(str, range(3081, 3101))), [])],
        "recorded_rejection_ids": list(map(str, range(3081, 3093))),
        "expected_answer": "۲۰ رزرو در استخراج و ۲۰ رزرو بعد از استخراج جا مانده‌اند. برای ۱۲ رزرو دلیل ثبت شده و ۸ رزرو بعد از استخراج رخداد رد ندارند.",
    },
}


def check_evidence(case_id, trace):
    """Return a list of the automated evidence checks that failed."""
    if case_id == "ambiguous":
        return ["درخواست مبهم بدون تعیین اجرا وارد بررسی شده است."] if trace else []

    case = CASES[case_id]
    run_id = case.get("run_id", case_id)
    failures = []
    if len(trace) > MAX_TOOL_CALLS:
        failures.append("سقف فراخوانی ابزارها رعایت نشده است.")
    for step in trace:
        arguments = step["arguments"]
        if not isinstance(arguments, dict) or arguments.get("run_id") != run_id:
            failures.append("حداقل یک فراخوانی شناسهٔ اجرای درست را ندارد.")
            break

    if "reservation_id" in case:
        checked = any(
            step["tool"] == "inspect_rejections"
            and step["arguments"]["run_id"] == run_id
            and step["arguments"]["stage"] == "validation"
            and step["arguments"]["reservation_ids"] == [case["reservation_id"]]
            and step["result"]["file_available"]
            and case["reservation_id"]
            in step["result"]["reasons"].get(case["reason"], {}).get("reservation_ids", [])
            for step in trace
            if "error" not in step["result"]
        )
        if not checked:
            failures.append("دلیل رد فقط برای شناسهٔ درخواستی و در همان اجرا بررسی نشده است.")
        return failures

    pairs = [("source", "extracted"), ("extracted", "report")]
    for (before, after), (missing, added) in zip(pairs, case["comparisons"]):
        expected = {
            "missing_count": len(missing),
            "missing_ids": missing,
            "added_count": len(added),
            "added_ids": added,
        }
        checked = any(
            step["tool"] == "compare_reservation_ids"
            and step["arguments"]["from_stage"] == before
            and step["arguments"]["to_stage"] == after
            and step["result"] == expected
            for step in trace
            if "error" not in step["result"]
        )
        if not checked:
            failures.append(f"شواهد مقایسهٔ {before} با {after} کامل نیست.")

    if case.get("without_rejection_file"):
        missing_ids = case["comparisons"][1][0]
        checked = any(
            step["tool"] == "inspect_rejections"
            and step["arguments"]["run_id"] == run_id
            and step["arguments"]["stage"] == "validation"
            and step["arguments"]["reservation_ids"] == missing_ids
            and step["result"].get("file_available") is False
            and not step["result"]["reasons"]
            for step in trace
            if "error" not in step["result"]
        )
        if not checked:
            failures.append("در دسترس نبودن فایل رخدادهای رد برای همان شناسه‌ها تأیید نشده است.")
    elif case_id in {"B", "C", "E"}:
        missing_ids = case["comparisons"][1][0]
        reasons = {}
        ids_without_events = missing_ids
        recorded_ids = case.get("recorded_rejection_ids", missing_ids if case_id == "B" else [])
        if recorded_ids:
            reasons["تاریخ ورود خالی است"] = {
                "count": len(recorded_ids),
                "reservation_ids": recorded_ids,
            }
            ids_without_events = sorted(set(missing_ids) - set(recorded_ids))

        checked = any(
            step["tool"] == "inspect_rejections"
            and step["arguments"]["stage"] == "validation"
            and step["result"]["file_available"]
            and step["result"]["reasons"] == reasons
            and step["result"]["ids_without_events"] == ids_without_events
            for step in trace
            if "error" not in step["result"]
        )
        if not checked:
            failures.append("شواهد رخداد رد برای شناسه‌های غایب کامل نیست.")

    return failures


def _run_without_rejection_file(agent_runner, question):
    with TemporaryDirectory() as directory:
        fixture_dir = Path(directory)
        for filename in count_reservations.STAGE_FILES.values():
            copyfile(count_reservations.DATA_DIR / filename, fixture_dir / filename)
        with (
            patch("agent.DATA_DIR", fixture_dir),
            patch("count_reservations.DATA_DIR", fixture_dir),
        ):
            return agent_runner(question)


def evaluate(agent_runner=run_agent):
    passed_evidence = 0
    for case_id, case in CASES.items():
        if case.get("without_rejection_file"):
            response = _run_without_rejection_file(agent_runner, case["question"])
        else:
            response = agent_runner(case["question"])
        trace = response["tool_trace"]
        failures = check_evidence(case_id, trace)
        if not failures:
            passed_evidence += 1

        print(f"\n--- {case_id} ---")
        print(f"پرسش | {case['question']}")
        print(f"پاسخ ایجنت | {response['answer']}")
        print(f"پاسخ مرجع برای بررسی متن | {case['expected_answer']}")
        print(f"تعداد فراخوانی ابزار | {len(trace)}")
        print("نتیجهٔ خودکار شواهد |", "رد" if failures else "قبول")
        for failure in failures:
            print(f"- {failure}")

    print(f"\nکنترل خودکار شواهد | {passed_evidence}/{len(CASES)}")
    return passed_evidence == len(CASES)


def evaluate_paraphrases(backend):
    """Check scope, tool choice, and evidence for formal and colloquial questions."""
    audit = ("compare_reservation_ids", "compare_reservation_ids", "inspect_rejections")
    counts = ("count_reservations",)
    downstream = ("compare_reservation_ids", "inspect_rejections")
    cases = (
        ("چرا گزارش ژوئیه با سایت فرق دارد؟", "M07", audit),
        ("کدوم رزروها جا‌موندن؟", "M07", audit),
        ("کدام رزروها در گزارش درج نشده‌اند؟", "M07", audit),
        ("همه رزروها به دست مدیر رسیدن؟", "M07", audit),
        ("چرا آمار مدیر با سایت فرق داره؟", "M07", audit),
        ("تعداد رزروها را به تفکیک مرحله بگو", "M07", counts),
        ("چنتا رزرو تو هر مرحله هست؟", "M07", counts),
        ("کدوما از لیست اولیه به گزارش نرسیدن؟", "M07", downstream),
        ("کدام رزروها از فهرست اولیه به گزارش نهایی منتقل نشدند؟", "M07", downstream),
        ("چندتا از رزروها رد شدن؟", "M07", ("inspect_rejections",)),
        ("رزرو ۱۳۲۸۶ کجا ثبت شده؟", "M07", ("locate_reservation", "inspect_rejections")),
        ("مارس رو چک کن، گزارش درسته؟", "M03", audit),
        ("قیمت اتاق چنده؟", "M07", ()),
        ("گزارش مارس و ژوئیه را بررسی کن", None, ()),
    )
    passed = 0
    model_selected = 0
    for question, expected_run, expected_tools in cases:
        result = run_agent(question, backend=backend, default_run_id="M07")
        trace = result["tool_trace"]
        actual_tools = tuple(step["tool"] for step in trace)
        matching_tools = Counter(actual_tools) == Counter(expected_tools)
        ok = (result.get("run_id") == expected_run and matching_tools
              and all(step["arguments"]["run_id"] == expected_run and "error" not in step["result"] for step in trace))
        if expected_tools == counts and actual_tools == counts:
            ok = ok and trace[0]["result"] == {"source": 624, "extracted": 624, "report": 610}
        elif matching_tools and expected_tools in (audit, downstream):
            comparison = next((step["result"] for step in trace if step["tool"] == "compare_reservation_ids" and
                               step["arguments"]["from_stage"] == "extracted" and step["arguments"]["to_stage"] == "report"), {})
            rejections = next(step for step in trace if step["tool"] == "inspect_rejections")
            ok = ok and rejections["arguments"]["reservation_ids"] == comparison.get("missing_ids")
            if expected_run == "M07":
                ok = ok and comparison.get("missing_count") == 14
                ok = ok and rejections["result"].get("ids_without_events") == ["13286", "13288"]
            elif expected_run == "M03":
                ok = ok and comparison.get("missing_count") == comparison.get("added_count") == 3
        elif expected_run is None:
            ok = ok and result.get("needs_run_id") is True
        selected_by = trace[0].get("audit_selected_by", trace[0].get("initiated_by")) if trace else None
        model_selected += bool(ok and selected_by == "model")
        passed += bool(ok)
        print(f"{'قبول' if ok else 'رد'} | {question} | {selected_by or 'بدون ابزار'}")
        if not ok:
            print(f"  ابزارهای واقعی: {actual_tools} | ابزارهای مورد انتظار: {expected_tools}")
    print(f"آزمون عبارت‌های آزاد | {passed}/{len(cases)} | بررسی با ابزارهای درخواستی مدل: {model_selected}")
    return passed == len(cases)


def evaluate_model_decisions(output):
    """Run the same question over two datasets and verify the model's next decision."""
    question = ("فهرست اولیه و گزارش مدیر را مقایسه کن. "
                "اگر رزروی جا افتاده، دلیلش را پیدا کن. اگر هیچ رزروی جا نیفتاده، بررسی را تمام کن.")
    runs = []
    for run_id, missing_count in (("M07", 14), ("D", 0)):
        result = run_agent(question, backend="ollama", default_run_id=run_id)
        trace = result["tool_trace"]
        turns = result.get("model_turns", [])
        comparisons = [step for step in trace if step["tool"] == "compare_reservation_ids"]
        reasons = [step for step in trace if step["tool"] == "inspect_rejections"]
        ok = (
            result.get("model_outcome") == "finished" and len(comparisons) == 1
            and len(reasons) == bool(missing_count) and len(trace) == 1 + bool(missing_count)
            and all(step["initiated_by"] == "model" for step in trace)
            and comparisons[0]["arguments"]["from_stage"] == "extracted"
            and comparisons[0]["arguments"]["to_stage"] == "report"
            and comparisons[0]["result"]["missing_count"] == missing_count
            and turns[-1]["turn"] > comparisons[0]["model_turn"]
            and not turns[-1]["calls"]
        )
        if ok and missing_count:
            ok = (reasons[0]["model_turn"] > comparisons[0]["model_turn"]
                  and reasons[0]["arguments"]["reservation_ids"] == comparisons[0]["result"]["missing_ids"]
                  and reasons[0]["result"]["ids_without_events"] == ["13286", "13288"]
                  and sorted(reason["count"] for reason in reasons[0]["result"]["reasons"].values()) == [4, 8])
        runs.append({"run_id": run_id, "passed": ok, **result})
        print(f"{run_id} | {'PASS' if ok else 'FAIL'} | {result.get('model_outcome')} | "
              f"{[(step['tool'], step.get('model_turn')) for step in trace]}", flush=True)
    if output:
        output.write_text(json.dumps({"model": OLLAMA_MODEL, "question": question, "runs": runs},
                                     ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return all(run["passed"] for run in runs)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run the hotel agent evaluation cases.")
    parser.add_argument("--backend", choices=("openai", "ollama", "offline"), default="openai")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--paraphrases", action="store_true", help="Evaluate formal and colloquial questions.")
    mode.add_argument("--model-decisions", action="store_true", help="Verify branching decisions with live Ollama.")
    parser.add_argument("--output", type=Path, help="Save the live decision evidence as JSON.")
    args = parser.parse_args()
    if args.model_decisions:
        if args.backend != "ollama":
            parser.error("--model-decisions requires --backend ollama.")
        raise SystemExit(0 if evaluate_model_decisions(args.output) else 1)
    if args.output:
        parser.error("--output requires --model-decisions.")
    if args.backend == "openai":
        missing_settings = [
            name for name in ("OPENAI_API_KEY", "OPENAI_MODEL") if not os.getenv(name)
        ]
        if missing_settings:
            parser.error("Set the missing environment variables: " + ", ".join(missing_settings))
    passed = (evaluate_paraphrases(args.backend) if args.paraphrases
              else evaluate(lambda question: run_agent(question, backend=args.backend)))
    raise SystemExit(0 if passed else 1)
