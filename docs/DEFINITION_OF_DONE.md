# Definition of Done - Evidence Checklist

This maps DeliverAI 360's actual build to the hackathon's mandatory
submission requirements and judging criteria, with exactly where in this
repo the evidence lives.

## Mandatory submission components

| Requirement | Status | Where it is |
|---|---|---|
| Repository/ZIP (all code, `config.py` template, prompts) | Done | Every `.py` file in this folder; `config.py.example` is the credential-free template; real `config.py` is gitignored and excluded. |
| README run doc | Done | `README.md` - prerequisites, setup, run commands, expected output, troubleshooting. |
| Definition-of-Done evidence | Done | This file. |
| Sample data pack (synthetic, no real client/PHI data) | Done | `sample_jira_test_data.csv` (100 synthetic rows) + `raw_issues.json` (cached raw Jira responses for the same synthetic project). See `COMPLIANCE_NOTE.md` for the no-PHI statement. |
| Demo script/video | Pending | Script drafted (see below) - record when ready. |
| Output artifacts (generated files + screenshots) | Done | `dashboard.html`, `dashboard_details.html`, `formulas_methodology.html`, `DeliverAI360_Sample_Report.xlsx`, `structured_store.xlsx`, plus every intermediate `.json`. Take screenshots of the dashboard as backup evidence before recording. |
| Compliance note (safety, human review, data handling) | Done | `COMPLIANCE_NOTE.md`. |

## What judges evaluate, mapped to this build

| Criterion | Evidence in this project |
|---|---|
| **Functional completeness** (works end-to-end) | `python orchestrator.py` runs all 9 pipeline stages in one command and prints a pass/fail summary per stage; see README section 6 for the exact expected output. Reproducible with zero Jira setup via `--skip-fetch --skip-summary` (README section 5). |
| **Agent design quality** (clean, modular structure) | Each pipeline stage is its own single-purpose script with one clear input file and one clear output file (see the architecture diagram in `README.md`); `orchestrator.py` composes them without duplicating any logic. Risk scoring, regression prioritization, and readiness scoring are each isolated in their own engine module and independently testable/runnable. |
| **Business value** (real industry use case) | Automates the manual, story-by-story Jira review a Scrum Master/Release Manager does before every sprint release, replacing gut-feel judgment with a consistent, explainable 0-100 Deployment Readiness Score and a ranked Must-Fix-Before-Deploy list. |
| **Innovation** (not just a prompt wrapper) | The core Deployment Readiness Score, cascading-blocker detection, cross-module dependency analysis, and regression test ordering are all deterministic algorithms over real Jira data (dependency graph traversal, additive risk scoring) - they work with or without an LLM. The Claude API is used only for the narrative layer (Sprint Summary / Risk Summary / Recommendations text) on top of numbers that are already fully computed; if the LLM call fails, a rule-based fallback produces equivalent text from the same numbers, so the product never silently breaks or fabricates a score. |
| **Demo quality** | Demo script below; dashboard is a single self-contained HTML file, easy to screen-share or screenshot. |
| **Reproducibility** (judge can run it from repo + README alone) | See README sections 4-5. The pipeline runs from a clean clone with no Jira account at all, using the committed sample outputs; `python orchestrator.py` from scratch also degrades gracefully (reuses last good output) if a judge's environment has no outbound network access to Jira/Anthropic. |
| **Safety/compliance** (no real PHI, human oversight) | See `COMPLIANCE_NOTE.md`. All data is synthetic. The dashboard is a decision-support tool, not an autonomous release gate - a human Scrum Master/Release Manager still makes the final call. |

## Demo script (spoken, ~90 seconds)

> Hi, I'm [Name], presenting DeliverAI 360 - an AI-powered Scrum Master and
> Release Intelligence Assistant.
>
> The problem we're solving: Scrum Masters and Release Managers today
> manually review Jira sprints - checking status, priority, and
> dependencies story by story - to decide if a release is ready. This is
> slow and inconsistent.
>
> Our solution connects directly to Jira, automatically detects risk,
> blockers, and dependencies, and generates a single Deployment Readiness
> Score with a clear verdict - Ready, Ready with Caution, or Not Ready.
>
> Let me show you it running live. [Run `python orchestrator.py` on
> screen.] This pulls data from Jira, normalizes it, runs our risk and
> dependency engines, generates an AI summary using Claude, and builds our
> dashboard - all in under a minute.
>
> Here's the dashboard. [Walk through it.] At the top, we see our Readiness
> Score. Below that, the Must Fix Before Deploy list - specific stories
> blocking this release, and our AI Recommendations for what to do about
> it. Here's our risk breakdown - blocked work, cascading blockers, and
> dependencies, all traced back to real Jira fields like Status and Linked
> Issues. Every key and title links straight back to the real Jira ticket.
>
> This significantly reduces the manual effort a Scrum Master spends before
> every release, and gives a consistent, explainable readiness assessment
> instead of a gut-feel judgment.
>
> Thank you for watching - happy to answer any questions.

## Remaining actions before submission

1. Record the demo video using the script above.
2. Take clean screenshots of `dashboard.html` (main view, Must Fix panel,
   Deployment Readiness + AI Recommendations, Epic Status Breakdown chart)
   as backup evidence, in case a judge can't run the live demo.
3. Zip the repo for submission **excluding** `config.py` (already
   gitignored) and `__pycache__/` - see `COMPLIANCE_NOTE.md` for why that
   matters here specifically.
