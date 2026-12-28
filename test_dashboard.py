import csv
import io
import json
import re
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

import streamlit as st

from agent import report_follow_up, run_agent
from evaluate_agent import CASES, _run_without_rejection_file, check_evidence
from local_ollama import OllamaSetupError
from count_reservations import ANNUAL_REPORT, DATA_DIR, count_reservations, reservation_stages
from monthly_bookings import AUDIT_MONTHS, BOOKINGS_FILE, FIELDS, MONTH_REPORTS, load_hotel_days, load_months, month_ranges, summarize_days


class DashboardTests(unittest.TestCase):
    def setUp(self):
        # Exercise the real failover path without stopping the user's Ollama process.
        for target, options in (
            ("local_ollama.installed_models", {"return_value": None}),
            ("local_ollama.find_ollama", {"return_value": None}),
            ("agent.ensure_local_model", {"side_effect": OllamaSetupError("offline")}),
            ("weekly_agent.ensure_local_model", {"side_effect": OllamaSetupError("offline")}),
        ):
            mock = patch(target, **options)
            mock.start()
            self.addCleanup(mock.stop)
        self.ui = AppTest.from_file("app.py", default_timeout=20).run()

    def latest(self, run_id):
        self.assertFalse(self.ui.exception)
        return self.ui.session_state["history"][run_id][-1][1]

    def ask(self, question):
        self.ui.chat_input[0].set_value(question).run()
        self.assertFalse(self.ui.exception)

    def test_follow_up_filters_table_and_download_in_the_current_report(self):
        downloads = {}
        download_button = st.download_button

        def capture(*args, **kwargs):
            downloads[kwargs["key"]] = kwargs["data"]
            return download_button(*args, **kwargs)

        self.ui.selectbox[0].select("M07").run()
        self.ask("چرا گزارش ژوئیه با سایت فرق دارد؟")
        tool_summary = next(e.value for e in self.ui.get("html") if 'class="tool-selection"' in e.value)
        self.assertIn("بررسی کامل گزارش", tool_summary)
        self.assertIn("برنامه در حالت آفلاین", tool_summary)
        self.assertIn("سوابق رد برای ۱۴ رزرو جاافتاده بررسی شد", tool_summary)
        with patch("streamlit.download_button", side_effect=capture):
            self.ask("فقط موارد بدون دلیل ثبت‌شده را نشان بده")
        result = self.latest("M07")
        self.assertIn("۲ رزرو", result["answer"])
        tool_summary = next(e.value for e in self.ui.get("html") if 'class="tool-selection"' in e.value)
        self.assertIn("فیلتر شواهد پاسخ قبلی", tool_summary)
        rows = list(csv.reader(io.StringIO(downloads["download_details_M07-2"].decode("utf-8-sig"))))
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(row[-1] == "دلیلی ثبت نشده" for row in rows[1:]))
        self.ask("فقط موارد دلیل‌دار را نشان بده")
        self.assertIn("۱۲ رزرو", self.latest("M07")["answer"])
        self.ui.selectbox[0].select("M06").run()
        self.ask("فقط موارد بدون دلیل را بگو")
        self.assertIn("اول گزارش را بررسی کنید", self.latest("M06")["answer"])

    def test_all_selectors_buttons_and_free_examples(self):
        expected = {"A": "۱۰۸۱", "B": "۱۰۴۱", "C": "۱۱۲۰", "D": "۱۰۰۱", "E": "۳۰۸۱"}
        self.assertEqual(self.ui.selectbox[0].value, "M09")
        self.assertEqual(len(self.ui.selectbox[0].options), 13)
        self.ui.checkbox(key="show_training_reports").check().run()
        for rid, number in expected.items():
            with self.subTest(report=rid):
                self.ui.selectbox[0].select(rid).run()
                example = next(e.value for e in self.ui.get("html") if 'class="example"' in e.value)
                clean = re.sub("<[^>]+>", "", example)
                question = clean.split("نمونهٔ سؤال آزاد ")[1]
                self.assertIn(f"گزارش {rid}،", question)
                self.assertIn(number, question)
                self.assertFalse(any('class="asked"' in e.value for e in self.ui.tabs[0].get("html")))
                counts = {"A": (120, 80, 80), "B": (120, 120, 80), "C": (120, 120, 120),
                          "D": (120, 120, 120), "E": (120, 100, 80)}
                for index in range(6):
                    button = self.ui.tabs[0].button[index]
                    label = button.label
                    self.assertTrue(label.endswith("؟"))
                    button.click().run()
                    result = self.latest(rid)
                    self.assertTrue(result["offline"])
                    self.assertEqual(self.ui.session_state["history"][rid][-1][0], label)
                    if index == 0:
                        self.assertEqual(check_evidence(rid, result["tool_trace"]), [])
                    elif index == 1:
                        self.assertEqual([s["tool"] for s in result["tool_trace"]], ["count_reservations"])
                        self.assertEqual(tuple(result["tool_trace"][0]["result"].values()), counts[rid])
                    elif index == 2:
                        self.assertEqual(result["tool_trace"][0]["tool"], "inspect_rejections")
                        self.assertIn("دلیل", result["answer"])
                    else:
                        pair = (("source", "extracted"), ("extracted", "report"), ("source", "report"))[index - 3]
                        step = result["tool_trace"][0]
                        self.assertEqual(step["tool"], "compare_reservation_ids")
                        self.assertEqual((step["arguments"]["from_stage"], step["arguments"]["to_stage"]), pair)
                        if rid == "C" and index == 5:
                            self.assertIn("۱۱۲۰", result["answer"])
                            self.assertIn("۲۰۰۱", result["answer"])
                self.ask(question)
                result = self.latest(rid)
                self.assertIn(number, result["summary"]["title"])
                self.assertEqual(result["tool_trace"][0]["tool"], "locate_reservation")
                self.assertEqual(len(self.ui.session_state["history"][rid]), 7)
        self.ui.selectbox[0].select("B").run()
        self.assertIn("۱۰۴۱", self.latest("B")["summary"]["title"])
        self.assertFalse(any("۳۰۸۱" in e.value for e in self.ui.get("html")))

    def test_find_by_booking_number(self):
        self.ui.checkbox(key="show_training_reports").check().run()
        self.ui.selectbox[0].select("B").run()
        for invalid in ("", "E", "۱۰.۴۲"):
            self.ui.text_input[0].set_value(invalid)
            self.ui.tabs[0].button[-1].click().run()
            self.assertTrue(self.ui.warning)
            self.assertFalse(self.ui.session_state["history"])
        for number in ("۱۰۴۲", "1042", "١٠٤٢"):
            self.ui.text_input[0].set_value(number)
            self.ui.tabs[0].button[-1].click().run()
            self.assertIn("تاریخ ورود خالی است", self.latest("B")["answer"])
            self.assertFalse(self.ui.warning)
        self.ui.selectbox[0].select("D").run()
        self.ui.text_input[0].set_value("۱۰۴۲")
        self.ui.tabs[0].button[-1].click().run()
        self.assertIn("هر سه مرحله", self.latest("D")["answer"])

    def test_weekly_view_follows_monthly_comparison(self):
        def result_text():
            return " ".join(e.value for e in self.ui.tabs[1].tabs[1].get("html"))

        self.ui.selectbox(key="month_second").select(9).run()
        self.assertEqual(self.ui.selectbox(key="shared_week_month").value, 9)
        self.assertIn("نمونه‌های بررسی گزارش", result_text())
        self.ui.chat_input(key="shared_week_chat").set_value("لغوها چقدر بود؟").run()
        self.assertIn("سهم لغو", result_text())
        self.assertIn("بررسی مستقیم برنامه در نبود پاسخ مدل", result_text())
        self.ui.selectbox(key="month_preset").select("اتاق‌های خارج از فروش").run()
        self.assertEqual(self.ui.selectbox(key="shared_week_month").value, 11)
        self.assertNotIn("پاسخ دستیار", result_text())
        self.assertFalse(self.ui.exception)

    def test_monthly_selectors_preset_chart_and_chat(self):
        performance = self.ui.tabs[1]
        self.assertEqual(performance.label, "عملکرد رزروها")
        self.assertEqual([tab.label for tab in performance.tabs], ["ماهانه", "هفتگی"])
        def monthly_text():
            return " ".join(element.value for element in self.ui.tabs[1].tabs[0].get("html"))

        self.assertEqual(len(self.ui.selectbox(key="month_first").options), 12)
        self.assertEqual(len(self.ui.selectbox(key="month_second").options), 12)
        self.ui.selectbox(key="month_preset").select("اتاق‌های خارج از فروش").run()
        self.assertEqual(self.ui.selectbox(key="month_first").value, 10)
        self.assertEqual(self.ui.selectbox(key="month_second").value, 11)
        self.assertTrue(self.ui.tabs[1].tabs[0].get("vega_lite_chart"))
        self.ui.chat_input(key="monthly_chat").set_value("چقدر ظرفیت خالی داشتیم؟").run()
        self.assertIn("۱۸۰ اتاق", monthly_text())
        self.assertIn("بررسی مستقیم برنامه در نبود پاسخ مدل", monthly_text())
        self.ui.selectbox(key="month_second").select(10).run()
        self.assertFalse(self.ui.exception)
        self.assertTrue(self.ui.tabs[1].tabs[0].info)
        self.assertNotIn("پاسخ دستیار", monthly_text())

    def test_explicit_report_and_clarification(self):
        self.ask("چرا رزرو ۱۰۴۲ در گزارش اجرای b نیست؟")
        self.assertEqual(self.ui.selectbox[0].value, "B")
        self.assertIn("تاریخ ورود خالی است", self.latest("B")["answer"])
        for q in ("تعداد رزروها در اجرای Z چقدر است؟", "تعداد رزروها در اجرای A و B چقدر است؟",
                  "تعداد رزروهای امروز چقدر است؟"):
            self.ask(q)
            self.assertTrue(self.latest(self.ui.selectbox[0].value)["needs_run_id"])
            self.ask("d")
            self.assertEqual(self.ui.selectbox[0].value, "D")
            self.assertEqual(self.latest("D")["tool_trace"][0]["result"]["report"], 120)


