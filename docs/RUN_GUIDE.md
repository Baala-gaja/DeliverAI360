# DeliverAI 360

**An AI-powered Scrum Master & Release Intelligence Assistant.**

DeliverAI 360 connects to Jira, automatically detects blockers, risk, and
dependencies across a sprint, and produces a single Deployment Readiness
Score with a plain-language verdict (**Ready** / **Ready with Caution** /
**Not Ready**) - plus a dashboard, an Excel report, and a chat assistant to
ask follow-up questions about the sprint. It replaces the manual,
story-by-story Jira review a Scrum Master or Release Manager normally does
before every release with one repeatable, explainable pipeline.

This doc is the run guide: setup, commands, expected output, and
troubleshooting. For what every generated `.json` field means, see
[`DATA_FILES_GUIDE.md`](DATA_FILES_GUIDE.md).

---

## 1. Architecture, in one pass

```
Jira  --fetch_jira_data.py-->  structured_store.json
                                      |
                                      v
                              grouping_engine.py  --> grouped_backlog.json
                                      |
                                      v
                          risk_dependency_engine.py --> risk_report.json
                                      |
                                      v
                          llm_summary_engine.py  --> sprint_summary.json  (Claude API, or rule-based fallback)
                                      |
                                      v
                  regression_recommendation_engine.py --> regression_recommendations.json
                                      |
                                      v
                       deployment_readiness_engine.py --> deployment_readiness.json
                                      |
                        -------------------------------
                        |                             |
                        v                             v
              build_excel_report.py           build_dashboard.py
                        |                             |
                        v                             v
       DeliverAI360_Sample_Report.xlsx      dashboard.html / dashboard_details.html
                                                  / formulas_methodology.html
```

`orchestrator.py` runs every stage above in order with one command. Each
stage is its own script and can also be run standalone.

---

## 2. Prerequisites

- Python 3.10+ (also tested on 3.14)
- `pip install -r requirements.txt` (installs `requests`, `openpyxl`,
  `flask`; `anthropic` is optional - see step 4)
- A Jira Cloud site + API token, **only if** you want to pull live data (see
  step 3). You do **not** need this to run the pipeline against the sample
  data already included in this repo - see step 5.

---

## 3. Setup (only needed for live Jira data)

```bash
cp config.py.example config.py       # Windows: copy config.py.example config.py
```

Open the new `config.py` and fill in:

- `JIRA_EMAIL` - the email of the Jira account to log in as
- `JIRA_API_TOKEN` - create one at
  https://id.atlassian.com/manage-profile/security/api-tokens (not your
  account password)
- `JIRA_SITE` - your Jira Cloud hostname, e.g. `yourteam.atlassian.net`
- `JIRA_PROJECT_KEY` - your project's short code, e.g. `SCRUM`

`config.py` is gitignored - it never gets committed, and shouldn't be
shared or pasted anywhere.

---

## 4. Run it

**Full pipeline (recommended):**

```bash
python orchestrator.py
```

This runs fetch -> grouping -> risk detection -> AI summary -> regression
recommendation -> readiness scoring -> Excel report -> dashboard, then
starts the AI Scrum Master Assistant chat server in the background.

Useful flags:

```bash
python orchestrator.py --skip-fetch      # reuse the existing structured_store.json (no Jira call)
python orchestrator.py --skip-summary    # skip the Claude API call, use rule-based text
python orchestrator.py --stop-on-error   # abort on the first failed stage instead of degrading gracefully
python orchestrator.py --no-assistant    # don't start the chat server
```

**Optional - keep it live:**

```bash
python auto_refresh.py --interval 10     # re-runs orchestrator.py every 10 minutes
```

**Optional - AI chat assistant, standalone:**

```bash
python assistant_server.py
# then open http://127.0.0.1:5050
```

---

## 5. Run it with zero setup (no Jira account needed)

This repo ships with a full set of already-generated output files from a
real sample Jira project (`structured_store.json`, `grouped_backlog.json`,
`risk_report.json`, `sprint_summary.json`, `regression_recommendations.json`,
`deployment_readiness.json`, `DeliverAI360_Sample_Report.xlsx`,
`dashboard.html`). Two ways to reproduce the pipeline from a clean clone
without any Jira credentials at all:

- **Just open the output:** double-click `dashboard.html` - it's fully
  self-contained (data is embedded), no server needed.
