<div align="center">

# 🤖 DeliverAI 360

### AI Scrum Master & Release Intelligence Assistant

**Connects to Jira → finds blockers, risks and dependencies → gives one explainable Deployment Readiness Score.**

<br/>

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=for-the-badge&logo=python&logoColor=white)
![Jira](https://img.shields.io/badge/Jira%20Cloud-REST%20API-0052CC?style=for-the-badge&logo=jira&logoColor=white)
![Claude](https://img.shields.io/badge/Claude%20API-AI%20Summaries-D97757?style=for-the-badge&logo=anthropic&logoColor=white)
![Flask](https://img.shields.io/badge/Flask-Chat%20Assistant-000000?style=for-the-badge&logo=flask&logoColor=white)
![Chart.js](https://img.shields.io/badge/Chart.js-Dashboard-FF6384?style=for-the-badge&logo=chartdotjs&logoColor=white)
![Excel](https://img.shields.io/badge/openpyxl-Excel%20Report-217346?style=for-the-badge&logo=microsoftexcel&logoColor=white)

![Hackathon](https://img.shields.io/badge/CitiusTech%20AI%20Hackathon%202026-Hackcelerate-6C47FF?style=flat-square)
![Data](https://img.shields.io/badge/data-100%25%20synthetic-2EA44F?style=flat-square)
![Status](https://img.shields.io/badge/pipeline-9%20stages%20%E2%80%A2%20one%20command-informational?style=flat-square)

<br/>

<img src="docs/screenshots/01-sprint-overview.png" alt="DeliverAI 360 Sprint Dashboard" width="900"/>

</div>

---

## 📌 Table of contents

- [The problem](#-the-problem)
- [The solution](#-the-solution)
- [Key features](#-key-features)
- [How it works](#%EF%B8%8F-how-it-works)
- [Sample result](#-sample-result)
- [Screenshots](#%EF%B8%8F-screenshots)
- [Quick start](#-quick-start)
- [Run with live Jira](#-run-with-live-jira)
- [Outputs](#-outputs)
- [Project structure](#-project-structure)
- [Responsible AI & data](#%EF%B8%8F-responsible-ai--data)
- [Documentation](#-documentation)
- [Author](#-author)

---

## ❗ The problem

Before every release, a Scrum Master or Release Manager opens Jira and reviews the sprint **story by story** — status, priority, linked issues, what's blocked, what depends on what — and then makes a gut-feel call on whether it's safe to ship.

It is **slow**, **inconsistent** between people, and easy to miss a blocker that is quietly holding up three other stories.

## ✅ The solution

DeliverAI 360 turns that manual review into **one repeatable, explainable pipeline**:

> **Jira data in → risk & dependency analysis → Deployment Readiness Score (0–100) → clear verdict + what to fix first**

| Verdict | Score | Meaning |
|:--|:--:|:--|
| 🟢 **Ready** | 80 – 100 | All key checks passed |
| 🟡 **Ready with Caution** | 50 – 79 | Minor risks flagged |
| 🔴 **Not Ready** | below 50 | Blocking issues found |

---

## ✨ Key features

| | Feature | What it does |
|:--:|:--|:--|
| 🔌 | **Live Jira integration** | Pulls stories, bugs and subtasks with real Components, Epics, Parent and Issue Links over the Jira REST API |
| 🧩 | **Risk & dependency engine** | Detects blocked work, **cascading blockers**, unmet, circular and cross-module dependencies, and risk-scores every story |
| 📊 | **Deployment Readiness Score** | Additive, fully traceable 0–100 score — for the whole release **and per module** |
| 🛠️ | **Must Fix Before Deploy** | A ranked action list: unblock these first, resolve these critical stories, regression-test these modules |
| 🧪 | **Regression test order** | Tells QA which modules to test first and why |
| ✍️ | **AI-written summaries** | Claude writes the Sprint Summary, Risk Summary and Recommendations in plain English |
| 💬 | **"Sam" — AI Scrum Master chat** | Ask questions about any sprint or story, draft a status email, or run **what-if** checks ("what if SCRUM-232 moves to Done?") |
| 🖥️ | **Self-contained dashboard** | One HTML file — no server needed — with charts, drill-downs and links straight to each Jira ticket |
| 📑 | **Excel report** | Auto-generated multi-sheet workbook for sharing |
| 🔄 | **Auto-refresh** | Re-runs the pipeline on a timer and highlights what's **new since the last refresh** |
| 🛡️ | **Graceful fallback** | No network or no API key? Every stage falls back to the last good output or rule-based text — it never breaks or invents a score |

---

## ⚙️ How it works

```mermaid
flowchart TD
    J[("🗂️ Jira Cloud<br/>REST API")] --> F["fetch_jira_data.py<br/><i>fetch & normalize</i>"]
    F --> S[(structured_store.json)]
    S --> G["grouping_engine.py<br/><i>by module & priority</i>"]
    S --> R["risk_dependency_engine.py<br/><i>blockers & dependencies</i>"]
    G --> L["llm_summary_engine.py<br/><i>Claude API / rule-based</i>"]
    R --> L
    R --> RG["regression_recommendation_engine.py<br/><i>test order</i>"]
    S --> D
    R --> D["deployment_readiness_engine.py<br/><i>0–100 score & verdict</i>"]
    RG --> D
    D --> X["build_excel_report.py"]
    D --> B["build_dashboard.py"]
    L --> B
    X --> XO[/"📑 Excel report"/]
    B --> BO[/"🖥️ dashboard.html"/]
    D --> A["💬 assistant_server.py<br/><i>Sam chat · 127.0.0.1:5050</i>"]

    classDef ai fill:#FDF0EA,stroke:#D97757,color:#000;
    classDef out fill:#EAF6EC,stroke:#2EA44F,color:#000;
    class L,A ai;
    class XO,BO out;
```

`orchestrator.py` runs all **9 stages in order with one command**. Each stage is its own single-purpose script with one input file and one output file, so any stage can also be run on its own.

> **Design principle:** every number — risk scores, blocker counts, the readiness score — comes from **deterministic, rule-based logic** over real Jira fields. Claude is used **only** for the plain-English narrative on top. If the AI call fails, a rule-based fallback writes equivalent text from the same numbers.

### How the score is calculated

```text
Readiness = 100
          − blocked work penalty
          − cascading blockers penalty
          − unmet dependencies penalty
          − critical-priority-at-risk penalty
```

Full formulas: open [`formulas_methodology.html`](formulas_methodology.html) after downloading the repo.

---

## 📈 Sample result

Result from the included sample Jira project (5 sprints · **194 stories · 41 bugs · 124 subtasks**):

<table>
<tr>
<td width="45%" align="center">

### 🔴 43 / 100
**Not Ready**

22 of 194 stories Blocked (11%)<br/>
5 cascading blockers<br/>
8 unmet dependencies<br/>
15 cross-module dependencies

</td>
<td width="55%">

| Deduction | Points |
|:--|--:|
| Blocked work | −5.7 |
| Cascading blockers | −30 |
| Unmet dependencies | −1.2 |
| Critical priority at risk | −20 |
| **Total** | **−56.9** |

</td>
</tr>
</table>

| Module | Score | Verdict |
|:--|:--:|:--|
| Data Pipeline | 43 | 🔴 Not Ready |
| Backend | 49 | 🔴 Not Ready |
| QA | 64 | 🟡 Ready with Caution |
| Dashboard | 84 | 🟢 Ready |
| LLM Integration | 85 | 🟢 Ready |
| DevOps | 87 | 🟢 Ready |
| Reporting | 89 | 🟢 Ready |

**Must fix before deploy:** unblock SCRUM-232 and SCRUM-233 (each blocks 2 stories) → resolve 5 highest-priority blocked stories → regression-test 6 modules.

---

## 🖼️ Screenshots

<table>
<tr>
<td><img src="docs/screenshots/02-readiness-score.png" alt="Deployment Readiness Score"/><p align="center"><b>Deployment Readiness Score & priority breakdown</b></p></td>
<td><img src="docs/screenshots/03-epic-status.png" alt="Epic Status Breakdown"/><p align="center"><b>Epic status breakdown</b></p></td>
</tr>
<tr>
<td><img src="docs/screenshots/04-bugs-regression.png" alt="Bugs, Subtasks and Regression Order"/><p align="center"><b>Bugs & subtasks · regression test order</b></p></td>
<td><img src="docs/screenshots/05-epic-health.png" alt="Epic Health Snapshot"/><p align="center"><b>Epic health snapshot</b></p></td>
</tr>
<tr>
<td colspan="2"><img src="docs/screenshots/06-full-backlog.png" alt="Full Backlog"/><p align="center"><b>Full backlog — ticket-level detail</b></p></td>
</tr>
</table>

---

## 🚀 Quick start

**No Jira account needed** — the repo includes a full sample dataset and its outputs.

```bash
git clone https://github.com/Baala-gaja/DeliverAI360.git
cd DeliverAI360
pip install -r requirements.txt

# Re-run every calculation stage from the saved sample data (no network calls)
python orchestrator.py --skip-fetch --skip-summary
```

Then **double-click `dashboard.html`** — it's fully self-contained.

> 💡 Just want to look? Download the repo and open `dashboard.html` directly — no install at all.

Rebuild the normalized data itself from the saved raw Jira responses:

```bash
python offline_fetch.py
```

---

## 🔌 Run with live Jira

```bash
# Windows: copy config.py.example config.py
cp config.py.example config.py
```

Fill in `config.py`:

| Setting | Example |
|:--|:--|
| `JIRA_EMAIL` | the Jira account email |
| `JIRA_API_TOKEN` | create at [id.atlassian.com → API tokens](https://id.atlassian.com/manage-profile/security/api-tokens) |
| `JIRA_SITE` | `yourteam.atlassian.net` |
| `JIRA_PROJECT_KEY` | `SCRUM` |
| `ANTHROPIC_API_KEY` | *optional* — for AI-written summaries (`pip install anthropic`) |

```bash
python orchestrator.py                 # full pipeline + starts the chat assistant
```

| Command | What it does |
|:--|:--|
| `python orchestrator.py --skip-fetch` | Reuse saved data, no Jira call |
| `python orchestrator.py --skip-summary` | Skip Claude, use rule-based text |
| `python orchestrator.py --stop-on-error` | Stop at the first failed stage |
| `python orchestrator.py --no-assistant` | Don't start the chat server |
| `python auto_refresh.py --interval 10` | Re-run everything every 10 minutes |
| `python assistant_server.py` | Start **Sam** → open http://127.0.0.1:5050 |

Expected finish:

```text
Pipeline summary
  Integration + Data Layer (fetch & normalize)   OK
  Grouping Engine                                OK
  Risk & Dependency Detection                    OK
  LLM API Summary Generation                     OK
  Regression Recommendation Engine               OK
  Deployment Readiness Scoring                   OK
  Auto-Generated Report (Excel)                  OK
  Raw Backlog Export (Excel)                     OK
  Web Dashboard (HTML)                           OK

Final deployment readiness: 43/100 - Not Ready
```

> 🔒 `config.py` is git-ignored and must never be committed. Also keep `__pycache__/` out of commits — Python bakes config values into `.pyc` files.

---

## 📦 Outputs

| File | Description |
|:--|:--|
| 🖥️ `dashboard.html` | Main dashboard: readiness score, Must Fix list, Sprint Summary, AI recommendations, priority & epic charts, regression order |
| 🔎 `dashboard_details.html` | Full backlog with ticket-level drill-down |
| 📐 `formulas_methodology.html` | Every formula explained |
| 📑 `DeliverAI360_Sample_Report.xlsx` | Multi-sheet Excel report |
| 📄 `structured_store.xlsx` | One-sheet raw backlog export |
| 🧾 `*.json` | `structured_store` → `grouped_backlog` → `risk_report` → `sprint_summary` → `regression_recommendations` → `deployment_readiness` |

Field-by-field reference: [`docs/DATA_FILES_GUIDE.md`](docs/DATA_FILES_GUIDE.md)

---

## 🗂️ Project structure

```text
DeliverAI360/
├── orchestrator.py                     # ▶ runs the whole pipeline
├── fetch_jira_data.py                  # 1  Jira → structured_store.json
├── grouping_engine.py                  # 2  group by module / priority
├── risk_dependency_engine.py           # 3  blockers, dependencies, risk scores
├── llm_summary_engine.py               # 4  Claude summaries (rule-based fallback)
├── regression_recommendation_engine.py # 5  regression test order
├── deployment_readiness_engine.py      # 6  0–100 score, verdict, Must Fix list
├── build_excel_report.py               # 7  Excel report
├── structured_store_to_excel.py        # 8  raw backlog export
├── build_dashboard.py                  # 9  HTML dashboard pages
├── auto_refresh.py                     #    re-run on a timer
│
├── assistant_server.py                 # 💬 Sam — Flask chat server
├── ai_assistant_engine.py              #    Q&A · draft email · what-if
├── assistant.html                      #    chat UI
├── verify_ai_assistant.py              #    assistant check
│
├── upload_to_jira.py                   # 🛠 seed sample data into Jira (manual)
├── build_sample_new_sprints.py         #    preview upcoming sprints
├── offline_fetch.py                    #    rebuild data with no network
├── build_evidence_doc.py               #    screenshot evidence doc
│
├── sample_jira_test_data.csv           # 🧪 100 synthetic stories
├── raw_issues.json                     #    cached Jira API responses
├── config.py.example                   # 🔒 credential template
├── requirements.txt
│
├── dashboard.html · dashboard_details.html · formulas_methodology.html
├── DeliverAI360_Sample_Report.xlsx · structured_store.xlsx · *.json
│
└── docs/
    ├── RUN_GUIDE.md                    # setup, commands, troubleshooting
    ├── DATA_FILES_GUIDE.md             # every output field explained
    ├── DEFINITION_OF_DONE.md           # hackathon checklist + demo script
    ├── COMPLIANCE_NOTE.md              # data handling & human oversight
    ├── DeliverAI360_Presentation.pptx  # hackathon deck
    └── screenshots/
```

---

## 🛡️ Responsible AI & data

- **100% synthetic data** — no real client data, PII or PHI.
- **Decision support, not an autonomous gate** — a human Scrum Master / Release Manager makes the final call. The tool cannot trigger, block or approve a deployment.
- **No made-up numbers** — the AI only writes narrative over pre-computed scores; a rule-based fallback keeps it working offline.
- **Local-only chat server** on `127.0.0.1:5050`.
- **No automatic Jira writes** — `upload_to_jira.py` is run by hand only to seed the sample project.

More: [`docs/COMPLIANCE_NOTE.md`](docs/COMPLIANCE_NOTE.md)

---

## 📚 Documentation

| Doc | What's inside |
|:--|:--|
| [Run Guide](docs/RUN_GUIDE.md) | Setup, every command, expected output, troubleshooting |
| [Data Files Guide](docs/DATA_FILES_GUIDE.md) | What every JSON field means |
| [Definition of Done](docs/DEFINITION_OF_DONE.md) | Hackathon requirements mapped to evidence, 90-second demo script |
| [Compliance Note](docs/COMPLIANCE_NOTE.md) | Data handling, human oversight, safety |
| [Presentation](docs/DeliverAI360_Presentation.pptx) | Hackathon slide deck |

---

## 👤 Author

**Baala Gajakreedan L** — Senior QA Data Engineer · ETL Testing · SQL · Data Validation · learning AI & automation

[![GitHub](https://img.shields.io/badge/GitHub-Baala--gaja-181717?style=flat-square&logo=github)](https://github.com/Baala-gaja)
[![LinkedIn](https://img.shields.io/badge/LinkedIn-Baala%20Gajakreedan%20L-0A66C2?style=flat-square&logo=linkedin)](https://www.linkedin.com/in/baala-gajakreedan-l-229677315)

Built for the **CitiusTech AI Hackathon 2026 — Hackcelerate** · Team DeliverAI360 – Scrum Master Assistant

<div align="center">

⭐ If you find this useful, consider starring the repo!

</div>