class AnswerTests(unittest.TestCase):
    def test_agent_records_rule_fallback_when_model_returns_no_tool(self):
        client = SimpleNamespace(responses=SimpleNamespace(create=lambda **_: SimpleNamespace(output=[])))
        result = run_agent("چرا گزارش ژوئیه با سایت فرق دارد؟", backend="ollama", client=client)
        self.assertEqual(result["tool_trace"][0]["audit_selected_by"], "fallback")
        self.assertIn("۱۴ رزرو", result["answer"])

    def test_model_decides_about_rejections_after_receiving_comparison(self):
        for run_id, missing_count in (("M07", 14), ("D", 0)):
            with self.subTest(run=run_id):
                request = SimpleNamespace(type="function_call", name="compare_reservation_ids", call_id="compare",
                                          arguments=json.dumps({"run_id": run_id, "from_stage": "extracted",
                                                                "to_stage": "report"}))
                rejection = SimpleNamespace(type="function_call", name="inspect_rejections", call_id="rejections",
                                            arguments=json.dumps({"run_id": run_id, "scope": "missing_from_report"}))
                comparison = {}

                def model_reply(**kwargs):
                    self.assertNotIn("audit_reservation_run", {tool["name"] for tool in kwargs["tools"]})
                    outputs = {item["call_id"]: json.loads(item["output"]) for item in kwargs["input"]
                               if item.get("type") == "function_call_output"}
                    if "compare" not in outputs:
                        return SimpleNamespace(output=[request])
                    comparison.update(outputs["compare"])
                    if comparison["missing_count"] and "rejections" not in outputs:
                        return SimpleNamespace(output=[rejection])
                    return SimpleNamespace(output=[], output_text="DONE")

                client = SimpleNamespace(responses=SimpleNamespace(create=model_reply))
                result = run_agent("بین فهرست اولیه و گزارش مدیر چه اختلافی هست؟", backend="ollama",
                                   default_run_id=run_id, client=client)
                self.assertEqual(comparison["missing_count"], missing_count)
                self.assertEqual(result["model_outcome"], "finished")
                trace = result["tool_trace"]
                self.assertEqual([step["model_turn"] for step in trace], [1, 2] if missing_count else [1])
                self.assertTrue(all(step["initiated_by"] == "model" for step in trace))
                if missing_count:
                    self.assertEqual(trace[1]["arguments"]["reservation_ids"], comparison["missing_ids"])
                    self.assertEqual(trace[1]["result"]["ids_without_events"], ["13286", "13288"])

    def test_follow_up_distinguishes_unavailable_evidence(self):
        previous = _run_without_rejection_file(self.ask, CASES["B"]["question"])
        result = report_follow_up("فقط موارد بدون دلیل را بگو", "B", previous["tool_trace"])
        self.assertIn("در دسترس نیست", result["answer"])
        self.assertFalse(result["tool_trace"])

    def test_annual_report_sums_each_stage_and_answers_in_scope(self):
        counts = count_reservations(ANNUAL_REPORT)
        for stage, count in counts.items():
            self.assertEqual(count, sum(count_reservations(run)[stage] for run in MONTH_REPORTS))
        answer = self.ask("چرا گزارش کل سال ۲۰۲۵ با سایت فرق دارد؟")
        self.assertEqual(answer["run_id"], ANNUAL_REPORT)
        self.assertEqual(answer["tool_trace"][0]["result"]["missing_count"], 50)
        self.assertTrue(answer["tool_trace"][-1]["result"]["reasons"])

    def test_all_monthly_reports_have_a_detectable_difference(self):
        for month in MONTH_REPORTS:
            stages = reservation_stages(month)
            self.assertNotEqual(stages["source"], stages["report"])
        march = reservation_stages("M03")
        self.assertEqual(len(march["source"]), len(march["report"]))
        july = self.ask("چرا گزارش ژوئیه با سایت فرق دارد؟")
        for evidence in ("نوع اتاق", "تاریخ ورود", "۲"):
            self.assertIn(evidence, july["answer"])

    def test_shared_source_reconciles_every_month_and_audit(self):
        daily = load_hotel_days()
        months = load_months(daily=daily)
        for month, summary in months.items():
            weeks = [summarize_days(daily, *period) for period in month_ranges(month)]
            for field in (*FIELDS, "remaining"):
                self.assertEqual(sum(getattr(week, field) for week in weeks), getattr(summary, field))
        with (DATA_DIR / BOOKINGS_FILE).open(newline="", encoding="utf-8") as file:
            hotel = {row["reservation_id"]: row for row in csv.DictReader(file)}
        for run, month in AUDIT_MONTHS.items():
            for rid in reservation_stages(run)["source"]:
                self.assertEqual(int(hotel[rid]["arrival"][5:7]), month)
                self.assertEqual(hotel[rid]["status"], "completed")
        self.assertNotIn("2001", hotel)
        for run, month in MONTH_REPORTS.items():
            expected = {rid for rid, row in hotel.items()
                        if int(row["arrival"][5:7]) == month and row["status"] == "completed"}
            self.assertEqual(reservation_stages(run)["source"], expected)

    def test_agent_resolves_report_by_month_name(self):
        result = self.ask("چرا گزارش سپتامبر با سایت فرق دارد؟")
        self.assertEqual(result["run_id"], "M09")
        self.assertIn("۳۰", result["answer"])
        self.assertIn("دادهٔ ارسالی گزارش", result["answer"])

    def ask(self, question, rid="E"):
        return run_agent(question, backend="offline", default_run_id=rid)

    def test_manager_answers(self):
        for rid, fragments in {
            "A": ("۴۰", "فهرست اولیه"), "B": ("۴۰", "تاریخ ورود خالی است"),
            "C": ("۱۱۲۰", "۲۰۰۱"), "D": ("هر سه مرحله",),
            "E": ("۴۰", "۲۰", "۱۲", "۸", "تاریخ ورود خالی است"),
        }.items():
            with self.subTest(report=rid):
                result = self.ask(CASES[rid]["question"])
                for text in fragments:
                    self.assertIn(text, result["answer"])
                self.assertEqual(check_evidence(rid, result["tool_trace"]), [])
                self.assertNotIn(".csv", result["answer"])

    def test_single_reservation_stages_and_missing_reasons(self):
        for rid, number, outcome in (("B", 1042, "تاریخ ورود خالی است"), ("B", 1001, "هر سه مرحله"),
                                     ("C", 2001, "در سایت رزرو سابقه ندارد"), ("E", 3101, "در فهرست اولیه"),
                                     ("E", 3094, "دلیلی ثبت نشده"), ("D", 9999, "پیدا نشد")):
            with self.subTest(rid=rid, number=number):
                self.assertIn(outcome, self.ask(f"چرا رزرو {number} در گزارش نیست؟", rid)["answer"])
        result = _run_without_rejection_file(self.ask, CASES["B"]["question"])
        self.assertIn("در دسترس نیست", result["answer"])
        self.assertNotIn("تاریخ ورود خالی است", result["answer"])

    def test_comparison_reasons_and_unsupported_questions(self):
        for term in ("فهرست اولیه", "فایل استخراج", "لیست اول"):
            result = self.ask(f"{term} یعنی چی؟")
            self.assertEqual(result["summary"]["title"], "فهرست اولیه")
            self.assertIn("از روی سایت", result["answer"])
            self.assertFalse(result["tool_trace"])
        pair = self.ask("بین فایل استخراج و گزارش نهایی چه اختلافی هست؟")
        self.assertEqual([s["tool"] for s in pair["tool_trace"]], ["compare_reservation_ids", "inspect_rejections"])
        self.assertIn("۸", pair["answer"])
        reasons = self.ask("دلایل رد رزروها چه بوده؟")
        self.assertEqual(reasons["tool_trace"][0]["tool"], "inspect_rejections")
        self.assertIn("۱۲", reasons["answer"])
        for q in ("درآمد هتل چقدر بوده؟", "چرا هوا سرده؟", "رزرو ۳۰۸۱ برای چه کسی است؟",
                  "رزرو ۳۰۸۱ و ۳۰۸۲ کجا ثبت شده؟"):
            self.assertEqual(self.ask(q)["tool_trace"], [])
        self.assertIn("۴۰", self.ask("چرا از ۱۲۰ رزرو ۸۰ تا به گزارش رسید؟")["summary"]["title"])
        found = self.ask("چرا رزرو ۱۰۰۱ رد شده؟", "D")
        self.assertIn("هر سه مرحله", found["answer"])
        self.assertIn("هیچ مورد ردی ثبت نشده", found["answer"])


if __name__ == "__main__":
    unittest.main()
