# DeliverAI 360 - Data Files Guide

This project produces several `.json` files as it runs through its pipeline
(see `orchestrator.py` for the full run order). JSON files can't hold code
comments, so this doc explains what each one is for and what every field
means - the plain-language companion to the `.json` files themselves.

Pipeline order: `structured_store.json` -> `grouped_backlog.json` ->
`risk_report.json` -> `sprint_summary.json` -> `regression_recommendations.json`
-> `deployment_readiness.json`. Each file after the first is built from the
one(s) before it.

---

## structured_store.json

Produced by: `fetch_jira_data.py`
Purpose: the raw, normalized list of every story in the sprint - the single
source of truth every other file and script reads from.

Top-level fields:

- `project_key` - the Jira project code (e.g. `"SCRUM"`).
- `sprint` - the sprint name this data covers (e.g. `"SCRUM Sprint 1"`).
- `record_count` - how many stories are in the `stories` list.
- `stories` - the list of stories (Story issue type only - see `bugs` and
  `subtasks` below for the other two issue types this same file now carries).
  Each story object has:
  - `jira_key` - the issue's Jira key (e.g. `"SCRUM-42"`).
  - `issue_type` - `"Story"`, `"Bug"`, or `"Subtask"` (read straight from
    Jira's own `issuetype` field).
  - `title` - the story's summary/title text.
  - `module` - which product area/feature this story belongs to (e.g.
    `"Dashboard"`, `"Billing"`). Preferred source: Jira's real `Components`
    field, if set. Falls back to a module-name Jira label (e.g.
    `"Login-and-Auth"`) for older bulk-created issues, then to the original
    CSV as a last resort - see `derive_module()` in `fetch_jira_data.py`.
  - `epic_key` / `epic_name` - the Epic this issue belongs to, read from
    Jira's real `Parent` field (only populated when the parent is genuinely
    an Epic - a Subtask's parent Story/Bug is NOT an Epic, see `parent_key`
    below).
  - `parent_key` / `parent_summary` - for a Subtask, its immediate parent
    Story/Bug (key + title). `null` for Stories/Bugs.
  - `labels` - Jira labels attached to the issue (usually just the module
    name, with spaces/`&` replaced so it's a valid label).
  - `priority` - `"Highest"`, `"High"`, `"Medium"`, or `"Low"`.
  - `status` - `"To Do"`, `"In Progress"`, `"In Review"`, `"Done"`, or
    `"Blocked"`.
  - `story_points` - the estimated effort/size (a number, or `null` if
    unestimated).
  - `sprint_name` / `sprint_id` - which Jira Sprint this story is in.
  - `assignee` - the real Jira assignee's display name, if the issue has one
    set in Jira (often `null` in this sample data).
  - `csv_assignee_hint` - the assignee name from the original CSV (used as a
    fallback/reference since the sample Jira issues aren't actually assigned).
  - `dependencies` - a list of other `jira_key`s this story depends on (it
    can't really be considered done until those are). Preferred source: real
    Jira Issue Links ("is blocked by" / "depends on"). Falls back to the
    original CSV for older issues that predate real issue links - see
    `dependencies_source` below.
  - `dependencies_source` - `"jira_links"`, `"csv_backfill"`, or `"none"` -
    tells you exactly where the `dependencies` list above came from, so you
    can tell real Jira data from the CSV workaround at a glance.
  - `web_url` - a direct link to open the issue in Jira.
- `bugs` / `subtasks` - fetched and normalized exactly the same way as
  `stories` (same fields, same shape), but kept in their own top-level lists
  instead of being folded into `stories`. This is deliberate: every
  calculation engine (grouping, risk, regression, readiness) and every
  Story-based dashboard card was built and tested against Story-only data,
  so keeping Bugs/Subtasks separate means "Total Stories" and every formula
  on the dashboard stays exactly what it says - Story counts only. The
  dashboard's own "Bugs & Subtasks" panel (built by `build_dashboard.py`)
  reads these two lists directly to show them without touching any
  Story-based number.

---

## new_since_last_fetch.json

Produced by: `fetch_jira_data.py` (written every run, alongside
`structured_store.json`)
Purpose: answers "did anyone add anything to Jira since the last time I
fetched?" - diffs this run's fetched issues (Stories + Bugs + Subtasks)
against the previous run's `structured_store.json` and lists exactly what's
new, with full details (module, priority, status, points, sprint) so nobody
has to eyeball the whole dashboard to find a mid-sprint addition. Read by
`build_dashboard.py` and shown in the "New Since Last Refresh" panel at the
top of the dashboard.

Fields:

- `checked_at` - when this comparison was run.
- `baseline_established` - `true` only on the very first run ever (no
  previous `structured_store.json` existed yet to compare against) - in
  this case `new_issues` is intentionally left empty rather than reporting
  every fetched issue as "new".
- `new_count` - how many issues are new since the last fetch.
- `new_issues` - the full issue objects (same shape as a `stories`/`bugs`/
  `subtasks` entry above) for just the new ones.

---

## grouped_backlog.json

Produced by: `grouping_engine.py` (reads `structured_store.json`)
Purpose: the same 100 stories, pre-grouped by module and by priority, plus
sprint-wide rollup numbers - so later stages/dashboards don't have to
re-scan the raw story list themselves.

Top-level fields:

- `rollups` - sprint-wide totals:
  - `total_stories` / `total_points` - counts across the whole sprint.
  - `status_breakdown` - how many stories are in each status.
  - `points_by_status` - story points broken down by status.
  - `modules_with_blocked_work` - modules that have at least one Blocked
    story, ranked by what fraction of their stories are Blocked
    (`blocked_ratio`).
- `by_module` - one entry per module, each with `story_count`,
  `total_points`, `priority_breakdown`, `status_breakdown`, `blocked_count`,
  `stories_with_dependencies`, and the full list of that module's stories.
- `by_priority` - the same idea, but grouped by priority level instead of
  module.

---

## risk_report.json

Produced by: `risk_dependency_engine.py` (reads `structured_store.json`)
Purpose: analyzes the `dependencies` field on every story to surface risk
that a simple status count would hide.

Top-level fields:

- `summary` - headline counts: `stories_with_dependencies`,
  `cascading_blocker_count`, `unmet_dependency_count`,
  `circular_dependency_count`, `self_referential_dependency_count`,
  `cross_module_dependency_count`, and `top_risk_score`.
- `cascading_blockers` - Blocked stories that other stories depend on (fixing
  these unblocks the most downstream work first). Each entry lists
  `blocks_count` and `blocks` (the keys waiting on it).
- `unmet_dependencies` - stories that aren't Done yet, where at least one of
  their own dependencies also isn't Done - meaning their Jira status may look
  further along than it really is.
- `circular_dependencies` - genuine dependency loops (A depends on B depends
  on ... depends on A).
- `self_referential_dependencies` - a data-quality flag: stories that
  mistakenly list themselves as their own dependency (not a real circular
  dependency, just bad source data worth cleaning up in Jira).
- `cross_module_dependencies` - dependencies that cross module boundaries,
  meaning unblocking them needs coordination between different owners/teams.
- `risk_scored_stories` - every story involved in a dependency, ranked by a
  simple additive `risk_score` (higher = riskier). See
  `risk_dependency_engine.py`'s `score_story()` function for exactly how the
  score is calculated.

---

## sprint_summary.json

Produced by: `llm_summary_engine.py` (reads `grouped_backlog.json` and
`risk_report.json`, and calls the Claude API to write the text)
Purpose: turns all the structured numbers above into plain-English text a
Scrum Master or Release Manager can read in seconds.

Fields:

- `project_key` / `sprint` / `model` - which project/sprint this covers and
  which AI model wrote the summary.
- `sprint_summary` - a 3-5 sentence executive summary of the sprint's overall
  health (this is the field the dashboard displays in its "Sprint Summary"
  panel, as bullet points).
- `module_summaries` - one 1-2 sentence summary per module.
- `risk_summary` - a short narrative pulling together the cascading
  blockers, unmet dependencies, and cross-module risk into something
  actionable.
- `recommendations` - 3-5 short, concrete suggested next actions, ranked by
  impact.

---

## regression_recommendations.json

Produced by: `regression_recommendation_engine.py` (reads
`structured_store.json` and `risk_report.json`)
Purpose: answers "what should QA regression-test this sprint, and in what
order?"

Fields:

- `priority_test_order` - module names, ordered from most to least urgent to
  regression-test.
- `modules` - one entry per module:
  - `regression_priority` - `"High"`, `"Medium"`, or `"Low"`.
  - `score` - the raw numeric score behind that priority label.
  - `changed_story_count` / `changed_stories` - stories that reached Done or
    In Review this sprint (their code actually changed, so it's a release
    candidate needing verification).
  - `impacted_modules` - other modules exposed to this module's changes,
    because their stories depend on this one.
  - `reasoning` - a plain-English explanation of why this module got the
    priority it did.

---

## deployment_readiness.json

Produced by: `deployment_readiness_engine.py` (reads `structured_store.json`,
`risk_report.json`, and `regression_recommendations.json`)
Purpose: the final "can we ship this sprint?" verdict, combining everything
the earlier stages found.

Fields:

- `readiness_score` - a 0-100 score (100 = perfectly ready; see
  `score_breakdown` for exactly where points were deducted from).
- `verdict` - `"Ready"` (80+), `"Ready with Caution"` (50-79), or
  `"Not Ready"` (below 50).
- `reasoning` - a short paragraph explaining the verdict in plain language.
- `score_breakdown` - `starting_score` (always 100), `deductions` (points
  taken off for blocked work, cascading blockers, unmet dependencies, and
  at-risk critical-priority stories), `total_deduction`, and `final_score`.
- `modules` - the same 0-100 scoring applied per module, so you can see
  which specific modules are dragging the sprint-wide score down.
- `must_fix_before_deploy` - a ranked checklist of concrete actions
  (priority 1 = unblock cascading blockers, priority 2 = resolve at-risk
  critical stories, priority 3 = run regression testing on high-risk
  modules). The dashboard also feeds these same action strings into its
  "AI Recommendations" panel whenever the verdict is Not Ready.

---

## Other files in this folder (for reference)

**Config / credentials**

- `config.py` - your real Jira email/API token/site/project key, plus an
  optional `ANTHROPIC_API_KEY` (commented out by default). Uncomment and
  fill in `ANTHROPIC_API_KEY` to get genuinely AI-written Sprint Summary /
  Risk Summary / Recommendations text instead of the rule-based fallback -
  see `llm_summary_engine.py`. This file holds real secrets - it's already
  listed in `.gitignore` so it never gets committed; don't share it around
  or paste it into a public repo/chat. Copy `config.py.example` to
  `config.py` to get started - see `README.md`.

**Pipeline scripts** (run in this order via `orchestrator.py`, or one at a
time - see each file's own docstring for details)

- `fetch_jira_data.py` - fetches from real Jira, writes
  `structured_store.json` and `new_since_last_fetch.json`.
- `grouping_engine.py`, `risk_dependency_engine.py`,
  `regression_recommendation_engine.py`, `deployment_readiness_engine.py` -
  the four AI/Logic Layer calculation engines described above.
- `llm_summary_engine.py` - writes `sprint_summary.json` (real Claude API
  call if `ANTHROPIC_API_KEY` is set, otherwise a rule-based fallback).
- `build_excel_report.py` - builds `DeliverAI360_Sample_Report.xlsx`.
- `build_dashboard.py` - builds `dashboard.html`.
- `orchestrator.py` - runs every stage above in the correct order in one
  command (`python orchestrator.py`); degrades gracefully if Jira/Claude
  network access isn't available by reusing the last good output file.
- `auto_refresh.py` - optional. Runs `orchestrator.py` on a repeating timer
  (`python auto_refresh.py --interval 10`) so `dashboard.html` stays current
  with Jira without anyone having to manually re-run the pipeline. Pairs
  with `dashboard.html`'s own auto-reload (see `AUTO_RELOAD_MINUTES` in
  `build_dashboard.py`), so an open dashboard tab picks up new data on its
  own. See the file's own docstring for Windows Task Scheduler setup.

**One-off setup / helper scripts**

- `upload_to_jira.py` - bulk-creates the sample stories from
  `sample_jira_test_data.csv` into real Jira Sprints via the Agile API.
  Writes `id_to_jira_key.json` (see below). Only needs to be run once per
  batch of sample data you want to push into Jira.
- `build_sample_new_sprints.py` - generates `sample_new_sprints_data.json`,
  a local-only PREVIEW of sprints from the CSV that haven't been created in
  real Jira yet (`is_sample: true` on every story). `build_dashboard.py`
  automatically stops using this the moment the real Jira issues exist and
  a fresh `fetch_jira_data.py` run picks them up - the preview file is safe
  to leave in place or delete once it's no longer needed.
- `structured_store_to_excel.py` - a quick, single-sheet Excel export of
  just `structured_store.json` (simpler than the full multi-sheet
  `build_excel_report.py`), and auto-opens it when done.

**Data files**

- `sample_jira_test_data.csv` - the original sample data (100 rows) used to
  seed this project. Its `id` column uses `PROJ-xxxx` ids that map 1:1 to
  `SCRUM-5` through `SCRUM-104`; its `sprint` column is the source of truth
  `upload_to_jira.py` uses to create real Jira Sprints and assign stories to
  them. This is 100% synthetic sample data - no real client/PHI data.
- `id_to_jira_key.json` - written by `upload_to_jira.py`; maps each CSV
  row's own `id` to the real Jira key it became, so later scripts can
  recover CSV-sourced info (module/dependencies) by real key.

**Generated outputs** (all safe to delete and regenerate by re-running the
pipeline - none of them are hand-edited)

- `DeliverAI360_Sample_Report.xlsx` - the full multi-sheet Excel report built
  by `build_excel_report.py` from all of the JSON files above.
- `structured_store.xlsx` - a simpler, single-sheet Excel export of just
  `structured_store.json`, built by `structured_store_to_excel.py`.
- `dashboard.html` / `dashboard_details.html` / `formulas_methodology.html` -
  the self-contained web dashboard built by `build_dashboard.py`, combining
  all of the above into one page (plus a details drill-down page and a
  formulas/methodology reference page).
