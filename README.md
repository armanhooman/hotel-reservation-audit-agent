# Hotel Reservation Audit Agent

[![Tests](https://github.com/armanhooman/hotel-reservation-audit-agent/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/armanhooman/hotel-reservation-audit-agent/actions/workflows/tests.yml)

A Persian-language Streamlit application that helps a hotel manager trace reservations from the booking site through the initial export to the final report. A local Qwen model chooses audit tools, reads their results, and decides whether to investigate further.

[Watch the 1:45 demo](docs/media/demo.mp4) · [Inspect the recorded tool calls](Model-Decision-Evidence.json) · [Run locally](#run-locally)

![Hotel reservation dashboard showing July 2025, with 624 reservations on the site, 624 in the initial export, and 610 in the manager report](docs/media/july-overview.png)

## What it does

- **Audit a report.** Compare reservation IDs at each stage, locate missing and unexpected records, and look up recorded rejection reasons.
- **Follow up on the evidence.** Trace one booking, filter the last audit to cases without a recorded reason, and export the relevant rows as CSV.
- **Review hotel performance.** Compare months and weeks using completed bookings, cancellations, remaining capacity, and total capacity. View the annual chart and export the comparison tables.

The included dataset is synthetic and represents one 36-room hotel in 2025. The interface and example questions are in Persian. The dashboard supports light and dark themes.

## How the agent works

```mermaid
flowchart LR
    Manager["Manager asks a question"] --> UI["Streamlit resolves the report"]
    UI --> Model["Qwen selects an action"]
    Model -->|"Tool call"| Validate["Validate tool, arguments and report"]
    Validate -->|"Valid request"| Tools["Python tools read CSV evidence"]
    Tools -->|"Result linked by call ID"| Model
    Model -->|"No further tool calls"| Verify["Check evidence coverage"]
    Verify -->|"Sufficient evidence"| Answer["Render the report and tool trace"]
    Verify -.->|"Incomplete investigation"| Fallback["Rule-based fallback"]
    UI -.->|"Local model unavailable"| Fallback
    Fallback --> Answer
```

In the reservation audit, Qwen can call `count_reservations`, `compare_reservation_ids`, or `inspect_rejections`. Each tool result is sent back to the model with the matching call ID. When a comparison finds missing IDs between the export and the final report, the model can request the rejection log for that specific set. The app builds the final Persian response from the returned evidence and labels the route used.

### One question, two model decisions

The recorded Ollama test asked the model to compare the initial list with the manager report and investigate reasons if bookings were missing.

| Report | Comparison result | Qwen’s next decision |
| --- | --- | --- |
| July 2025 | 14 missing | Requested `inspect_rejections` in the next turn. The tool found 8 undefined room types, 4 missing arrival dates, and 2 cases without a logged reason. |
| Training report D | 0 missing and 0 unexpected | Finished after reading the comparison result. |

![July audit tool trace showing Qwen requesting the comparison and then the recorded rejection reasons](docs/media/july-tool-trace.png)

The March sample also shows why the system compares IDs. All three lists contain 460 reservations, but the final report is missing three IDs and contains three unexpected ones.

## Run locally

**Requirements:** Python 3.10+ and [Ollama](https://ollama.com/download) for the live model. The Streamlit dashboard connects to Ollama on `127.0.0.1:11434`. Local mode requires no OpenAI API key.

```bash
git clone https://github.com/armanhooman/hotel-reservation-audit-agent.git
cd hotel-reservation-audit-agent
python -m venv .venv
```

Activate the environment with `.\.venv\Scripts\Activate.ps1` in Windows PowerShell or `source .venv/bin/activate` in macOS/Linux.

```bash
python -m pip install -r requirements.txt
ollama pull qwen3:4b-instruct
python -m streamlit run app.py
```

Open the local address printed by Streamlit, usually `http://localhost:8501`. If Ollama is installed but its server is stopped, open the Ollama desktop app or run `ollama serve` in a separate terminal. If the model or server is unavailable, the dashboard can still run supported rule-based checks.

**Try the demo:** Select **July 2025** in the audit tab and ask `فهرست اولیه و گزارش مدیر را مقایسه کن. اگر رزروی جا افتاده، دلیلش را پیدا کن. اگر هیچ رزروی جا نیفتاده، بررسی را تمام کن.` Open the tool trace below the result. Enable the training reports in the report selector and try the same question on **D**.

## Tests and recorded results

GitHub Actions runs the unit and dashboard tests, evidence scenarios, and free-form questions in offline mode on pushes and pull requests targeting `main`. The offline checks run without Ollama or an API key. Use the Ollama commands below to reproduce the live model checks locally.

```bash
python -m unittest -q
python -X utf8 evaluate_agent.py --backend offline
python -X utf8 evaluate_agent.py --backend ollama
python -X utf8 evaluate_agent.py --backend ollama --paraphrases
python -X utf8 evaluate_agent.py --backend ollama --model-decisions
```

| Check | Recorded result |
| --- | --- |
| Program and dashboard tests | 16/16 passed |
| Evidence scenarios with Ollama | 8/8 passed |
| Free-form Persian questions with Ollama | 14/14 passed the report, tool, and evidence checks |
| Live tool-decision branches | 2/2 completed by Qwen |

For the 14 free-form questions, six completed with tools requested by the model, five used rule-based fallback, and three used direct lookup or required no tool. These checks cover report selection, tool use, and evidence. Rejection reasons are limited to what was recorded in the source data.

## Project layout

| Path | Role |
| --- | --- |
| `app.py` | Streamlit dashboard, evidence views, and CSV downloads |
| `agent.py` | Model tool loop, argument validation, audit fallback, and follow-ups |
| `count_reservations.py` | ID comparisons, booking lookup, and rejection-log tools |
| `reservation_answers.py` | Persian answers built from tool evidence |
| `monthly_bookings.py`, `monthly_agent.py`, `weekly_agent.py` | Monthly and weekly summaries and performance questions |
| `data/`, `static/` | Synthetic CSV fixtures, styles, and Persian font |
| `test_dashboard.py`, `evaluate_agent.py` | Offline tests and live Ollama evaluation |

<details>
<summary>More screenshots</summary>

![Annual chart comparing completed and cancelled reservations across all twelve months](docs/media/monthly-chart.png)

![Weekly performance table in dark mode](docs/media/weekly-dark.png)

</details>