- **Re-run the computation stages:** `python orchestrator.py --skip-fetch
  --skip-summary` regenerates every downstream file (grouping, risk,
  regression, readiness, Excel, dashboard) from the already-fetched
  `structured_store.json`, with no network calls at all. `orchestrator.py`
  is also written to degrade gracefully on its own: if `config.py` is
  missing or a network call fails, any stage that needs Jira/Claude falls
  back to reusing the last good output file already in this folder instead
  of aborting the whole run.
- **Rebuild `structured_store.json` itself from cached raw Jira responses:**
  `python offline_fetch.py` re-normalizes `raw_issues.json` (a saved
  snapshot of the sample project's real Jira API responses) with zero
  network calls.

---

## 6. Expected output

After `python orchestrator.py` finishes, you should see a pipeline summary
ending in something like:

```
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
Outputs are in: <this folder>
```

and these files updated in this folder: `structured_store.json`,
`grouped_backlog.json`, `risk_report.json`, `sprint_summary.json`,
`regression_recommendations.json`, `deployment_readiness.json`,
`DeliverAI360_Sample_Report.xlsx`, `structured_store.xlsx`,
`dashboard.html`, `dashboard_details.html`, `formulas_methodology.html`.

Open `dashboard.html` in a browser to see: the sprint selector, Sprint
Summary, Must Fix Before Deploy, Sprint Overview, Deployment Readiness
score + AI Recommendations, Priority breakdown, Bugs & Subtasks, Regression
Test Order, and the Epic Status Breakdown chart. Every Key/Title cell links
straight to the real Jira issue.

---

## 7. Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| `ModuleNotFoundError: No module named 'config'` | You haven't created `config.py` yet - see step 3, or just run with `--skip-fetch --skip-summary` (step 5) to skip needing it at all. |
| `ModuleNotFoundError: No module named 'requests'` (or `openpyxl`/`flask`) | Run `pip install -r requirements.txt`. |
| A pipeline stage prints `FAILED` but the run still finishes | Expected behavior - see step 5. Any stage that needs Jira/Claude network access falls back to the existing output file from a previous run rather than stopping the whole pipeline. Check the printed error for the specific reason (usually no network access to Jira/Anthropic from your machine). |
| Dashboard's "Sprint Summary" shows a "rule-based" badge instead of "AI-generated" | Expected when `ANTHROPIC_API_KEY` isn't set in `config.py`, or outbound network access to `api.anthropic.com` isn't available. The text is still accurate - it's computed directly from the same numbers, just without an LLM call. |
| "Scrum AI Assistant" button on the dashboard doesn't respond | The chat server isn't running. Run `python assistant_server.py` by hand, or check `assistant_server.log` for why the background auto-start (`orchestrator.py`) failed. |
| Dashboard shows stale data after a fresh Jira change | Click the Refresh button (re-runs the pipeline from the dashboard itself), or just re-run `python orchestrator.py`. |

---

## 8. Repo contents at a glance

- **Pipeline scripts** - `fetch_jira_data.py`, `grouping_engine.py`,
  `risk_dependency_engine.py`, `llm_summary_engine.py`,
  `regression_recommendation_engine.py`, `deployment_readiness_engine.py`,
  `build_excel_report.py`, `structured_store_to_excel.py`,
  `build_dashboard.py`, `orchestrator.py`, `auto_refresh.py`.
- **AI Assistant** - `assistant_server.py` (Flask server), `assistant.html`
  (chat UI), `ai_assistant_engine.py` (Q&A / draft-email / what-if logic).
- **One-off setup scripts** - `upload_to_jira.py`, `build_sample_new_sprints.py`,
  `offline_fetch.py`.
- **Sample data** - `sample_jira_test_data.csv` (100% synthetic, no real
  client/PHI data), `raw_issues.json` (cached raw Jira API responses for the
  same sample project).
- **Generated outputs** - every `.json`, the two `.xlsx` files, and the
  three `.html` dashboard pages. All safe to delete and regenerate.
- **Docs** - this file, `DATA_FILES_GUIDE.md` (field-by-field JSON
  reference), `DEFINITION_OF_DONE.md`, `COMPLIANCE_NOTE.md`.
- **Config** - `config.py.example` (template, commit this),
  `config.py` (your real credentials, gitignored, never commit this).

---

## 9. Security note

`config.py` holds a real Jira API token and is gitignored. Compiled
`__pycache__/*.pyc` files are also excluded, since Python bakes string
constants (including secrets from imported modules) directly into
bytecode - tracking `__pycache__` in git can leak credentials even when the
source file itself is correctly gitignored. If you ever `pip install`
anything or run any script, delete your local `__pycache__` folders before
committing, or just trust the `.gitignore` in this repo to keep them out
going forward.
