"""
build_dashboard.py

Sample "Web Dashboard" (Presentation Layer) for DeliverAI 360.

Reads structured_store.json (real Jira data) and, if present,
sample_new_sprints_data.json (local preview data for sprints that
haven't been created in real Jira yet - see build_sample_new_sprints.py),
combines them, and computes grouped/risk/regression/readiness numbers
PER SPRINT (plus an "All Sprints" combined view) using the same engine
functions grouping_engine.py / risk_dependency_engine.py /
regression_recommendation_engine.py / deployment_readiness_engine.py
already use for the whole-dataset pipeline run - just called once per
sprint slice instead of once for everything.

Two self-contained HTML files come out of this:
  - dashboard.html         - the main view: numbers, gauges, charts and
                              summaries only. No raw ticket tables live
                              here - every card is a clickable summary
                              that opens dashboard_details.html in a new
                              tab, scoped to exactly what was clicked.
  - dashboard_details.html - the ticket-detail viewer: Full Backlog,
                              Bugs, Subtasks, Regression Test Order, Top
                              Risk Stories, and Cascading Blockers all
                              live here, one view at a time, selected via
                              a "view" query-string param (plus a sprint
                              param and view-specific filter params) so a
                              card click can land directly on the right
                              rows already filtered.
Both embed the same data as JSON and need no server - just open either
file in a browser.

Visual design: light "ClaimPilot" theme - dark left sidebar, white cards
on a soft gray canvas, blue/green accents, and the "Space Grotesk" font.

Run with:
    python build_dashboard.py
"""

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from grouping_engine import compute_grouped_backlog
from risk_dependency_engine import compute_risk_report, PRIORITY_WEIGHT, build_indexes, score_story
from regression_recommendation_engine import compute_regression, HIGH_PRIORITY, CHANGED_STATUSES
from deployment_readiness_engine import (
    compute_readiness, W_BLOCKED_RATIO, W_CASCADING_PER, W_CASCADING_CAP,
    W_UNMET_RATIO, W_CRITICAL_PER, W_CRITICAL_CAP,
)
from llm_summary_engine import generate_ai_narrative

BASE = Path(__file__).parent

# ---------------------------------------------------------------------
# Extra summary-card constants (Sprint Overview / Readiness / Risk /
# Priority / Story Points / Dependencies / Sprint Progress panels).
# Kept here rather than buried in build_panel_data() so they're easy to
# find, and reused by both the calculation and the Formulas panel text
# below so the two can never drift apart.
# ---------------------------------------------------------------------
# A story counts as "Ready" for the Sprint Readiness % once its own work
# is substantially finished and just needs sign-off/verification (or is
# fully Done) - i.e. everything except To Do / In Progress / Blocked.
READY_STATUSES = {"Done", "UAT Ready", "Ready for Testing"}

# Same High/Medium/Low cut points the risk table's colored bar already
# uses on screen (risk_score >= 7 -> red/High, >= 4 -> yellow/Medium,
# else green/Low) - reused here so the Risk card's counts always match
# what a person sees color-coded in the Top Risk Stories table, and now
# also so every individual story can be tagged with the same level (used
# by the details page's risk-level filter).
RISK_HIGH_MIN = 7
RISK_MEDIUM_MIN = 4

# How often the open dashboard.html tab auto-reloads itself in the
# browser (minutes). Paired with auto_refresh.py, which re-runs the
# whole pipeline against live Jira on this same interval in the
# background - so an open tab will pick up newly-added mid-sprint
# stories/bugs/subtasks on its own, no manual Refresh click needed.
# Set to 0 to disable auto-reload entirely (Refresh button still works).
AUTO_RELOAD_MINUTES = 5

# The Priority card groups Jira's 4 priority levels into 3 buckets
# (Highest folds into High) to match the 3-tier layout Pradnya asked
# for - the Priority Distribution donut chart elsewhere on the page
# still shows all 4 levels separately.
PRIORITY_BUCKET = {"Highest": "High", "High": "High", "Medium": "Medium", "Low": "Low"}

# The full set of statuses this workflow uses, in the order they're
# meant to progress - reused by the Sprint Overview "Status: ..." tiles,
# the Priority status-breakdown cards, and the per-module (Epic)
# status-breakdown bars so all three always agree on what "every status"
# means.
ALL_STATUSES = ["To Do", "In Progress", "In Review", "Blocked", "Ready for Testing", "UAT Ready", "Done"]

# The Epic Status Breakdown bar graph only needs 4 buckets (matching the
# 4 colors the team actually wants to see at a glance), so the 3
# "in-flight" statuses besides Blocked/Done (In Progress, In Review,
# Ready for Testing, UAT Ready) are folded into a single "In Progress"
# bar segment.
EPIC_BAR_BUCKET = {
    "To Do": "to_do", "In Progress": "in_progress", "In Review": "in_progress",
    "Ready for Testing": "in_progress", "UAT Ready": "in_progress",
    "Blocked": "blocked", "Done": "done",
}

# ---------------------------------------------------------------------
# Subtask "type" classification (replaces the old raw-Jira-status
# breakdown on the Subtasks card - see build_dashboard.py's
# bugs_subtasks_summary()). Subtasks in this dataset don't carry a real
# Jira "type" custom field, so this is a deterministic, keyword-based
# classifier over each subtask's title (checked in order, first match
# wins) into the 5 buckets the team actually thinks in:
#   1. Sub-Bug                  - a subtask hanging off a Bug (not a Story)
#   2. Development / Code Review - implementation work + code review
#   3. Test Case Creation        - writing new test cases/unit tests
#   4. Test Case Execution       - running tests (integration/smoke/QA pass)
#   5. Test Case Review          - QA sign-off / peer review of test results
# Kept as a plain ordered list of (bucket, keywords) pairs (rather than a
# dict) so the priority order above is explicit and easy to re-tune.
SUBTASK_TYPES = ["Sub-Bug", "Development / Code Review", "Test Case Creation",
                 "Test Case Execution", "Test Case Review"]
_SUBTASK_TYPE_KEYWORDS = [
    ("Test Case Review", ["qa sign-off", "peer review", "test case review"]),
    ("Development / Code Review", ["code review"]),
    ("Test Case Execution", ["integration test", "smoke test", "qa pass", "validate", "test matrix"]),
    ("Test Case Creation", ["unit test", "write", "test case", "write integration test"]),
]


def classify_subtask_type(subtask, bug_keys):
    """Return one of SUBTASK_TYPES for a single subtask dict. `bug_keys`
    is the set of jira_keys belonging to Bugs (from all_bugs) - a subtask
    whose parent is one of those is a "Sub-Bug" regardless of its title.
    Everything else falls through to "Development / Code Review" as the
    general-purpose bucket, since most subtasks in this dataset are
    ordinary implementation work (deploy, docs, runbook updates, spikes,
    design, research) rather than anything test-specific."""
    if subtask.get("parent_key") in bug_keys:
        return "Sub-Bug"
    title = (subtask.get("title") or "").lower()
    for bucket, keywords in _SUBTASK_TYPE_KEYWORDS:
        if any(kw in title for kw in keywords):
            return bucket
    return "Development / Code Review"

# ---------------------------------------------------------------------
# Step 1: load real Jira data (structured_store.json) and, if it
# exists, the local sample-preview data for sprints not yet created in
# real Jira (sample_new_sprints_data.json - see build_sample_new_sprints.py).
# The sample file is entirely optional: if it's not there, the dashboard
# just shows the real data, exactly like before.
# ---------------------------------------------------------------------
store = json.load(open(BASE / "structured_store.json", encoding="utf-8"))
PROJECT_KEY = store["project_key"]

# Written by fetch_jira_data.py's compute_new_since_last_fetch() every
# run - the full details (module, priority, status, points, sprint) of
# any issue added to Jira since the PREVIOUS fetch, or an explicit
# "nothing new" / "first run" state. Optional file: older
# structured_store.json snapshots that predate this feature won't have
# one yet, so fall back to an empty "nothing to report" shape instead of
# crashing.
new_since_path = BASE / "new_since_last_fetch.json"
if new_since_path.exists():
    new_since_last_fetch = json.load(open(new_since_path, encoding="utf-8"))
else:
    new_since_last_fetch = {"checked_at": None, "baseline_established": True,
                             "new_count": 0, "new_issues": []}

real_stories = []
for s in store["stories"]:
    s = dict(s)
    s.setdefault("is_sample", False)
    # fetch_jira_data.py's derive_sprint_name() already resolves every
    # story's real sprint (from Jira's Sprint field, or from a
    # Sprint-NN/Release-* label when the issue was created without one -
    # see that function's docstring). Only a genuinely un-sprinted,
    # unlabeled issue reaches this point with sprint_name still empty -
    # bucket those into their own explicit "No Sprint" group instead of
    # silently merging them into an arbitrary sprint (the old bug this
    # replaces: everything with a blank sprint_name used to be dumped
    # into a single confusing "Multiple Sprints (N)" bucket).
    if not s.get("sprint_name"):
        s["sprint_name"] = "No Sprint (Unlabeled)"
    real_stories.append(s)

SAMPLE_FILE = BASE / "sample_new_sprints_data.json"
sample_stories = []
if SAMPLE_FILE.exists():
    sample_data = json.load(open(SAMPLE_FILE, encoding="utf-8"))
    for s in sample_data["stories"]:
        s = dict(s)
        s.setdefault("is_sample", True)
        sample_stories.append(s)

all_stories = real_stories + sample_stories

# ---------------------------------------------------------------------
# Step 1c: load Bugs and Subtasks (fetch_jira_data.py fetches and
# normalizes these in full now, but keeps them out of "stories" so the
# Story-only calculation engines above are unaffected - see that file's
# main() for why). They get the same "No Sprint (Unlabeled)" bucketing
# as stories so the sprint selector can slice them the same way, but
# they're kept in their own lists here and never merged into
# all_stories/by_sprint - this panel is deliberately separate from every
# Story-based card/formula on the page.
# ---------------------------------------------------------------------
def _load_extra_issues(key):
    out = []
    for s in store.get(key, []):
        s = dict(s)
        if not s.get("sprint_name"):
            s["sprint_name"] = "No Sprint (Unlabeled)"
        out.append(s)
    return out


all_bugs = _load_extra_issues("bugs")
all_subtasks = _load_extra_issues("subtasks")

# Every Bug's jira_key, across all sprints - used by classify_subtask_type()
# to recognize a "Sub-Bug" (a subtask whose parent is a Bug, not a Story)
# regardless of which sprint the subtask itself is in.
ALL_BUG_KEYS = {b["jira_key"] for b in all_bugs}


# ---------------------------------------------------------------------
# Step 2: figure out every distinct sprint present across real + sample
# data, in a sensible order (real sprint(s) first, then new/sample
# sprints in the order they first appear), plus a synthetic
# "All Sprints" bucket that combines everything.
# ---------------------------------------------------------------------
ALL_SPRINTS_KEY = "All Sprints"
sprint_names = list(dict.fromkeys(s["sprint_name"] for s in real_stories))
sprint_names += [s for s in dict.fromkeys(s["sprint_name"] for s in sample_stories) if s not in sprint_names]

# Sprint dropdown/list order: newest sprint first (Sprint 5 -> Sprint 1),
# "All Sprints" always pinned at the top, and anything without a numeric
# suffix (e.g. "No Sprint (Unlabeled)") pushed to the end in its
# original discovery order.
def _sprint_sort_key(name):
    m = re.search(r'(\d+)', name)
    return (0, -int(m.group(1))) if m else (1, sprint_names.index(name))

sprint_order = [ALL_SPRINTS_KEY] + sorted(sprint_names, key=_sprint_sort_key)

# ---------------------------------------------------------------------
# Step 2a: Sprint dates/state, read straight from Jira's own sprint
# field in raw_issues.json (name/state/startDate/endDate - the same
# object Jira's own sprint calendar is built from) when that optional
# file is present. Used only to figure out which sprint is "Current"
# (state == active, or - as a fallback - whichever sprint's date window
# contains today) and which sprints are "Closed" (state == closed) for
# the Sprint Summary's closed-sprint rollover stats below. Sprints that
# only exist as a Sprint-NN label (not a real Jira sprint yet - see the
# sample-sprint comment above) have no real dates; their window is
# extrapolated from the last known real sprint's own start/end cadence,
# purely so the Current Sprint label has something sane to compare
# against - none of the dashboard's actual numbers depend on this.
# ---------------------------------------------------------------------
RAW_ISSUES_FILE = BASE / "raw_issues.json"
SPRINT_META = {}
if RAW_ISSUES_FILE.exists():
    for issue in json.load(open(RAW_ISSUES_FILE, encoding="utf-8")):
        for value in issue.get("fields", {}).values():
            if isinstance(value, list) and value and isinstance(value[0], dict) and "startDate" in value[0]:
                for sp in value:
                    if sp.get("name"):
                        SPRINT_META[sp["name"]] = sp


def _parse_dt(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


_known = sorted(
    ((n, _parse_dt(SPRINT_META[n]["startDate"]), _parse_dt(SPRINT_META[n]["endDate"]))
     for n in sprint_names if n in SPRINT_META and SPRINT_META[n].get("startDate")),
    key=lambda t: t[1],
)
_default_span = (_known[-1][2] - _known[-1][1]) if _known and _known[-1][2] else None
_cursor_end = _known[-1][2] if _known else None

SPRINT_WINDOWS = {}
for _n in sprint_names:
    if _n in SPRINT_META:
        _meta = SPRINT_META[_n]
        SPRINT_WINDOWS[_n] = {"start": _parse_dt(_meta.get("startDate")),
                               "end": _parse_dt(_meta.get("endDate")),
                               "state": _meta.get("state")}
    elif _cursor_end is not None and _default_span is not None:
        SPRINT_WINDOWS[_n] = {"start": _cursor_end, "end": _cursor_end + _default_span, "state": "future"}
        _cursor_end = _cursor_end + _default_span
    else:
        SPRINT_WINDOWS[_n] = {"start": None, "end": None, "state": None}

NOW = datetime.now(timezone.utc)


def _sprint_is_closed(name):
    return SPRINT_WINDOWS.get(name, {}).get("state") == "closed"


CURRENT_SPRINT = next((n for n in sprint_names if SPRINT_WINDOWS.get(n, {}).get("state") == "active"), None)
if CURRENT_SPRINT is None:
    CURRENT_SPRINT = next((n for n in sprint_names
                            if SPRINT_WINDOWS.get(n, {}).get("start") and SPRINT_WINDOWS[n]["end"]
                            and SPRINT_WINDOWS[n]["start"] <= NOW < SPRINT_WINDOWS[n]["end"]), None)
if CURRENT_SPRINT is None and sprint_names:
    _not_closed = [n for n in sprint_names if not _sprint_is_closed(n)]
    CURRENT_SPRINT = _not_closed[0] if _not_closed else sprint_names[-1]


def _fold_status_breakdown(status_breakdown):
    """Fold a module's raw {status: count} dict (7 possible Jira statuses)
    down into the 4 buckets the Epic Status Breakdown bar graph shows
    (to_do/in_progress/blocked/done) - see EPIC_BAR_BUCKET above."""
    out = {"to_do": 0, "in_progress": 0, "blocked": 0, "done": 0}
    for status, count in status_breakdown.items():
        out[EPIC_BAR_BUCKET.get(status, "in_progress")] += count
    return out


def build_panel_data(stories, sprint_label):
    """Run the full grouping/risk/regression/readiness pipeline on one
    sprint's slice of stories (or all of them, for the "All Sprints"
    bucket) and shape it exactly like the single-sprint dashboard used
    to, so the HTML/JS below barely has to change - it just picks a
    different one of these dicts depending on the sprint selector.
    """
    grouped = compute_grouped_backlog(stories, PROJECT_KEY, sprint_label)
    risk = compute_risk_report(stories, PROJECT_KEY, sprint_label)
    regression = compute_regression(stories, risk, PROJECT_KEY, sprint_label)
    readiness = compute_readiness(stories, risk, regression, PROJECT_KEY, sprint_label)

    by_module = {m: {"story_count": v["story_count"], "total_points": v["total_points"],
                      "blocked_count": v["blocked_count"],
                      # Folded into the 4 Epic Status Breakdown bar-graph
                      # buckets (to_do/in_progress/blocked/done) - see
                      # EPIC_BAR_BUCKET near the top of this file.
                      "status_bar": _fold_status_breakdown(v["status_breakdown"])}
                 for m, v in grouped["by_module"].items()}
    status_breakdown = grouped["rollups"]["status_breakdown"]
    priority_breakdown = {p: v["story_count"] for p, v in grouped["by_priority"].items()}
    regression_rows = [
        {"module": m, **regression["modules"][m]} for m in regression["priority_test_order"]
    ]
    # Small numbers-only summary of the table above, for the main
    # dashboard's Regression Test Order card row (the details page shows
    # the full regression_rows table itself).
    regression_summary = {
        "total_modules": len(regression_rows),
        "high": sum(1 for r in regression_rows if r["regression_priority"] == "High"),
        "medium": sum(1 for r in regression_rows if r["regression_priority"] == "Medium"),
        "low": sum(1 for r in regression_rows if r["regression_priority"] == "Low"),
    }

    sample_count = sum(1 for s in stories if s.get("is_sample"))
    real_count = len(stories) - sample_count

    # ---- Sprint Overview: raw status counts (includes the two
    # verification statuses - Ready for Testing / UAT Ready - that sit
    # between "In Progress" and "Done" in this team's workflow, plus
    # To Do and In Review so every status in the workflow has its own
    # "Status: ..." tile) ----
    total = len(stories)
    status_counts_all = {
        "completed": sum(1 for s in stories if s["status"] == "Done"),
        "in_progress": sum(1 for s in stories if s["status"] == "In Progress"),
        "in_review": sum(1 for s in stories if s["status"] == "In Review"),
        "blocked": sum(1 for s in stories if s["status"] == "Blocked"),
        "uat_ready": sum(1 for s in stories if s["status"] == "UAT Ready"),
        "ready_for_testing": sum(1 for s in stories if s["status"] == "Ready for Testing"),
        "to_do": sum(1 for s in stories if s["status"] == "To Do"),
    }
    sprint_overview = {"total_stories": total, **status_counts_all}

    # ---- Sprint Readiness %: Ready (Done/UAT Ready/Ready for Testing)
    # vs. Not Ready (To Do/In Progress/Blocked), as a % of total stories -
    # a quick "how much of this sprint is actually verification-or-later"
    # gut check, distinct from the 0-100 Deployment Readiness score
    # (which also weighs blockers/dependencies, not just status). ----
    ready_count = sum(1 for s in stories if s["status"] in READY_STATUSES)
    not_ready_count = total - ready_count
    sprint_readiness_pct = {
        "ready_count": ready_count,
        "not_ready_count": not_ready_count,
        "ready_pct": round(ready_count / total * 100, 1) if total else 100.0,
        "not_ready_pct": round(not_ready_count / total * 100, 1) if total else 0.0,
    }

    # ---- Risk High/Medium/Low: every story gets a risk score (0 for
    # stories with no dependency involvement at all) using the exact
    # same score_story() the risk table is built from, bucketed with the
    # same >=7 / >=4 cut points used to color that table's risk bars.
    # Unlike the old top-10-only table, this now keeps EVERY story's
    # score/level (all_risk_rows) so the Risk (High/Medium/Low) cards on
    # the main dashboard and the Top Risk Stories view on the details
    # page always agree with each other - clicking "Low Risk" actually
    # shows the Low-risk stories, not just whatever made a top-10 cut. ----
    risk_by_key, risk_dependents = build_indexes(stories)
    risk_high = risk_medium = risk_low = 0
    all_risk_rows = []
    for s in stories:
        rs = score_story(s, risk_by_key, risk_dependents)
        if rs >= RISK_HIGH_MIN:
            risk_high += 1
            level = "High"
        elif rs >= RISK_MEDIUM_MIN:
            risk_medium += 1
            level = "Medium"
        else:
            risk_low += 1
            level = "Low"
        all_risk_rows.append({
            "jira_key": s["jira_key"], "title": s["title"], "module": s.get("module"),
            "status": s["status"], "risk_score": rs, "risk_level": level,
            "web_url": s.get("web_url"),
        })
    all_risk_rows.sort(key=lambda r: r["risk_score"], reverse=True)
    risk_levels = {"high": risk_high, "medium": risk_medium, "low": risk_low}

    # ---- Priority High/Medium/Low counts (Highest folded into High) ----
    priority_levels = {"high": 0, "medium": 0, "low": 0}
    for s in stories:
        bucket = PRIORITY_BUCKET.get(s["priority"])
        if bucket:
            priority_levels[bucket.lower()] += 1

    # ---- Priority status breakdown: for each of the 3 priority buckets,
    # how many of its stories sit in each workflow status - e.g. "High
    # Priority: 45 total - 12 In Progress, 20 Done, 8 To Do, 5 UAT Ready".
    # Every number here is clickable on the dashboard (priorityBucket +
    # status together) straight to the matching rows on the details page. ----
    priority_status_breakdown = {}
    for bucket_name in ("High", "Medium", "Low"):
        bucket_stories = [s for s in stories if PRIORITY_BUCKET.get(s["priority"]) == bucket_name]
        priority_status_breakdown[bucket_name] = {
            "total": len(bucket_stories),
            "by_status": {st: sum(1 for s in bucket_stories if s["status"] == st) for st in ALL_STATUSES},
        }

    # ---- Story Points: total / completed (Done) / remaining, plus
    # velocity (see VELOCITY_BY_SPRINT computed after this function, once
    # every sprint's panel data exists - filled in below in a second pass
    # since velocity is a cross-sprint number, not a per-sprint one). ----
    total_points = sum(s["story_points"] or 0 for s in stories)
    completed_points = sum(s["story_points"] or 0 for s in stories if s["status"] == "Done")
    story_points_summary = {
        "total_points": total_points,
        "completed_points": completed_points,
        "remaining_points": total_points - completed_points,
    }

    # ---- Dependencies: total dependency links (edges, not just stories
    # that have at least one), unmet dependencies, cascading blockers -
    # the latter two reuse numbers the Risk engine already computed. ----
    dependencies_summary = {
        "total_dependencies": sum(len(s["dependencies"]) for s in stories),
        "unmet_dependencies": risk["summary"]["unmet_dependency_count"],
        "cascading_blockers": len(risk["cascading_blockers"]),
    }

    # ---- Must Fix Before Deploy: numbers-only summary of the checklist
    # readiness["must_fix_before_deploy"] already computed (priority 1 =
    # cascading blockers, 2 = critical/Highest-priority at-risk stories,
    # 3 = a reminder to regression-test any High-priority-regression
    # module(s)) - each count is clickable straight to the matching rows
    # on the details page instead of a wall of checklist text. ----
    must_fix_checklist = readiness["must_fix_before_deploy"]
    must_fix_regression_modules = [
        item["action"].split("Run regression testing on: ", 1)[1].rsplit(" before release", 1)[0].split(", ")
        for item in must_fix_checklist if item["priority"] == 3
    ]
    must_fix_regression_modules = must_fix_regression_modules[0] if must_fix_regression_modules else []
    must_fix_summary = {
        "cascading_count": sum(1 for i in must_fix_checklist if i["priority"] == 1),
        "cascading_keys": [i["jira_key"] for i in must_fix_checklist if i["priority"] == 1 and i["jira_key"]],
        "critical_count": sum(1 for i in must_fix_checklist if i["priority"] == 2),
        "critical_keys": readiness["critical_story_keys"],
        "regression_module_count": len(must_fix_regression_modules),
        "regression_modules": must_fix_regression_modules,
    }
    # Single aggregate number for the "Must Fix Before Deploy" card - all
    # three checklist counts (Cascading Blockers + Critical Stories +
    # Regression Modules) added together, plus the combined story keys
    # (cascading + critical - regression items are whole modules, not
    # individual tickets) so the one box can still open a real ticket
    # list in a new tab.
    must_fix_summary["total_count"] = (
        must_fix_summary["cascading_count"] + must_fix_summary["critical_count"]
        + must_fix_summary["regression_module_count"]
    )
    must_fix_summary["combined_keys"] = list(dict.fromkeys(
        must_fix_summary["cascading_keys"] + must_fix_summary["critical_keys"]
    ))

    # ---- Sprint Progress: Done stories vs. everything else, as a % ----
    completed_stories = status_counts_all["completed"]
    sprint_progress = {
        "total_stories": total,
        "completed_stories": completed_stories,
        "remaining_stories": total - completed_stories,
        "progress_pct": round(completed_stories / total * 100, 1) if total else 0.0,
    }

    # Generate the sprint summary / module blurbs / risk narrative /
    # recommendations for this sprint. generate_ai_narrative() tries the
    # real Claude API first (genuinely AI-written prose) and transparently
    # falls back to deterministic, rule-based text if no API key/network
    # is available (e.g. a personal laptop vs. a work VDI that allows
    # outbound API calls) - see that function's docstring. summary_source
    # ("ai" / "rule-based" / "none") lets the dashboard honestly label
    # which one produced the text on screen.
    narrative, summary_source = generate_ai_narrative(grouped, risk, regression, readiness, sprint_label)
    summary_bullets = narrative.get("sprint_summary_bullets")
    if not summary_bullets:
        summary_bullets = [s.strip() for s in narrative["sprint_summary"].split(". ") if s.strip()]
        summary_bullets = [s if s.endswith((".", "!", "?")) else s + "." for s in summary_bullets]
    summary_fields = {
        "sprint_summary_text": narrative["sprint_summary"],
        "sprint_summary_bullets": summary_bullets,
        "module_summaries": narrative["module_summaries"],
        "risk_summary_text": narrative["risk_summary"],
        "recommendations": narrative["recommendations"],
        "summary_source": summary_source,
    }

    return {
        "sprint_label": sprint_label,
        "real_count": real_count,
        "sample_count": sample_count,
        "is_sample": sample_count > 0 and real_count == 0,
        "is_mixed": sample_count > 0 and real_count > 0,
        "total_stories": len(stories),
        "total_points": sum(s["story_points"] or 0 for s in stories),
        "by_module": by_module,
        "status_breakdown": status_breakdown,
        "priority_breakdown": priority_breakdown,
        # Every story's risk score/level, ranked highest-first - used
        # only by the details page now (view=risk), which can filter it
        # by level and always match the Risk cards' own counts exactly.
        "top_risk": all_risk_rows,
        "cascading_blockers": risk["cascading_blockers"],
        "unmet_dependency_count": risk["summary"]["unmet_dependency_count"],
        "cross_module_dependency_count": risk["summary"]["cross_module_dependency_count"],
        # Just the keys (not full detail) of stories behind the two counts
        # above - lets a dashboard card send the details page straight to
        # the matching rows in the Full Backlog view, instead of only
        # ever showing a bare number.
        "unmet_dependency_keys": [u["jira_key"] for u in risk["unmet_dependencies"]],
        "cross_module_dependency_keys": [c["jira_key"] for c in risk["cross_module_dependencies"]],
        "stories": stories,
        "readiness_score": readiness["readiness_score"],
        "readiness_verdict": readiness["verdict"],
        "readiness_reasoning": readiness["reasoning"],
        "readiness_deductions": readiness["score_breakdown"]["deductions"],
        "readiness_modules": readiness["modules"],
        "must_fix": readiness["must_fix_before_deploy"],
        "must_fix_summary": must_fix_summary,
        "regression_rows": regression_rows,
        "regression_summary": regression_summary,
        "sprint_overview": sprint_overview,
        "sprint_readiness_pct": sprint_readiness_pct,
        "risk_levels": risk_levels,
        "priority_levels": priority_levels,
        "priority_status_breakdown": priority_status_breakdown,
        "story_points_summary": story_points_summary,
        "dependencies_summary": dependencies_summary,
        "sprint_progress": sprint_progress,
        **summary_fields,
    }


def bug_subtask_row(issue, is_subtask=False):
    """Slim view of a Bug/Subtask for the panel's tables - same idea as
    grouping_engine.py's story_summary(), just for these two issue types."""
    row = {
        "jira_key": issue["jira_key"],
        "title": issue["title"],
        "status": issue["status"],
        "priority": issue.get("priority"),
        "module": issue.get("module"),
        # A Bug's "related story" (if it has a real dependency link to
        # one) vs. a Subtask's actual parent Story - see
        # derive_epic_and_parent()/extract_dependencies_from_links() in
        # fetch_jira_data.py for where these come from.
        "related_key": (issue.get("dependencies") or [None])[0] or issue.get("parent_key"),
        "related_summary": issue.get("parent_summary"),
        "web_url": issue.get("web_url"),
    }
    if is_subtask:
        row["subtask_type"] = classify_subtask_type(issue, ALL_BUG_KEYS)
    return row


def bugs_subtasks_summary(bugs, subtasks):
    """Counts + status breakdown + table rows for the Bugs & Subtasks
    panel - deliberately separate from every Story-based card/formula on
    the page (see the comment above all_bugs/all_subtasks). Subtasks are
    grouped by the 5 classify_subtask_type() buckets (SUBTASK_TYPES)
    instead of raw Jira status - see that function's docstring."""
    subtask_rows = [bug_subtask_row(t, is_subtask=True) for t in subtasks]
    return {
        "bug_count": len(bugs),
        "bug_status_breakdown": {s: sum(1 for b in bugs if b["status"] == s) for s in
                                  sorted({b["status"] for b in bugs if b["status"]})},
        "bugs": [bug_subtask_row(b) for b in bugs],
        "subtask_count": len(subtasks),
        "subtask_type_breakdown": {t: sum(1 for r in subtask_rows if r["subtask_type"] == t) for t in SUBTASK_TYPES},
        "subtasks": subtask_rows,
    }


by_sprint = {}
for name in sprint_names:
    by_sprint[name] = build_panel_data([s for s in all_stories if s["sprint_name"] == name], name)
    by_sprint[name]["bugs_subtasks"] = bugs_subtasks_summary(
        [b for b in all_bugs if b["sprint_name"] == name],
        [t for t in all_subtasks if t["sprint_name"] == name],
    )
by_sprint[ALL_SPRINTS_KEY] = build_panel_data(all_stories, ALL_SPRINTS_KEY)
by_sprint[ALL_SPRINTS_KEY]["bugs_subtasks"] = bugs_subtasks_summary(all_bugs, all_subtasks)

# ---------------------------------------------------------------------
# Step 1b: Velocity - average Completed Story Points across every sprint
# whose name marks it as closed (contains "closed", case-insensitive -
# e.g. "Sprint 1 - Closed"). This is a cross-sprint number (classic Agile
# velocity = average of *past, finished* sprints), not a per-sprint one,
# so it's computed once here and stamped onto every sprint's panel data
# (including "All Sprints") so the Story Points card can show it no
# matter which sprint is currently selected. If no sprint is named as
# closed yet, velocity falls back to this sprint's own Completed Story
# Points (the closest available signal until a sprint is actually closed).
# ---------------------------------------------------------------------
closed_sprint_names = [n for n in sprint_names if "closed" in n.lower()]
if closed_sprint_names:
    velocity = round(
        sum(by_sprint[n]["story_points_summary"]["completed_points"] for n in closed_sprint_names)
        / len(closed_sprint_names),
        1,
    )
    velocity_basis = f"average of {len(closed_sprint_names)} closed sprint(s): {', '.join(closed_sprint_names)}"
else:
    velocity = None
    velocity_basis = "no sprint is named as closed yet - showing each sprint's own Completed Story Points instead"

for name, panel in by_sprint.items():
    panel["story_points_summary"]["velocity"] = (
        velocity if velocity is not None else panel["story_points_summary"]["completed_points"]
    )
    panel["story_points_summary"]["velocity_basis"] = velocity_basis

# ---------------------------------------------------------------------
# Step 1c: Epic-level totals (Epic Health Snapshot) - "module" here is
# reused as the epic-level grouping key, since these are the same
# feature-area names (Data Pipeline, Billing, ...) the team already
# thinks of as epics, and Epic Health cards need to say more than just
# "this sprint" - they need "how big is this epic across every sprint,
# and how much of that is blocked" alongside the current sprint's own
# slice. Computed once here (cross-sprint, like Velocity above) from
# every real+sample story regardless of sprint, then stamped onto every
# sprint's panel so an Epic Health card can show both numbers no matter
# which sprint is currently selected.
# ---------------------------------------------------------------------
epic_totals = {}
for s in all_stories:
    m = s["module"] or "Unassigned"
    e = epic_totals.setdefault(m, {"story_count": 0, "blocked_count": 0})
    e["story_count"] += 1
    if s["status"] == "Blocked":
        e["blocked_count"] += 1

for panel in by_sprint.values():
    panel["epic_totals"] = epic_totals

# ---------------------------------------------------------------------
# Step 1d: Current Sprint flag + Closed Sprint rollover stats. "Closed"
# here means Jira itself marked the sprint complete (SPRINT_WINDOWS
# state == "closed"); for those, this snapshot's stories are as final as
# they're going to get for that sprint, so whatever's Done "completed"
# it and everything else "rolled over" (moved on to a later sprint or
# the backlog by whoever closed it in Jira - this dataset doesn't track
# exactly where, just that it didn't finish in time). Shown as the last
# line of the Sprint Summary panel for any closed sprint.
# ---------------------------------------------------------------------
for _name in sprint_names:
    _panel = by_sprint[_name]
    _w = SPRINT_WINDOWS.get(_name, {})
    _panel["sprint_state"] = _w.get("state")
    _panel["sprint_start"] = _w["start"].strftime("%Y-%m-%d") if _w.get("start") else None
    _panel["sprint_end"] = _w["end"].strftime("%Y-%m-%d") if _w.get("end") else None
    _panel["is_closed_sprint"] = _sprint_is_closed(_name)
    _panel["is_current_sprint"] = (_name == CURRENT_SPRINT)
    if _panel["is_closed_sprint"]:
        _stories = _panel["stories"]
        _completed = [s for s in _stories if s["status"] == "Done"]
        _rolled_over = [s for s in _stories if s["status"] != "Done"]
        _panel["closed_summary"] = {
            "total_stories": len(_stories),
            "completed_stories": len(_completed),
            "rollover_stories": len(_rolled_over),
            "rollover_keys": [s["jira_key"] for s in _rolled_over],
            "total_points": sum(s["story_points"] or 0 for s in _stories),
            "completed_points": sum(s["story_points"] or 0 for s in _completed),
            "rollover_points": sum(s["story_points"] or 0 for s in _rolled_over),
        }
    else:
        _panel["closed_summary"] = None

by_sprint[ALL_SPRINTS_KEY]["sprint_state"] = None
by_sprint[ALL_SPRINTS_KEY]["sprint_start"] = None
by_sprint[ALL_SPRINTS_KEY]["sprint_end"] = None
by_sprint[ALL_SPRINTS_KEY]["is_closed_sprint"] = False
by_sprint[ALL_SPRINTS_KEY]["is_current_sprint"] = False
by_sprint[ALL_SPRINTS_KEY]["closed_summary"] = None

# ---------------------------------------------------------------------
# Step 2b: Formulas & Methodology - the exact math every number on this
# dashboard is computed from, pulled from the real constants in the four
# engine files (imported above) rather than re-typed by hand, so this
# panel can never drift out of sync with what the code actually does.
# This is global/static (same for every sprint), so it's a sibling of
# by_sprint, not nested inside it.
# ---------------------------------------------------------------------
FORMULAS = {
    "grouping": {
        "title": "Grouping Engine (grouped_backlog.json)",
        "items": [
            "Points by module/priority = sum of story_points for all stories in that group (blank/null points count as 0).",
            "Priority order shown everywhere = Highest, High, Medium, Low.",
            "At-risk modules = modules ranked by (blocked_count / story_count) descending - the module with the "
            "highest share of its own stories Blocked is the most at-risk.",
        ],
    },
    "risk": {
        "title": "Risk & Dependency Detection (risk_report.json)",
        "priority_weight": PRIORITY_WEIGHT,
        "not_done_statuses": sorted(["To Do", "In Progress", "In Review", "Blocked"]),
        "items": [
            "Cascading blocker = a story with status = Blocked that at least one other story depends on. "
            "blocks_count = how many other stories depend on it.",
            "Unmet dependency = a story that is not yet Done AND has at least one dependency that is also not Done "
            "yet - its Jira status may look further along than it really is.",
            "Circular dependency = a cycle in the depends-on graph (A depends on B depends on ... depends on A), "
            "found via depth-first search. A story listed as depending on itself is reported separately as a "
            "data-quality note, not a real circular dependency.",
            "Cross-module dependency = a story that depends on a story owned by a different module (higher "
            "coordination risk since it needs two different owners).",
            f"Risk score per story = start at 0, then: +3 if this story's status is Blocked; if status != Done, "
            f"+2 for every other story that depends on this one and is itself not Done; for each of this story's "
            f"own dependencies, +2 if that dependency is Blocked else +1 if it's simply not Done; finally add a "
            f"priority weight (Highest=3, High=2, Medium=1, Low=0). Every story gets a score this way (0 if it "
            f"has no dependency involvement at all), and is bucketed High/Medium/Low from that score - see the "
            f"Risk cards section below.",
        ],
    },
    "regression": {
        "title": "Regression Recommendation Engine (regression_recommendations.json)",
        "changed_statuses": sorted(CHANGED_STATUSES),
        "high_priority": sorted(HIGH_PRIORITY),
        "items": [
            "\"Changed\" stories = stories whose status is Done or In Review this sprint (their code actually "
            "changed, so it's a regression-test candidate).",
            "Module score = (number of changed stories) + 3 x (number of those changed stories that are "
            "Highest/High priority) + 2 x (number of other modules impacted by this module's changes) - the "
            "impacted-module bonus only applies if this module actually changed something.",
            "\"Impacted modules\" = other modules whose stories cross-depend on this module (from the Risk "
            "engine's cross-module dependencies) - if this module ships changes, those modules are exposed to "
            "regressions even though nobody touched their code directly.",
            "Regression priority = High if score >= 8, Medium if score >= 4, otherwise Low.",
            "Suggested test order = sorted by priority (High, Medium, Low) first, then by score descending "
            "within each priority tier.",
        ],
    },
    "readiness": {
        "title": "Deployment Readiness Scoring (deployment_readiness.json)",
        "weights": {
            "blocked_ratio_weight": W_BLOCKED_RATIO,
            "cascading_per_blocker": W_CASCADING_PER,
            "cascading_cap": W_CASCADING_CAP,
            "unmet_dependency_ratio_weight": W_UNMET_RATIO,
            "critical_story_per_story": W_CRITICAL_PER,
            "critical_story_cap": W_CRITICAL_CAP,
        },
        "items": [
            "Everyone starts at a readiness score of 100 (out of 100), and every risk factor below subtracts "
            "points from that starting score - never below 0.",
            f"Blocked work deduction = (blocked stories / total stories) x {W_BLOCKED_RATIO}.",
            f"Cascading blockers deduction = (number of cascading blockers) x {W_CASCADING_PER}, capped at "
            f"{W_CASCADING_CAP} points total.",
            f"Unmet dependencies deduction = (unmet-dependency stories / total stories) x {W_UNMET_RATIO}.",
            f"Critical priority at risk deduction = (number of Highest-priority stories that are Blocked or have "
            f"an unmet dependency) x {W_CRITICAL_PER}, capped at {W_CRITICAL_CAP} points total.",
            "Final readiness score = 100 minus the sum of all four deductions above (rounded, floored at 0).",
            "Verdict = Ready if score >= 80, Ready with Caution if score >= 50, otherwise Not Ready.",
            "Per-module score (Module Health Snapshot) uses a similar but separate formula: 100 minus "
            "[ (module blocked ratio x 50) + min(module cascading blockers x 10, 30) + "
            "min(module critical-priority-at-risk stories x 8, 24) + a regression-priority penalty of "
            "10 (High) / 5 (Medium) / 0 (Low) ].",
            "An empty sprint (0 stories) is a special case: reported as a neutral 100/100 \"Ready\" instead of "
            "dividing by zero.",
            "Must Fix Before Deploy checklist order: 1) every cascading blocker (unblock it - it's gating the "
            "most other work), 2) every critical story (Highest priority, Blocked or unmet dependency), "
            "3) a reminder to regression-test any High-priority-regression modules. The dashboard card group "
            "shows just the 3 counts (Cascading Blockers / Critical Stories / Regression Modules) - click any "
            "number to open the matching stories/modules in a new tab.",
        ],
    },
    "overview_readiness_risk": {
        "title": "Sprint Overview, Priority, Story Points, Dependencies & Sprint Progress cards "
                  "(Sprint Readiness % and Risk High/Medium/Low are currently hidden - see the HTML for how to "
                  "re-enable them)",
        "ready_statuses": sorted(READY_STATUSES),
        "risk_high_min": RISK_HIGH_MIN,
        "risk_medium_min": RISK_MEDIUM_MIN,
        "items": [
            "Sprint Overview = raw counts of Total Stories, and one tile per status in the team's workflow "
            f"({', '.join(ALL_STATUSES)}) - labeled \"Status: ...\" - for the currently selected sprint.",
            f"Sprint Readiness % (hidden) = Ready stories / Total stories x 100, where \"Ready\" = status in "
            f"{sorted(READY_STATUSES)} and \"Not Ready\" = everything else. Not Ready % = 100 - Ready %.",
            f"Risk High/Medium/Low (hidden) = every story is scored with the risk formula above, including "
            f"stories that score 0 because they have no dependency involvement at all (those count as Low). "
            f"Bucketed as High if score >= {RISK_HIGH_MIN}, Medium if score >= {RISK_MEDIUM_MIN}, otherwise Low.",
            "Priority (High/Medium/Low) = Jira's 4 priority levels folded into 3 buckets: Highest and High both "
            "count as \"High\", Medium and Low stay as-is. Each bucket now shows its own status breakdown - e.g. "
            "\"High Priority: 45 total - 12 In Progress, 20 Done, 8 To Do, 5 UAT Ready\" - every number (bucket "
            "total and each per-status count) opens the matching rows on the details page in a new tab.",
            "Story Points and Dependencies cards (hidden): Total Story Points = sum of every story's points "
            "(blank/null counts as 0); Completed = points for status = Done stories; Remaining = Total - "
            "Completed; Velocity = average Completed Story Points across every sprint named as closed. Total "
            "Dependencies = total depends-on links across all stories; Unmet Dependencies and Cascading "
            "Blockers reuse the Risk & Dependency Detection engine's counts.",
            "Sprint Progress = Total Stories, Completed Stories (status = Done), Remaining Stories (Total - "
            "Completed), Progress % = Completed / Total x 100. Now shown directly below Deployment Readiness.",
        ],
    },
    "bugs_subtasks": {
        "title": "Bugs & Subtasks cards",
        "subtask_types": SUBTASK_TYPES,
        "items": [
            "Fetched and normalized by fetch_jira_data.py exactly like Stories (issuetype in (Story, Bug, "
            "Subtask) in the same JQL query), but kept in separate \"bugs\"/\"subtasks\" lists rather than "
            "folded into \"stories\" - so Total Stories and every Story-based formula elsewhere on this page "
            "are completely unaffected by Bug/Subtask counts.",
            "Related Story (Bugs) = the first real Jira Issue Link dependency the Bug has (e.g. \"depends on\" "
            "a Story), if any - see extract_dependencies_from_links() in fetch_jira_data.py.",
            "Parent Story (Subtasks) = the Subtask's real Jira Parent field - always a Story/Bug, never an "
            "Epic directly (see derive_epic_and_parent()).",
            "Bugs: status breakdown = a simple count per distinct status value present. Click any count to open "
            "the full ticket list in a new tab.",
            f"Subtasks: grouped into 5 types instead of raw Jira status - {', '.join(SUBTASK_TYPES)}. "
            "\"Sub-Bug\" = a subtask whose parent is a Bug rather than a Story. The other 4 are a deterministic, "
            "keyword-based read of each subtask's title (checked in this order: Test Case Review -> "
            "Development/Code Review -> Test Case Execution -> Test Case Creation), since this dataset has no "
            "dedicated Jira \"type\" field on subtasks - see classify_subtask_type() in build_dashboard.py. Click "
            "any type's count to open just those subtasks in a new tab.",
        ],
    },
    "epic_health": {
        "title": "Epic Health Snapshot & Epic Status Breakdown chart (module = epic-level grouping)",
        "items": [
            "\"Epic\" here reuses the same module/feature-area grouping as everywhere else on this page (Data "
            "Pipeline, Billing, ...) - the level above an individual sprint, since an epic's stories can span "
            "many sprints.",
            "Each epic's card shows two counts side by side: \"This sprint\" (the epic's stories that landed in "
            "the currently selected sprint, and how many of those are Blocked - same numbers the old Module "
            "Health Snapshot showed) and \"Epic level\" (that same epic's stories across every sprint combined, "
            "real + sample, and how many of those are Blocked overall).",
            "The score/verdict badge on each card is still the per-module Deployment Readiness score described "
            "above, for the currently selected sprint's slice of that epic.",
            "Epic Status Breakdown bar graph = for the currently selected sprint, each epic's stories bucketed "
            "into 4 colors - To Do (orange), In Progress (yellow, folds in In Review/Ready for Testing/UAT "
            "Ready), Blocked (red), Done (green) - with the count labeled on each segment. Epics are listed in "
            "the same order in both the bar graph and the Epic Health Snapshot cards below it (worst "
            "readiness-score-first).",
        ],
    },
    "narrative": {
        "title": "Sprint Summary",
        "items": [
            "The Sprint Summary panel tries the real Claude API first (genuinely AI-written prose from that "
            "sprint's own grouped/risk/regression/readiness numbers), and automatically falls back to "
            "deterministic, rule-based text if no API key or network access is available (e.g. a personal "
            "laptop vs. a work VDI that allows outbound API calls) - either way the panel is never blank and "
            "the numbers it references always match the rest of the page, since both paths are built from the "
            "same already-computed data. The small badge next to \"Sprint Summary\" shows which one produced "
            "the text you're reading: AI-generated (Claude) or Rule-based (no AI key/network).",
            "The rule-based fallback specifically: story/point/module counts, Done+In Review %, Blocked count, "
            "the single biggest cascading blocker (if any), unmet-dependency count, and the top at-risk "
            "module(s) by blocked ratio.",
            "Behind the scenes, the same generation step also produces a risk narrative and a ranked list of "
            "recommendations (module_summaries / risk_summary / recommendations, saved in sprint_summary.json) "
            "- these are no longer shown as separate panels on this page, but remain available in the data "
            "for other tooling to use.",
        ],
    },
}

data = {
    "project_key": PROJECT_KEY,
    "sprint_order": sprint_order,
    "default_sprint": ALL_SPRINTS_KEY,
    "current_sprint": CURRENT_SPRINT,
    "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
    "by_sprint": by_sprint,
    "formulas": FORMULAS,
    "auto_reload_minutes": AUTO_RELOAD_MINUTES,
    "new_since_last_fetch": new_since_last_fetch,
}
DATA_JSON = json.dumps(data)

# Formulas & Methodology now lives on its own standalone page
# (formulas_methodology.html) instead of embedded at the bottom of
# dashboard.html - built from just FORMULAS (not the whole per-sprint
# `data` blob above) so that page stays lightweight and opens fast.
FORMULAS_JSON = json.dumps({"project_key": PROJECT_KEY, "formulas": FORMULAS,
                            "built_at": data["built_at"]})

# =======================================================================
# Shared CSS - light "ClaimPilot" theme on dashboard.html,
# dashboard_details.html and formulas_methodology.html so switching
# between the three feels like the same product, not three different
# tools: dark left sidebar, white cards on a soft gray canvas, blue/green
# accents.
# =======================================================================
SHARED_CSS = """
  :root {
    --status-done:#34d399; --status-inprogress:#fbbf24; --status-inreview:#38bdf8;
    --status-blocked:#fb7185; --status-todo:#7dd3fc;
    --status-readyfortesting:#c084fc; --status-uatready:#2dd4bf;
    --priority-highest:#f43f5e; --priority-high:#fb923c; --priority-medium:#facc15; --priority-low:#4ade80;
    --risk-high:#dc2626; --risk-medium:#d97706; --risk-low:#16a34a;
    --accent1:#1d4ed8; --accent2:#16a34a; --bg:#f4f5f7; --card:#ffffff; --text:#15171c; --muted:#70747e; --border:#e4e5ea;
    --sidebar-bg:#111318; --sidebar-text:#9a9ea8; --sidebar-hover:#1a1d24;
  }
  * { box-sizing:border-box; }
  body { font-family:'Space Grotesk',sans-serif; margin:0; background:var(--bg); color:var(--text); }
  .app-shell { display:flex; align-items:stretch; min-height:100vh; }
  .sidebar { width:216px; flex-shrink:0; background:var(--sidebar-bg); padding:24px 16px; display:flex; flex-direction:column; }
  .sidebar .brand-name { font-size:16px; font-weight:700; color:#fff; }
  .sidebar .brand-tag { font-size:10.5px; color:#7a7f8a; margin:2px 0 28px; }
  .sidebar nav { display:flex; flex-direction:column; gap:4px; }
  .sidebar nav a { display:block; font-size:13px; color:var(--sidebar-text); text-decoration:none; padding:10px 12px; border-radius:8px; font-weight:500; }
  .sidebar nav a:hover { background:var(--sidebar-hover); color:#fff; }
  .sidebar nav a.active { background:var(--accent1); color:#fff; }
  .sidebar .foot { margin-top:auto; font-size:11px; color:#5b5f68; padding-top:20px; }
  .page { flex:1; min-width:0; }
  header { background:var(--card); border-bottom:1px solid var(--border); padding:22px 32px; }
  header h1 { margin:0; font-size:22px; font-weight:700; color:var(--text); }
  header p { margin:6px 0 0; opacity:1; font-size:13px; color:var(--muted); }
  .header-controls { display:flex; align-items:center; gap:12px; margin-top:12px; flex-wrap:wrap; }
  .header-controls select { padding:9px 14px; border-radius:8px; border:1px solid #dde0e6; font-size:13px; font-weight:600; font-family:inherit; background:#f4f5f7; color:var(--text); transition:background .15s, border-color .15s; }
  .header-controls select:hover { background:#eceef2; border-color:#cbd0d9; }
  .refresh-btn { display:flex; align-items:center; gap:7px; padding:9px 16px; border-radius:8px; border:1px solid #dde0e6; font-size:13px; font-weight:600; font-family:inherit; background:#f4f5f7; color:var(--text); cursor:pointer; transition:background .15s, border-color .15s; text-decoration:none; }
  .refresh-btn:hover { background:#eceef2; border-color:#cbd0d9; }
  .refresh-btn .spin { display:inline-block; }
  .refresh-btn.spinning .spin { animation:spin .6s linear; }
  @keyframes spin { from{transform:rotate(0deg);} to{transform:rotate(360deg);} }
  #lastRefreshed { font-size:11.5px; color:var(--muted); }
  .wrap { padding:28px 32px; max-width:1320px; margin:0 auto; }
  .sample-banner { background:#fff7e6; border:1px solid #fcd97a; border-radius:12px; padding:14px 20px; margin-bottom:22px; font-size:13px; color:#8a5a00; display:none; align-items:center; gap:10px; }
  .cards { display:grid; grid-template-columns:repeat(auto-fit,minmax(160px,1fr)); gap:12px; margin-bottom:18px; }
  .card { background:var(--card); border:1px solid var(--border); border-radius:12px; padding:18px 20px; }
  .card .num { font-size:26px; font-weight:700; color:var(--accent1); }
  .card .label { font-size:11.5px; color:var(--muted); margin-top:4px; font-weight:600; text-transform:uppercase; letter-spacing:.03em; }
  .card.clickable { cursor:pointer; transition:transform .12s ease, border-color .12s ease; }
  .card.clickable:hover { transform:translateY(-2px); border-color:#c7c9d1; }
  .card.clickable:active { transform:translateY(0); }
  .card.clickable .label::after { content:" \\2197"; font-size:11px; color:var(--accent1); opacity:.8; }
  .grid2 { display:grid; grid-template-columns:1fr 1fr; gap:16px; margin-bottom:20px; align-items:stretch; }
  .grid3 { display:grid; grid-template-columns:1fr 1fr; gap:16px; margin-bottom:20px; align-items:stretch; }
  .panel { background:var(--card); border:1px solid var(--border); border-radius:12px; padding:16px 20px; }
  .panel h2 { font-size:15px; margin:0 0 14px; font-weight:700; color:var(--text); }
  .panel h3 { font-size:12.5px; margin:0 0 10px; color:var(--muted); text-transform:uppercase; letter-spacing:.04em; font-weight:600; }
  table { width:100%; border-collapse:collapse; font-size:13px; }
  th,td { text-align:left; padding:9px 10px; border-bottom:1px solid var(--border); color:var(--text); }
  th { color:var(--muted); font-weight:600; font-size:10.5px; text-transform:uppercase; letter-spacing:.04em; }
  .badge { padding:3px 10px; border-radius:20px; font-size:11px; font-weight:700; color:#0b1120; display:inline-block; }
  .row-actions { display:flex; gap:10px; margin-bottom:14px; flex-wrap:wrap; }
  select,input { padding:8px 12px; border-radius:8px; border:1px solid var(--border); font-size:13px; font-family:inherit; background:#fff; color:var(--text); }
  .riskbar { height:8px; border-radius:4px; background:#eceef1; overflow:hidden; width:60px; display:inline-block; vertical-align:middle; margin-right:6px; }
  .riskbar>div { height:100%; }
  a.link { color:var(--accent1); text-decoration:none; font-size:12px; font-weight:600; }
  .gauge-wrap { text-align:center; padding:12px 0; }
  .gauge-score { font-size:52px; font-weight:700; }
  .gauge-verdict { display:inline-block; margin-top:10px; padding:6px 18px; border-radius:20px; font-weight:700; font-size:13px; color:#0b1120; }
  .deduct-label { font-size:11px; color:var(--muted); margin:12px 0 6px; font-weight:700; letter-spacing:.04em; }
  .deduction-row { display:flex; justify-content:space-between; padding:7px 0; border-bottom:1px solid var(--border); font-size:13px; }
  .deduct-reason { font-size:11.5px; color:var(--muted); margin-top:12px; line-height:1.5; }
  .checklist { list-style:none; padding:0; margin:0; }
  .checklist li { padding:9px 0; border-bottom:1px solid var(--border); font-size:13px; display:flex; gap:12px; align-items:flex-start; color:var(--text); }
  .checklist .prio { flex-shrink:0; width:24px; height:24px; border-radius:50%; background:var(--accent1); color:#fff; font-size:11px; font-weight:700; display:flex; align-items:center; justify-content:center; }
  .checklist .empty, .table-empty { color:var(--muted); font-size:13px; padding:10px 0; }
  .ai-summary { background:#eef4ff; border:1px solid #cddcfb; border-radius:12px; padding:16px 20px; margin-bottom:0; }
  .ai-summary h2 { font-size:14px; margin:0 0 10px; color:var(--accent1); display:flex; align-items:center; gap:8px; font-weight:700; }
  .ai-summary p { margin:0; font-size:13.5px; line-height:1.65; color:#334; }
  .reasoning-cell { font-size:12px; color:var(--muted); }
  .module-grid { display:grid; grid-template-columns:repeat(auto-fill,minmax(230px,1fr)); gap:14px; }
  .module-card { background:#fafafa; border:1px solid var(--border); border-radius:10px; padding:14px 16px; }
  .module-card-top { display:flex; justify-content:space-between; align-items:center; margin-bottom:6px; }
  .module-name { font-size:13.5px; font-weight:700; color:var(--text); }
  .module-score { font-size:20px; font-weight:700; }
  .module-verdict { margin-bottom:8px; }
  .module-stats { font-size:11px; color:var(--muted); margin-bottom:8px; }
  .module-blurb { margin:0; font-size:12px; line-height:1.55; color:#4b4f58; }
  .formula-section { margin-bottom:20px; }
  .formula-section:last-child { margin-bottom:0; }
  .formula-section h3 { font-size:13px; margin:0 0 8px; color:var(--accent2); font-weight:700; text-transform:none; letter-spacing:0; }
  .formula-consts { display:flex; flex-wrap:wrap; gap:8px; margin-bottom:10px; }
  .formula-const { background:#fafafa; border:1px solid var(--border); border-radius:8px; padding:5px 10px; font-size:11.5px; color:var(--accent1); font-family:monospace; }
  .formula-list { margin:0; padding-left:20px; }
  .formula-list li { font-size:12.5px; line-height:1.65; color:#333; padding:4px 0; }
  .formula-note { font-size:11.5px; color:var(--muted); line-height:1.6; margin:12px 0 0; }
  .readiness-split { display:flex; height:34px; border-radius:10px; overflow:hidden; margin-bottom:10px; border:1px solid var(--border); }
  .readiness-split .seg { display:flex; align-items:center; justify-content:center; font-size:12px; font-weight:700; color:#0b1120; transition:width .3s; }
  .readiness-split .seg.ready, .readiness-split .seg.completed { background:var(--status-done); }
  .readiness-split .seg.not-ready { background:var(--status-blocked); }
  /* "Remaining" renamed to "In Progress" everywhere it's shown - a light,
     non-alarming orange instead of red, since it just means "not Done
     yet", not a problem in itself. */
  .readiness-split .seg.remaining { background:#ffbf78; }

  /* ---- Compact card variant (Sprint Overview, Priority, Bugs/Subtasks) ---- */
  .cards.compact { grid-template-columns:repeat(auto-fit,minmax(100px,1fr)); gap:8px; margin-bottom:14px; }
  .cards.compact .card { padding:8px 10px; border-radius:9px; }
  .cards.compact .card .num { font-size:16px; }
  .cards.compact .card .label { font-size:8.8px; margin-top:2px; }
  .cards.compact.subgroup { margin-bottom:0; }
  .overview-divider { border:none; border-top:1px solid var(--border); margin:2px 0 14px; }

  /* ---- Refresh button, moved to the right, light-green accent ---- */
  .refresh-btn.accent-green { background:#e3f9ec; border-color:#8fe0b2; color:#0f7a42; }
  .refresh-btn.accent-green:hover { background:#cff3dc; border-color:#6fd39c; }

  /* ---- Current-sprint badge, next to the sprint selector ---- */
  .current-sprint-badge { display:inline-flex; align-items:center; gap:5px; background:#e0f2fe; color:#075985; border:1px solid #93d3f7; padding:5px 12px; border-radius:20px; font-size:11.5px; font-weight:700; }
  .current-sprint-badge .dot { width:6px; height:6px; border-radius:50%; background:#0ea5e9; display:inline-block; }

  /* ---- Compact "New Since Last Refresh" badge + dropdown, top-right ---- */
  .new-since-wrap { position:relative; margin-left:auto; }
  .new-since-badge { display:flex; align-items:center; gap:7px; padding:9px 14px; border-radius:8px; border:1px solid var(--border); background:#fff; font-size:12px; font-weight:600; color:var(--text); cursor:pointer; white-space:nowrap; }
  .new-since-badge .count-pill { background:var(--accent1); color:#fff; border-radius:20px; padding:1px 8px; font-size:11px; font-weight:700; }
  .new-since-badge.has-news { border-color:#93d3f7; background:#eef8ff; }
  .new-since-dropdown { display:none; position:absolute; top:calc(100% + 8px); right:0; width:560px; max-width:80vw; max-height:380px; overflow:auto; background:#fff; border:1px solid var(--border); border-radius:12px; box-shadow:0 12px 32px rgba(20,22,30,.16); padding:16px; z-index:30; }
  .new-since-wrap.open .new-since-dropdown { display:block; }

  /* ---- Must Fix Before Deploy: single aggregate metric (compact - see
       .compact-panel below) ---- */
  .single-metric { text-align:center; padding:4px 0 0; }
  .single-metric .num { font-size:34px; font-weight:700; color:var(--accent1); line-height:1; }
  .single-metric .label { font-size:11px; color:var(--muted); text-transform:uppercase; letter-spacing:.04em; margin-top:6px; font-weight:600; }
  .single-metric-breakdown { display:flex; justify-content:center; gap:16px; margin-top:10px; font-size:11.5px; color:var(--muted); }
  .single-metric-breakdown strong { color:var(--text); }
  .compact-panel { padding:16px 20px; }
  .compact-panel h2 { margin-bottom:4px; }

  /* ---- Closed-sprint rollover line at the bottom of Sprint Summary ---- */
  .closed-status-line { margin-top:14px; padding-top:14px; border-top:1px solid #cddcfb; font-size:13px; color:#334; line-height:1.6; }
  .closed-status-line .cs-label { font-weight:700; color:var(--accent1); margin-right:6px; }

  /* ---- Sprint Summary as bullets (instead of one paragraph) ---- */
  .summary-bullets { margin:0; padding-left:20px; }
  .summary-bullets li { font-size:13.5px; line-height:1.6; color:#334; margin-bottom:6px; }
  .summary-bullets li:last-child { margin-bottom:0; }

  /* ---- Slim meta line (auto-refresh / built-at / New Since Last
       Refresh) - tucked below the main header controls instead of
       crowding the primary action row. ---- */
  .header-meta { display:flex; align-items:center; gap:14px; margin-top:6px; font-size:11px; color:var(--muted); flex-wrap:wrap; }
  .header-meta #lastRefreshed, .header-meta #autoPollNote { font-size:11px; color:var(--muted); }
  .header-meta .new-since-wrap { margin-left:auto; }

  /* ---- Compact "Sprint/Overall Progress" + "Scrum AI Assistant" mini
       row - replaces the old full-width Ask Anything bar. Progress
       takes most of the row; the Ask box is a small fixed-width widget
       tucked to the right. ---- */
  #progressAskRow { align-items:flex-end; gap:20px; margin-top:10px; }
  .mini-progress { flex:1; min-width:0; }
  .mini-progress-label { font-size:12px; font-weight:700; color:var(--text); margin-bottom:6px; }
  .mini-progress .readiness-split { height:24px; margin-bottom:6px; }
  .mini-progress .formula-note { margin:0; }
  .mini-ask { display:flex; align-items:center; gap:8px; flex:0 0 auto; max-width:400px; }
  .mini-ask-title { font-size:11.5px; font-weight:700; color:var(--accent1); white-space:nowrap; display:flex; align-items:center; }
  .mini-ask input { padding:8px 10px; font-size:12px; border-radius:8px; border:1px solid var(--border); width:150px; background:#fff; }
  .mini-ask .refresh-btn { padding:8px 12px; font-size:12px; white-space:nowrap; }

  /* ---- AI Recommendations (below Deployment Readiness) - only shown
       when the readiness verdict is Not Ready ("Red"), reusing the
       already-computed Must Fix Before Deploy action items so the
       suggestions always match the numbers elsewhere on the page. ---- */
  .ai-recommend { margin-top:16px; padding-top:14px; border-top:1px solid var(--border); }
  .ai-recommend h3 { font-size:11.5px; color:var(--risk-high); text-transform:uppercase; letter-spacing:.04em; margin:0 0 8px; font-weight:700; }
  .ai-recommend ul { margin:0; padding-left:18px; }
  .ai-recommend li { font-size:12.5px; line-height:1.6; color:var(--text); margin-bottom:6px; }
  .ai-recommend li:last-child { margin-bottom:0; }

  /* ---- Bugs & Subtasks (left) / Regression Test Order (right) - split
       into two exactly equal-width, equal-height halves; Regression Test
       Order still gets an accent border to signal it's the more
       release-critical of the two, without unbalancing the layout. ---- */
  .grid-lower { display:grid; grid-template-columns:1fr 1fr; gap:16px; margin-bottom:20px; align-items:stretch; }
  .panel-emphasis { border-left:4px solid var(--accent1); }
  .panel-emphasis h2 { color:var(--accent1); }

  /* ---- Clickable Key/Title cells straight to Jira (replaces the old
       separate "Open" column everywhere a table has one) ---- */
  .link-cell { color:var(--text); text-decoration:none; }
  .link-cell:hover { color:var(--accent1); text-decoration:underline; }

  /* ---- Scrum AI Assistant / Ask buttons - light, transparent
       pastel-blue instead of a solid saturated blue block, so they read
       as part of the same soft palette as the refresh/select controls
       while still being tinted blue to signal "AI action". Darkened one
       notch from the first pastel pass (which read as too washed-out/
       barely tinted) so the blue tint is clearly visible at a glance.
       Declared after .refresh-btn/.refresh-btn:hover so it wins on
       equal specificity without needing !important. ---- */
  .ai-action-btn { border-color:#a8bdf0; background:#dbe4ff; color:var(--accent1); }
  .ai-action-btn:hover { background:#c7d6fb; border-color:#8fa8e8; }
"""

def sidebar_html(active):
    """Dark left-nav shared by dashboard.html, dashboard_details.html and
    formulas_methodology.html, so switching between them feels like one
    product with a persistent shell instead of three separate tools.
    `active` is one of 'dashboard' | 'details' | 'formulas', used to
    highlight the current page."""
    def link(href, label, key, external=False):
        cls = "active" if key == active else ""
        target = ' target="_blank"' if external else ""
        arrow = " &#8599;" if external else ""
        return f'<a class="{cls}" href="{href}"{target}>{label}{arrow}</a>'
    return f"""<div class="app-shell"><div class="sidebar">
  <div class="brand-name">DeliverAI 360</div>
  <div class="brand-tag">AI Scrum Master</div>
  <nav>
    {link('dashboard.html', 'Sprint Dashboard', 'dashboard')}
    {link('dashboard_details.html', 'Full Backlog', 'details')}
    {link('formulas_methodology.html', 'Formulas &amp; Methodology', 'formulas')}
    {link('http://127.0.0.1:5050/', 'Scrum AI Assistant', 'assistant', external=True)}
  </nav>
  <div class="foot">DeliverAI 360</div>
</div><div class="page">"""

HEAD_TAGS = """<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@400;500;600;700&display=swap" rel="stylesheet">
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.0/chart.umd.min.js"></script>"""

# =======================================================================
# dashboard.html - numbers, gauges, charts and summaries only. Every
# clickable card opens dashboard_details.html in a new tab, scoped via
# query-string params (view/sprint/status/module/priorityBucket/keys/
# hasDeps/notStatus/level/priority) so it lands directly on the right
# rows already filtered - no raw ticket table lives on this page.
# =======================================================================
HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>DeliverAI 360 - Sprint Dashboard</title>
""" + HEAD_TAGS + """
<style>
""" + SHARED_CSS + """
</style>
</head>
<body>
""" + sidebar_html('dashboard') + """
<header>
  <h1>DeliverAI 360 - Sprint Dashboard</h1>
  <p id="subtitle"></p>
  <div class="header-controls">
    <select id="sprintSelect"></select>
    <button class="refresh-btn" id="fullBacklogBtn" type="button">Full Backlog &#8599;</button>
    <a class="refresh-btn ai-action-btn" href="http://127.0.0.1:5050/" target="_blank"><svg width="15" height="15" viewBox="0 0 36 36" style="vertical-align:-3px;margin-right:3px;" aria-hidden="true"><circle cx="18" cy="15" r="6" fill="currentColor"/><circle cx="15.5" cy="15" r="1.3" fill="#fff"/><circle cx="20.5" cy="15" r="1.3" fill="#fff"/><path d="M9 27c1-4.5 5-7 9-7s8 2.5 9 7" fill="currentColor" opacity="0.85"/></svg>Scrum AI Assistant &#8599;</a>
    <button class="refresh-btn accent-green" id="refreshBtn" style="margin-left:auto;"><span class="spin">&#8635;</span> Refresh</button>
  </div>
  <div class="header-meta" id="headerMeta">
    <span id="lastRefreshed"></span>
    <span id="autoPollNote"></span>
    <div class="new-since-wrap" id="newSinceWrap">
      <div class="new-since-badge" id="newSinceBadge"></div>
      <div class="new-since-dropdown" id="newSinceDropdown">
        <p id="newSinceNote" style="font-size:11.5px;color:var(--muted);margin:0 0 12px;"></p>
        <table id="newSinceTable" style="display:none;">
          <thead><tr><th>Key</th><th>Type</th><th>Title</th><th>Module</th><th>Priority</th><th>Status</th><th>Points</th><th>Sprint</th></tr></thead>
          <tbody id="newSinceBody"></tbody>
        </table>
      </div>
    </div>
  </div>
  <div class="header-controls" id="progressAskRow">
    <div class="mini-progress">
      <div class="mini-progress-label" id="miniProgressLabel">Sprint Progress</div>
      <div class="readiness-split" id="progressSplit"></div>
      <p class="formula-note" id="progressFormula"></p>
    </div>
    <div class="mini-ask">
      <span class="mini-ask-title"><svg width="14" height="14" viewBox="0 0 36 36" style="vertical-align:-2px;margin-right:3px;" aria-hidden="true"><circle cx="18" cy="15" r="6" fill="currentColor"/><circle cx="15.5" cy="15" r="1.3" fill="#fff"/><circle cx="20.5" cy="15" r="1.3" fill="#fff"/><path d="M9 27c1-4.5 5-7 9-7s8 2.5 9 7" fill="currentColor" opacity="0.85"/></svg>Scrum AI Assistant</span>
      <input type="text" id="askAnythingInput" placeholder="Ask anything...">
      <button id="askAnythingBtn" type="button" class="refresh-btn ai-action-btn">Ask &#8599;</button>
    </div>
  </div>
</header>
<div class="wrap">
  <div class="sample-banner" id="sampleBanner"></div>
  <div class="grid2">
    <div class="ai-summary" id="aiSummary" style="display:none;">
      <h2>Sprint Summary <span class="badge" id="summarySourceBadge" style="font-size:9px;vertical-align:middle;"></span></h2>
      <ul class="summary-bullets" id="aiSummaryList"></ul>
      <div class="closed-status-line" id="closedStatusLine" style="display:none;"></div>
    </div>
    <div class="panel compact-panel">
      <h2>Must Fix Before Deploy</h2>
      <p class="formula-note" style="margin:-6px 0 8px;">Cascading Blockers + Critical Stories + Regression Modules, added together - click the number to open the matching tickets in a new tab.</p>
      <div class="single-metric" id="mustFixMetric"></div>
    </div>
  </div>
  <div class="panel" style="margin-bottom:20px;">
    <h2>Sprint Overview</h2>
    <div class="cards compact" id="overviewCards"></div>
    <hr class="overview-divider">
    <div class="cards compact subgroup" id="cards"></div>
  </div>

  <div class="grid3">
    <div class="panel">
      <h2>Deployment Readiness</h2>
      <div class="gauge-wrap">
        <div class="gauge-score" id="gaugeScore"></div>
        <div class="gauge-verdict" id="gaugeVerdict"></div>
      </div>
      <div id="deductions"></div>
      <div class="ai-recommend" id="aiRecommend" style="display:none;"></div>
    </div>
    <div class="panel">
      <h2>Priority (High / Medium / Low)</h2>
      <p class="formula-note" style="margin:-6px 0 16px;">Each bucket's total and per-status breakdown - click any number to open the matching stories in a new tab.</p>
      <div id="priorityLevelGroups"></div>
    </div>
  </div>

  <!-- Hidden per request (kept in code, not deleted, for possible future use) -->
  <div class="grid2" id="sprintReadinessPctSection" style="display:none;">
    <div class="panel">
      <h2>Sprint Readiness %</h2>
      <div class="readiness-split" id="readinessSplit"></div>
      <p class="formula-note" id="readinessFormula"></p>
    </div>
  </div>

  <!-- Hidden per request (kept in code, not deleted, for possible future use) -->
  <div class="grid3" id="riskLevelSection" style="display:none;">
    <div class="panel">
      <h2>Risk (High / Medium / Low)</h2>
      <div class="cards" id="riskLevelCards"></div>
      <p class="formula-note" id="riskLevelFormula"></p>
    </div>
  </div>

  <!-- Hidden per request (kept in code, not deleted, for possible future use) -->
  <div class="grid2" id="storyPointsDepsSection" style="display:none;">
    <div class="panel">
      <h2>Story Points</h2>
      <div class="cards" id="storyPointCards"></div>
      <p class="formula-note" id="velocityNote"></p>
    </div>
    <div class="panel">
      <h2>Dependencies</h2>
      <div class="cards" id="dependencyCards"></div>
    </div>
  </div>

  <div class="grid-lower">
    <div class="panel">
      <h2>Bugs &amp; Subtasks</h2>
      <p class="formula-note" style="margin:-6px 0 12px;">
        Fetched and normalized the same way as Stories, but kept separate here - Total Stories and every
        Story-based formula on this page are unaffected by these counts. Click any count to view the full
        ticket list in a new tab.
      </p>
      <h3>Bugs</h3>
      <div class="cards compact" id="bugCards"></div>
      <h3 style="margin-top:14px;">Subtasks (by Type)</h3>
      <div class="cards compact" id="subtaskCards"></div>
    </div>
    <div class="panel panel-emphasis">
      <h2>Regression Test Order</h2>
      <p class="formula-note" style="margin:-6px 0 16px;">Numbers only - click a count to open the full module-by-module test order and reasoning in a new tab.</p>
      <div class="cards" id="regressionCards"></div>
    </div>
  </div>

  <!-- Hidden per request (kept in code, not deleted, for possible future use) -->
  <div class="grid2" id="pieChartsSection" style="display:none;">
    <div class="panel"><h2>Status Distribution</h2><canvas id="statusChart" height="180"></canvas></div>
    <div class="panel"><h2>Priority Distribution</h2><canvas id="priorityChart" height="180"></canvas></div>
  </div>
  <!-- Hidden per request (kept in code, not deleted, for possible future use) -->
  <div class="panel" id="storyPointsByModuleSection" style="margin-bottom:28px; display:none;">
    <h2>Story Points by Module</h2>
    <canvas id="moduleChart" height="140"></canvas>
  </div>

  <!-- Epic-level sections, deliberately last on the page - see Epic Health
       Snapshot panel below for why. -->
  <div class="panel" style="margin-bottom:28px;">
    <h2>Epic Status Breakdown</h2>
    <p class="formula-note" style="margin:-6px 0 16px;">This sprint's stories per epic, by status - To Do, In Progress, Blocked, Done. Same epic order as the Epic Health Snapshot cards below.</p>
    <div id="epicStatusChartWrap" style="position:relative;"><canvas id="epicStatusChart"></canvas></div>
  </div>

  <div class="panel" style="margin-bottom:28px;">
    <h2>Epic Health Snapshot</h2>
    <p class="formula-note" style="margin:-6px 0 16px;">Epic-level view (module = epic), so this sits at the end of the page rather than alongside sprint-scoped cards above. Each card shows this sprint's slice next to the epic's totals across every sprint.</p>
    <div class="module-grid" id="moduleGrid"></div>
  </div>

  <div class="panel" id="formulasPanel" style="margin-top:24px;">
    <h2>Formulas &amp; Methodology</h2>
    <p style="font-size:12.5px;color:var(--muted);margin:-6px 0 16px;">
      Same for every sprint - this is the exact math behind every number, summary, and chart above, pulled
      directly from the pipeline's source code so it can't drift out of sync with what's actually calculated.
    </p>
    <button type="button" class="refresh-btn" id="formulasBtn">View Formulas &amp; Methodology &#8599;</button>
  </div>
</div>
</div></div>
<script>
const DATA = __DATA_JSON__;

// Canvas charts can't use CSS variables (var(--x)) as fillStyle, so we
// keep a plain hex-code copy of the palette here just for Chart.js.
const CHART_STATUS_COLORS = ['#fbbf24','#34d399','#7dd3fc','#38bdf8','#fb7185','#c084fc','#2dd4bf'];
const CHART_PRIORITY_COLORS = ['#f43f5e','#fb923c','#facc15','#4ade80'];
const CHART_ACCENT = '#1d4ed8';
const CHART_TEXT_COLOR = '#5b5f68';

const STATUS_COLOR = {"Done":"var(--status-done)","In Progress":"var(--status-inprogress)",
  "In Review":"var(--status-inreview)","Blocked":"var(--status-blocked)","To Do":"var(--status-todo)",
  "Ready for Testing":"var(--status-readyfortesting)","UAT Ready":"var(--status-uatready)"};
const VERDICT_COLOR = {"Ready":"var(--status-done)","Ready with Caution":"var(--status-inprogress)","Not Ready":"var(--status-blocked)"};

let statusChartInstance = null, priorityChartInstance = null, moduleChartInstance = null, epicStatusChartInstance = null;
let currentSprint = DATA.default_sprint;

// Chart.js v4 doesn't ship a data-labels plugin, and this build only
// loads the base chart.umd.min.js from CDN (see HEAD_TAGS in
// build_dashboard.py) - so the Epic Status Breakdown bar graph's "show
// the value on each segment" requirement (see item 16 of the dashboard
// rework) is done with a tiny inline plugin instead of pulling in a new
// dependency. Skips zero-height segments so labels don't pile up.
const barValueLabelPlugin = {
  id: 'barValueLabelPlugin',
  afterDatasetsDraw(chart) {
    const { ctx } = chart;
    chart.data.datasets.forEach((dataset, di) => {
      const meta = chart.getDatasetMeta(di);
      if (meta.hidden) return;
      meta.data.forEach((bar, i) => {
        const value = dataset.data[i];
        if (!value) return;
        ctx.save();
        ctx.fillStyle = '#0b1120';
        ctx.font = 'bold 11px "Space Grotesk", sans-serif';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        // For horizontal bars, bar.x is the segment's outer edge and
        // bar.base is its inner edge (start), not its center - averaging
        // the two gives the true midpoint of this specific segment so the
        // value sits in the middle of its own color block instead of
        // pinned to the end. bar.y is already vertically centered.
        const labelX = (typeof bar.base === 'number') ? (bar.x + bar.base) / 2 : bar.x;
        ctx.fillText(String(value), labelX, bar.y);
        ctx.restore();
      });
    });
  },
};

// ---- Every clickable card on this page opens dashboard_details.html in
// a new tab instead of showing a raw ticket table inline - this page is
// numbers/gauges/charts only. openDetails() builds the query string from
// whatever params the calling card supplies (view + optional status /
// module / priority / priorityBucket / notStatus / hasDeps / keys /
// level), always scoped to the currently selected sprint. ----
function openDetails(view, params) {
  const qs = new URLSearchParams({view, sprint: currentSprint, ...(params || {})});
  window.open('dashboard_details.html?' + qs.toString(), '_blank');
}
window.__cardHandlers = {};

// ---- Sprint selector (newest sprint first - see sprint_order in
// build_dashboard.py) - the sprint Jira's own calendar says is
// currently active (or, for label-only sprints with no real Jira dates
// yet, whichever one's extrapolated window contains today) is tagged
// "(Current)" right in the dropdown option text. ----
const sprintSel = document.getElementById('sprintSelect');
DATA.sprint_order.forEach(name => {
  const info = DATA.by_sprint[name];
  let tag = info.is_sample ? ' (Sample)' : info.is_mixed && name !== DATA.default_sprint ? '' : '';
  if (name === DATA.current_sprint) tag += ' (Current)';
  sprintSel.innerHTML += `<option value="${name}">${name}${tag}</option>`;
});
sprintSel.value = currentSprint;
sprintSel.addEventListener('change', () => renderSprint(sprintSel.value));
// Current sprint is already flagged with "(Current)" in the option text
// above, so no separate badge is needed taking up header space.

document.getElementById('fullBacklogBtn').addEventListener('click', () => openDetails('backlog', {}));

// ---- Ask Anything ----
// This dashboard is a static file with no backend, so free-text Q&A can't
// run here directly (an API key can't live in a static HTML file). Instead,
// hand the question off to the AI Assistant server (assistant_server.py,
// see the "AI Assistant" button above) via a ?q= param - assistant.html
// reads it on load and asks it automatically, pre-scoped to whichever
// sprint is currently selected on this dashboard.
function askAnything() {
  const q = document.getElementById('askAnythingInput').value.trim();
  if (!q) return;
  const qs = new URLSearchParams({q, sprint: currentSprint});
  window.open('http://127.0.0.1:5050/?' + qs.toString(), '_blank');
}
document.getElementById('askAnythingBtn').addEventListener('click', askAnything);
document.getElementById('askAnythingInput').addEventListener('keydown', e => {
  if (e.key === 'Enter') { e.preventDefault(); askAnything(); }
});

// ---- Refresh button ----
// This dashboard is a fully static, self-contained HTML file - all data
// was baked in at build time (see the "Built" timestamp below). There's
// no live server to pull fresh Jira data from, so Refresh re-renders the
// currently selected sprint from that embedded data. To pull in new
// Jira data, re-run `python orchestrator.py` (or `python
// build_dashboard.py`) and reopen this file.
document.getElementById('refreshBtn').addEventListener('click', function () {
  this.classList.remove('spinning');
  void this.offsetWidth; // restart the CSS animation
  this.classList.add('spinning');
  renderSprint(currentSprint);
  document.getElementById('lastRefreshed').textContent =
    `Refreshed ${new Date().toLocaleTimeString()} (data built ${DATA.built_at})`;
});

function renderSprint(sprintKey) {
  currentSprint = sprintKey;
  const D = DATA.by_sprint[sprintKey];

  document.getElementById('subtitle').textContent =
    `Project ${DATA.project_key} | ${sprintKey} | ${D.total_stories} stories | ${D.total_points} points | Built ${DATA.built_at}`;

  // Sample-data banner - shown for sprints that are entirely (or
  // partly, in the All Sprints view) local preview data not yet in
  // real Jira (see build_sample_new_sprints.py).
  const banner = document.getElementById('sampleBanner');
  if (D.is_sample) {
    banner.style.display = 'flex';
    banner.innerHTML = `&#9888;&#65039; This sprint is local <strong>sample/preview data</strong> (${D.sample_count} stories)` +
      ` - not yet created in real Jira. Run <code>upload_to_jira.py</code> to publish it.`;
  } else if (D.is_mixed) {
    banner.style.display = 'flex';
    banner.innerHTML = `&#9888;&#65039; Combined view: ${D.real_count} real Jira stor${D.real_count===1?'y':'ies'} + ` +
      `${D.sample_count} local sample stor${D.sample_count===1?'y':'ies'} not yet created in real Jira.`;
  } else {
    banner.style.display = 'none';
  }

  // AI Sprint Summary panel - only shown for the bucket it was
  // actually generated from (see build_panel_data() in build_dashboard.py).
  const aiSummary = document.getElementById('aiSummary');
  if (D.sprint_summary_text) {
    aiSummary.style.display = 'block';
    const bullets = (D.sprint_summary_bullets && D.sprint_summary_bullets.length)
      ? D.sprint_summary_bullets : [D.sprint_summary_text];
    document.getElementById('aiSummaryList').innerHTML = bullets.map(b => `<li>${b}</li>`).join('');
    const badge = document.getElementById('summarySourceBadge');
    const SOURCE_LABEL = {"ai": "AI-generated (Claude)", "rule-based": "Rule-based (no AI key/network)", "none": ""};
    const SOURCE_COLOR = {"ai": "var(--status-done)", "rule-based": "var(--status-inprogress)", "none": "#999"};
    badge.textContent = SOURCE_LABEL[D.summary_source] || '';
    badge.style.background = SOURCE_COLOR[D.summary_source] || '#999';
    badge.style.display = D.summary_source ? 'inline-block' : 'none';
  } else {
    aiSummary.style.display = 'none';
  }

  // ---- Closed Sprint status line - last line of the Sprint Summary
  // panel, only for a sprint Jira itself has marked complete. Completed
  // = Done stories/points in this sprint's snapshot; Rolled Over =
  // everything else (didn't finish before the sprint closed, so it
  // moved on to a later sprint or the backlog). ----
  const closedLine = document.getElementById('closedStatusLine');
  if (D.is_closed_sprint && D.closed_summary) {
    const cs = D.closed_summary;
    const rolloverKeysCsv = cs.rollover_keys.join(',');
    closedLine.style.display = 'block';
    closedLine.innerHTML = `<span class="cs-label">Closed Status:</span>${sprintKey} is closed - ` +
      `<strong>${cs.completed_stories} of ${cs.total_stories} stories completed</strong> ` +
      `(<a class="link" href="javascript:void(0)" onclick="openDetails('backlog', {status:'Done'})">${cs.completed_points} of ${cs.total_points} story points</a>), ` +
      `<strong>${cs.rollover_stories} stories rolled over</strong> ` +
      `(${cs.rollover_points} story points) ` +
      (cs.rollover_stories ? `<a class="link" href="javascript:void(0)" onclick="openDetails('backlog', {keys:'${rolloverKeysCsv}'})">view rolled-over tickets &#8599;</a>` : 'to the next sprint / backlog.');
  } else {
    closedLine.style.display = 'none';
  }

  function renderCardGroup(elId, defs, handlerKey) {
    document.getElementById(elId).innerHTML = defs.map(([label, num, , color], i) =>
      `<div class="card clickable" title="Opens full details in a new tab" onclick="window.__cardHandlers.${handlerKey}[${i}]()">` +
      `<div class="num"${color ? ` style="color:${color}"` : ''}>${num}</div><div class="label">${label}</div></div>`).join('');
    window.__cardHandlers[handlerKey] = defs.map(d => d[2]);
  }

  // NOTE: "Total Stories" and "Blocked" used to be duplicated here (they
  // already appear in the Sprint Overview card group right below) -
  // removed so each number appears exactly once on the page.
  const cards = [
    ["Total Story Points", D.total_points, () => openDetails('backlog', {})],
    ["Cascading Blockers", D.cascading_blockers.length, () => openDetails('cascading', {})],
    ["Unmet Dependencies", D.unmet_dependency_count, () => openDetails('backlog', {keys: D.unmet_dependency_keys.join(',')})],
    ["Cross-Module Deps", D.cross_module_dependency_count, () => openDetails('backlog', {keys: D.cross_module_dependency_keys.join(',')})],
  ];
  renderCardGroup('cards', cards, 'cards');

  // ---- Sprint Overview: one "Status: ..." tile per workflow status ----
  const ov = D.sprint_overview;
  const overviewCards = [
    ["Total Stories", ov.total_stories, () => openDetails('backlog', {})],
    ["Status: To Do", ov.to_do, () => openDetails('backlog', {status: 'To Do'})],
    ["Status: In Progress", ov.in_progress, () => openDetails('backlog', {status: 'In Progress'})],
    ["Status: In Review", ov.in_review, () => openDetails('backlog', {status: 'In Review'})],
    ["Status: Blocked", ov.blocked, () => openDetails('backlog', {status: 'Blocked'})],
    ["Status: Ready for Testing", ov.ready_for_testing, () => openDetails('backlog', {status: 'Ready for Testing'})],
    ["Status: UAT Ready", ov.uat_ready, () => openDetails('backlog', {status: 'UAT Ready'})],
    ["Status: Done", ov.completed, () => openDetails('backlog', {status: 'Done'})],
  ];
  renderCardGroup('overviewCards', overviewCards, 'overviewCards');

  // ---- Sprint Readiness % (Ready vs Not Ready) ----
  const rp = D.sprint_readiness_pct;
  document.getElementById('readinessSplit').innerHTML = rp.ready_count + rp.not_ready_count === 0
    ? '<div class="table-empty">No stories in this sprint.</div>'
    : `<div class="seg ready" style="width:${rp.ready_pct}%">${rp.ready_pct >= 12 ? rp.ready_pct + '% Ready' : ''}</div>` +
      `<div class="seg not-ready" style="width:${rp.not_ready_pct}%">${rp.not_ready_pct >= 12 ? rp.not_ready_pct + '% Not Ready' : ''}</div>`;
  document.getElementById('readinessFormula').textContent =
    `Ready ${rp.ready_pct}% (${rp.ready_count} stories: Done / UAT Ready / Ready for Testing) . ` +
    `Not Ready ${rp.not_ready_pct}% (${rp.not_ready_count} stories: To Do / In Progress / Blocked). ` +
    `Formula: Ready stories / Total stories x 100.`;

  // ---- Sprint/Overall Progress (Completed vs In Progress) - "All
  // Sprints" gets the "Overall Progress" label instead, since it's
  // aggregating multiple sprints at once rather than tracking one. ----
  const sp = D.sprint_progress;
  document.getElementById('miniProgressLabel').textContent =
    sprintKey === 'All Sprints' ? 'Overall Progress' : 'Sprint Progress';
  document.getElementById('progressSplit').innerHTML = sp.total_stories === 0
    ? '<div class="table-empty">No stories in this sprint.</div>'
    : `<div class="seg completed" style="width:${sp.progress_pct}%">${sp.progress_pct >= 12 ? sp.progress_pct + '% Done' : ''}</div>` +
      `<div class="seg remaining" style="width:${100 - sp.progress_pct}%">${100 - sp.progress_pct >= 12 ? (100 - sp.progress_pct).toFixed(1) + '% In Progress' : ''}</div>`;
  document.getElementById('progressFormula').textContent =
    `${sp.completed_stories} of ${sp.total_stories} stories Completed, ${sp.remaining_stories} In Progress. ` +
    `Formula: Completed stories / Total stories x 100.`;

  // ---- Risk High/Medium/Low ----
  const rl = D.risk_levels;
  const RISK_COLOR = {"High":"var(--risk-high)","Medium":"var(--risk-medium)","Low":"var(--risk-low)"};
  const riskLevelCards = [
    ["High", rl.high, () => openDetails('risk', {level: 'High'}), RISK_COLOR.High],
    ["Medium", rl.medium, () => openDetails('risk', {level: 'Medium'}), RISK_COLOR.Medium],
    ["Low", rl.low, () => openDetails('risk', {level: 'Low'}), RISK_COLOR.Low],
  ].map(([label, num, fn, color]) => [`${label} Risk`, num, fn, color]);
  renderCardGroup('riskLevelCards', riskLevelCards, 'riskLevelCards');
  document.getElementById('riskLevelFormula').textContent =
    `Every story is risk-scored (Blocked, blocking others, depending on unfinished/Blocked work, priority weight - ` +
    `see Formulas & Methodology below). High = score >= 7, Medium = score >= 4, Low = below that (includes stories ` +
    `with no dependency involvement, which score 0).`;

  // ---- Priority (High/Medium/Low) with a per-status breakdown - e.g.
  // "High Priority: 45 total - 12 In Progress, 20 Done, 8 To Do, 5 UAT
  // Ready". Every number (the bucket total, and each status count within
  // it) is its own clickable card straight to the matching rows. ----
  const PRIORITY_BUCKET_COLOR = {"High":"var(--priority-high)","Medium":"var(--priority-medium)","Low":"var(--priority-low)"};
  const psb = D.priority_status_breakdown;
  document.getElementById('priorityLevelGroups').innerHTML = ['High', 'Medium', 'Low'].map(bucket => {
    const info = psb[bucket];
    const groupId = `priorityGroup_${bucket}`;
    return `
      <div style="margin-bottom:14px;">
        <h3 style="color:${PRIORITY_BUCKET_COLOR[bucket]};text-transform:none;letter-spacing:0;font-size:12.5px;">
          ${bucket} Priority - ${info.total} total
        </h3>
        <div class="cards compact" id="${groupId}"></div>
      </div>`;
  }).join('');
  ['High', 'Medium', 'Low'].forEach(bucket => {
    const info = psb[bucket];
    const defs = [
      [`${bucket} Priority (Total)`, info.total, () => openDetails('backlog', {priorityBucket: bucket}), PRIORITY_BUCKET_COLOR[bucket]],
      ...Object.entries(info.by_status).map(([status, n]) =>
        [status, n, () => openDetails('backlog', {priorityBucket: bucket, status}), STATUS_COLOR[status]]),
    ];
    renderCardGroup(`priorityGroup_${bucket}`, defs, `priorityGroup_${bucket}`);
  });

  // ---- Story Points: Total / Completed / Remaining / Velocity ----
  const sps = D.story_points_summary;
  const storyPointCards = [
    ["Total Story Points", sps.total_points, () => openDetails('backlog', {})],
    ["Completed", sps.completed_points, () => openDetails('backlog', {status: 'Done'})],
    ["Remaining", sps.remaining_points, () => openDetails('backlog', {notStatus: 'Done'})],
    ["Velocity", sps.velocity, () => openDetails('backlog', {status: 'Done'})],
  ];
  renderCardGroup('storyPointCards', storyPointCards, 'storyPointCards');
  document.getElementById('velocityNote').textContent = `Velocity: ${sps.velocity_basis}.`;

  // ---- Dependencies: Total / Unmet / Cascading ----
  const deps = D.dependencies_summary;
  const dependencyCards = [
    ["Total Dependencies", deps.total_dependencies, () => openDetails('backlog', {hasDeps: '1'})],
    ["Unmet Dependencies", deps.unmet_dependencies, () => openDetails('backlog', {keys: D.unmet_dependency_keys.join(',')})],
    ["Cascading Blockers", deps.cascading_blockers, () => openDetails('cascading', {})],
  ];
  renderCardGroup('dependencyCards', dependencyCards, 'dependencyCards');

  // ---- Bugs & Subtasks: counts only - click any to open the full list ----
  const bs = D.bugs_subtasks;
  const bugCards = [["Total Bugs", bs.bug_count, () => openDetails('bugs', {})],
    ...Object.entries(bs.bug_status_breakdown).map(([s, n]) => [s, n, () => openDetails('bugs', {status: s})])];
  renderCardGroup('bugCards', bugCards, 'bugCards');
  const subtaskCards = [["Total Subtasks", bs.subtask_count, () => openDetails('subtasks', {})],
    ...Object.entries(bs.subtask_type_breakdown).map(([t, n]) => [t, n, () => openDetails('subtasks', {type: t})])];
  renderCardGroup('subtaskCards', subtaskCards, 'subtaskCards');

  // ---- Regression Test Order: counts only - click to open the full table ----
  const regSum = D.regression_summary;
  const regressionCards = [
    ["Modules to Test", regSum.total_modules, () => openDetails('regression', {})],
    ["High Priority", regSum.high, () => openDetails('regression', {priority: 'High'})],
    ["Medium Priority", regSum.medium, () => openDetails('regression', {priority: 'Medium'})],
    ["Low Priority", regSum.low, () => openDetails('regression', {priority: 'Low'})],
  ];
  renderCardGroup('regressionCards', regressionCards, 'regressionCards');

  const gaugeColor = VERDICT_COLOR[D.readiness_verdict] || '#999';
  document.getElementById('gaugeScore').style.color = gaugeColor;
  document.getElementById('gaugeScore').textContent = `${D.readiness_score}/100`;
  const verdictEl = document.getElementById('gaugeVerdict');
  verdictEl.textContent = D.readiness_verdict;
  verdictEl.style.background = gaugeColor;
  document.getElementById('deductions').innerHTML =
    '<div class="deduct-label">POINTS DEDUCTED</div>' +
    Object.entries(D.readiness_deductions).map(([k, v]) =>
      `<div class="deduction-row"><span>${k.replaceAll('_',' ')}</span><strong>-${v}</strong></div>`).join('') +
    `<div class="deduct-reason">${D.readiness_reasoning}</div>`;

  // ---- AI Recommendations: only surfaced when the readiness verdict is
  // "Not Ready" (Red) - reuses the same Must Fix Before Deploy action
  // items already computed above, so the suggestions can never drift
  // out of sync with the numbers shown elsewhere on this page. Gives
  // Scrum Masters/POs an immediate "what do I do about this" answer
  // instead of just a score. ----
  const recommendEl = document.getElementById('aiRecommend');
  if (D.readiness_verdict === 'Not Ready') {
    const actions = (D.must_fix || []).map(i => i.action);
    recommendEl.style.display = 'block';
    recommendEl.innerHTML = `<h3>&#9888;&#65039; Recommended Actions</h3><ul>` +
      (actions.length ? actions.map(a => `<li>${a}</li>`).join('')
        : '<li>Review blockers and unmet dependencies before this release.</li>') +
      `</ul>`;
  } else {
    recommendEl.style.display = 'none';
  }

  // ---- Must Fix Before Deploy: Cascading Blockers + Critical Stories +
  // Regression Modules added into one aggregate number - click it to
  // open the combined ticket list (cascading + critical - regression
  // items are whole modules, not individual tickets) in a new tab. ----
  const mf = D.must_fix_summary;
  const combinedKeysCsv = mf.combined_keys.join(',');
  const criticalKeysCsv = mf.critical_keys.join(',');
  document.getElementById('mustFixMetric').innerHTML = `
    <div class="num" style="cursor:pointer;" onclick="openDetails('backlog', {keys:'${combinedKeysCsv}'})">${mf.total_count}</div>
    <div class="label">Total Items to Fix Before Deploy</div>
    <div class="single-metric-breakdown">
      <span onclick="openDetails('cascading', {})" style="cursor:pointer;"><strong>${mf.cascading_count}</strong> Cascading Blockers</span>
      <span onclick="openDetails('backlog', {keys:'${criticalKeysCsv}'})" style="cursor:pointer;"><strong>${mf.critical_count}</strong> Critical Stories</span>
      <span onclick="openDetails('regression', {priority: 'High'})" style="cursor:pointer;"><strong>${mf.regression_module_count}</strong> Regression Modules</span>
    </div>`;

  // ---- Epic Health Snapshot (module = epic-level grouping - see
  // classify_subtask_type()'s neighboring comments in build_dashboard.py
  // for why "module" doubles as "epic" here). Each card now shows this
  // sprint's slice next to the same epic's totals across every sprint
  // combined, instead of one paragraph of AI prose - e.g. "This sprint:
  // 5 stories, 2 blocked. Epic level: 55 stories, 10 blocked." Cards are
  // in the same worst-score-first order as the Epic Status Breakdown bar
  // graph above it (both iterate D.readiness_modules). ----
  const epicTotals = D.epic_totals || {};
  document.getElementById('moduleGrid').innerHTML = Object.entries(D.readiness_modules).map(([mod, info]) => {
    const epic = epicTotals[mod] || { story_count: info.story_count, blocked_count: info.blocked_count };
    return `
    <div class="module-card">
      <div class="module-card-top">
        <span class="module-name">${mod}</span>
        <span class="module-score" style="color:${VERDICT_COLOR[info.verdict]||'#999'}">${info.score}</span>
      </div>
      <span class="badge module-verdict" style="background:${VERDICT_COLOR[info.verdict]||'#999'}">${info.verdict}</span>
      <div class="module-stats">
        This sprint: ${info.blocked_count}/${info.story_count} blocked &middot; ${info.cascading_blockers_in_module} cascading blocker(s)<br>
        Epic level (all sprints): ${epic.blocked_count}/${epic.story_count} blocked
      </div>
    </div>`;
  }).join('') || '<div class="table-empty">No epics in this sprint.</div>';

  // ---- Epic Status Breakdown bar graph: this sprint's stories per epic,
  // stacked by status bucket (To Do/In Progress/Blocked/Done), value
  // labeled on each segment. Same epic order as the cards above
  // (Object.keys(D.readiness_modules), worst-score-first). ----
  const epicNames = Object.keys(D.readiness_modules);
  const epicBar = m => (D.by_module[m] && D.by_module[m].status_bar) || { to_do: 0, in_progress: 0, blocked: 0, done: 0 };
  if (epicStatusChartInstance) epicStatusChartInstance.destroy();
  // Horizontal stacked bars (indexAxis:'y' swaps the value axis onto x and
  // the epic-name axis onto y) in a calm, corporate palette - deliberately
  // not the bright/alerting orange-yellow-red-green set used elsewhere on
  // the page, since this chart is meant to be read calmly at a glance
  // rather than flag urgency.
  // Pastel fills with a noticeably deeper border - saturation/brightness
  // bumped up a second time (the grey "To Do" bucket especially, which
  // was still reading as too washed-out/low-contrast) so all four
  // buckets stay clearly distinguishable for low-vision users or anyone
  // viewing through glasses/a projector, while still reading as
  // soft/non-alerting rather than the bright "danger" reds used for
  // actual risk flags.
  const EPIC_BAR_COLORS = {
    toDo: { bg: '#aebedb', border: '#48597a' },
    inProgress: { bg: '#ffbf40', border: '#9c6100' },
    blocked: { bg: '#e88888', border: '#a12626' },
    done: { bg: '#5ecf94', border: '#0f6b38' },
  };
  document.getElementById('epicStatusChartWrap').style.height =
    Math.max(220, epicNames.length * 42) + 'px';
  epicStatusChartInstance = new Chart(document.getElementById('epicStatusChart'), {
    type: 'bar',
    plugins: [barValueLabelPlugin],
    data: {
      labels: epicNames,
      datasets: [
        { label: 'To Do', data: epicNames.map(m => epicBar(m).to_do), backgroundColor: EPIC_BAR_COLORS.toDo.bg, borderColor: EPIC_BAR_COLORS.toDo.border, borderWidth: 1 },
        { label: 'In Progress', data: epicNames.map(m => epicBar(m).in_progress), backgroundColor: EPIC_BAR_COLORS.inProgress.bg, borderColor: EPIC_BAR_COLORS.inProgress.border, borderWidth: 1 },
        { label: 'Blocked', data: epicNames.map(m => epicBar(m).blocked), backgroundColor: EPIC_BAR_COLORS.blocked.bg, borderColor: EPIC_BAR_COLORS.blocked.border, borderWidth: 1 },
        { label: 'Done', data: epicNames.map(m => epicBar(m).done), backgroundColor: EPIC_BAR_COLORS.done.bg, borderColor: EPIC_BAR_COLORS.done.border, borderWidth: 1 },
      ],
    },
    options: {
      indexAxis: 'y',
      maintainAspectRatio: false,
      plugins: { legend: { position: 'bottom', labels: { boxWidth: 12, font: { size: 11 }, color: CHART_TEXT_COLOR } } },
      scales: {
        x: { stacked: true, beginAtZero: true, ticks: { color: CHART_TEXT_COLOR, precision: 0 } },
        y: { stacked: true, ticks: { color: CHART_TEXT_COLOR } },
      },
    },
  });

  if (statusChartInstance) statusChartInstance.destroy();
  statusChartInstance = new Chart(document.getElementById('statusChart'), {
    type: 'doughnut',
    data: {
      labels: Object.keys(D.status_breakdown),
      datasets: [{ data: Object.values(D.status_breakdown), backgroundColor: CHART_STATUS_COLORS }]
    },
    options: { plugins: { legend: { position: 'bottom', labels: { boxWidth: 12, font: { size: 11 }, color: CHART_TEXT_COLOR } } } }
  });

  if (priorityChartInstance) priorityChartInstance.destroy();
  priorityChartInstance = new Chart(document.getElementById('priorityChart'), {
    type: 'doughnut',
    data: {
      labels: Object.keys(D.priority_breakdown),
      datasets: [{ data: Object.values(D.priority_breakdown), backgroundColor: CHART_PRIORITY_COLORS }]
    },
    options: { plugins: { legend: { position: 'bottom', labels: { boxWidth: 12, font: { size: 11 }, color: CHART_TEXT_COLOR } } } }
  });

  const modNames = Object.keys(D.by_module);
  if (moduleChartInstance) moduleChartInstance.destroy();
  moduleChartInstance = new Chart(document.getElementById('moduleChart'), {
    type: 'bar',
    data: {
      labels: modNames,
      datasets: [{ label: 'Points', data: modNames.map(m => D.by_module[m].total_points), backgroundColor: CHART_ACCENT }]
    },
    options: { indexAxis: 'y', plugins: { legend: { display: false } },
      scales: { x: { beginAtZero: true, ticks: { color: CHART_TEXT_COLOR } }, y: { ticks: { color: CHART_TEXT_COLOR } } } }
  });

  // Risk Summary and Recommendations panels were removed from this page
  // per request (D.risk_summary_text / D.recommendations are still
  // computed upstream by llm_summary_engine.py and remain in DATA for
  // any other consumer, e.g. the AI Assistant - just not rendered here).
}

// ---- Formulas & Methodology ----
// Moved off this page and into its own standalone file
// (formulas_methodology.html, built from FORMULAS_HTML below) so it
// opens in a new tab instead of taking up space at the bottom of the
// main dashboard - same "click to open in a new tab" pattern every
// other card on this page already uses via openDetails().
document.getElementById('formulasBtn').addEventListener('click', () => {
  window.open('formulas_methodology.html', '_blank');
});

// ---- New Since Last Refresh - compact clickable badge up in the
// header (near Ask Scrum AI) that expands a small dropdown with the
// full list, instead of a full-width panel taking up page space.
// Global - not tied to the sprint selector. ----
(function renderNewSinceLastFetch() {
  const ns = DATA.new_since_last_fetch;
  const wrap = document.getElementById('newSinceWrap');
  const badge = document.getElementById('newSinceBadge');
  const note = document.getElementById('newSinceNote');
  const table = document.getElementById('newSinceTable');
  const body = document.getElementById('newSinceBody');
  const PRIORITY_COLOR = {"Highest":"var(--priority-highest)","High":"var(--priority-high)",
    "Medium":"var(--priority-medium)","Low":"var(--priority-low)"};

  badge.addEventListener('click', () => wrap.classList.toggle('open'));
  document.addEventListener('click', e => { if (!wrap.contains(e.target)) wrap.classList.remove('open'); });

  if (!ns || ns.baseline_established) {
    badge.innerHTML = `New Since Last Refresh`;
    note.textContent = 'First fetch on record - nothing to compare against yet. Run the pipeline again after adding stories in Jira to see what changed.';
    return;
  }
  if (!ns.new_count) {
    badge.innerHTML = `New Since Last Refresh <span class="count-pill" style="background:#94a3b8;">0</span>`;
    note.textContent = `No new stories, bugs, or subtasks since the last refresh (checked ${ns.checked_at}).`;
    return;
  }
  badge.classList.add('has-news');
  badge.innerHTML = `New Since Last Refresh <span class="count-pill">${ns.new_count}</span>`;
  note.textContent = `${ns.new_count} new issue(s) added since the last refresh (checked ${ns.checked_at}):`;
  table.style.display = '';
  body.innerHTML = ns.new_issues.map(i => `
    <tr>
      <td>${i.web_url ? `<a class="link-cell" href="${i.web_url}" target="_blank">${i.jira_key}</a>` : i.jira_key}</td>
      <td>${i.issue_type || '-'}</td>
      <td>${i.web_url ? `<a class="link-cell" href="${i.web_url}" target="_blank">${i.title || '-'}</a>` : (i.title || '-')}</td>
      <td>${i.module || '-'}</td>
      <td>${i.priority ? `<span class="badge" style="background:${PRIORITY_COLOR[i.priority]||'#999'}">${i.priority}</span>` : '-'}</td>
      <td>${i.status ? `<span class="badge" style="background:${STATUS_COLOR[i.status]||'#999'}">${i.status}</span>` : '-'}</td>
      <td>${i.story_points ?? '-'}</td>
      <td>${i.sprint_name || '-'}</td>
    </tr>`).join('');
})();

renderSprint(currentSprint);
document.getElementById('lastRefreshed').textContent = `Data built ${DATA.built_at}`;

// ---- Auto-reload: pairs with auto_refresh.py, which rebuilds this file
// against live Jira on a timer in the background. Reloading the tab
// re-reads the (now newer) file from disk, so mid-sprint additions show
// up here without a manual Refresh click. Purely a browser-side timer -
// this file itself never talks to Jira or the network.
const AUTO_RELOAD_MS = (DATA.auto_reload_minutes || 0) * 60 * 1000;
if (AUTO_RELOAD_MS > 0) {
  document.getElementById('autoPollNote').textContent =
    `Auto-refreshing every ${DATA.auto_reload_minutes} min`;
  setInterval(() => location.reload(), AUTO_RELOAD_MS);
}
</script>
</body>
</html>
"""

# =======================================================================
# dashboard_details.html - the ticket-detail viewer. One view at a time
# (Full Backlog / Bugs / Subtasks / Regression Test Order / Top Risk
# Stories / Cascading Blockers), chosen via ?view=..., further scoped by
# ?sprint=... plus whatever view-specific filter params the calling card
# on dashboard.html supplied. Still fully interactive once open (search
# box, dropdowns, sprint/view switchers) - it just starts pre-filtered.
# =======================================================================
DETAILS_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>DeliverAI 360 - Ticket Details</title>
""" + HEAD_TAGS + """
<style>
""" + SHARED_CSS + """
</style>
</head>
<body>
""" + sidebar_html('details') + """
<header>
  <h1>DeliverAI 360 - Ticket Details</h1>
  <p id="subtitle"></p>
  <div class="header-controls">
    <select id="sprintSelect"></select>
    <select id="viewSelect">
      <option value="backlog">Full Backlog</option>
      <option value="bugs">Bugs</option>
      <option value="subtasks">Subtasks</option>
      <option value="regression">Regression Test Order</option>
      <option value="risk">Top Risk Stories</option>
      <option value="cascading">Cascading Blockers</option>
    </select>
    <a class="refresh-btn" href="dashboard.html" target="_blank">&#8592; Back to Dashboard</a>
  </div>
</header>
<div class="wrap">
  <div class="panel">
    <h2 id="viewTitle"></h2>
    <div class="row-actions" id="viewFilters"></div>
    <table>
      <thead id="viewThead"></thead>
      <tbody id="viewBody"></tbody>
    </table>
  </div>
</div>
</div></div>
<script>
const DATA = __DATA_JSON__;

const STATUS_COLOR = {"Done":"var(--status-done)","In Progress":"var(--status-inprogress)",
  "In Review":"var(--status-inreview)","Blocked":"var(--status-blocked)","To Do":"var(--status-todo)",
  "Ready for Testing":"var(--status-readyfortesting)","UAT Ready":"var(--status-uatready)"};
const PRIORITY_COLOR = {"Highest":"var(--priority-highest)","High":"var(--priority-high)",
  "Medium":"var(--priority-medium)","Low":"var(--priority-low)"};
const REGRESSION_COLOR = {"High":"var(--status-blocked)","Medium":"var(--status-inprogress)","Low":"var(--status-done)"};
const PRIORITY_BUCKET = {High: ['Highest', 'High'], Medium: ['Medium'], Low: ['Low', 'Lowest']};
const VIEW_TITLES = {
  backlog: 'Full Backlog',
  bugs: 'Bugs',
  subtasks: 'Subtasks',
  regression: 'Regression Test Order (Regression Recommendation Engine)',
  risk: 'Top Risk Stories (from Risk & Dependency Detection engine)',
  cascading: 'Cascading Blockers (Blocked stories other work depends on)',
};

const qp = new URLSearchParams(location.search);
let currentSprint = DATA.by_sprint[qp.get('sprint')] ? qp.get('sprint') : DATA.default_sprint;
let currentView = VIEW_TITLES[qp.get('view')] ? qp.get('view') : 'backlog';

// Filter state - seeded once from the URL (so a card click lands
// pre-filtered), then freely editable via the on-page controls
// afterward. Reset whenever the sprint or view changes.
let f = {};
function resetFilters() {
  f = {
    search: '', module: qp.get('module') || '', status: qp.get('status') || '',
    notStatus: qp.get('notStatus') || '', priority: qp.get('priority') || '',
    priorityBucket: qp.get('priorityBucket') || '',
    keys: qp.get('keys') ? qp.get('keys').split(',') : null,
    hasDeps: qp.get('hasDeps') === '1',
    level: qp.get('level') || '',
    type: qp.get('type') || '',
  };
}
resetFilters();

const sprintSel = document.getElementById('sprintSelect');
DATA.sprint_order.forEach(name => {
  const info = DATA.by_sprint[name];
  const tag = info.is_sample ? ' (Sample)' : '';
  sprintSel.innerHTML += `<option value="${name}">${name}${tag}</option>`;
});
sprintSel.value = currentSprint;
sprintSel.addEventListener('change', () => { currentSprint = sprintSel.value; resetFilters(); renderView(); });

const viewSel = document.getElementById('viewSelect');
viewSel.value = currentView;
viewSel.addEventListener('change', () => { currentView = viewSel.value; resetFilters(); renderView(); });

function renderBacklogRows(D) {
  const rows = D.stories.filter(s => {
    if (f.search && !(s.title.toLowerCase().includes(f.search) || s.jira_key.toLowerCase().includes(f.search))) return false;
    if (f.module && s.module !== f.module) return false;
    if (f.status && s.status !== f.status) return false;
    if (f.priority && s.priority !== f.priority) return false;
    if (f.notStatus && s.status === f.notStatus) return false;
    if (f.priorityBucket && !(PRIORITY_BUCKET[f.priorityBucket] || []).includes(s.priority)) return false;
    if (f.keys && !f.keys.includes(s.jira_key)) return false;
    if (f.hasDeps && !((s.dependencies || []).length > 0)) return false;
    return true;
  });
  document.getElementById('viewBody').innerHTML = rows.length ? rows.map(s => `
    <tr>
      <td>${s.web_url ? `<a class="link-cell" href="${s.web_url}" target="_blank">${s.jira_key}</a>` : s.jira_key}${s.is_sample ? ' <span class="badge" style="background:#94a3b8;font-size:9px;">SAMPLE</span>' : ''}</td>
      <td>${s.web_url ? `<a class="link-cell" href="${s.web_url}" target="_blank">${s.title}</a>` : s.title}</td><td>${s.module}</td>
      <td><span class="badge" style="background:${PRIORITY_COLOR[s.priority]||'#999'}">${s.priority}</span></td>
      <td><span class="badge" style="background:${STATUS_COLOR[s.status]||'#999'}">${s.status}</span></td>
      <td>${s.story_points ?? '-'}</td>
    </tr>`).join('') : '<tr><td colspan="6" style="text-align:center;color:#999;">No matches</td></tr>';
}

function renderView() {
  const D = DATA.by_sprint[currentSprint];
  document.getElementById('subtitle').textContent =
    `Project ${DATA.project_key} | ${currentSprint} | ${D.total_stories} stories | Built ${DATA.built_at}`;
  document.getElementById('viewTitle').textContent = VIEW_TITLES[currentView];

  const filtersEl = document.getElementById('viewFilters');
  const thead = document.getElementById('viewThead');
  const body = document.getElementById('viewBody');
  filtersEl.innerHTML = '';

  if (currentView === 'backlog') {
    filtersEl.innerHTML = `
      <input id="fSearch" placeholder="Search title or key...">
      <select id="fModule"><option value="">All Modules</option></select>
      <select id="fStatus"><option value="">All Statuses</option></select>
      <select id="fPriority"><option value="">All Priorities</option></select>`;
    const modSel = document.getElementById('fModule');
    [...new Set(D.stories.map(s => s.module))].sort().forEach(m => modSel.innerHTML += `<option value="${m}">${m}</option>`);
    Object.keys(STATUS_COLOR).forEach(s => document.getElementById('fStatus').innerHTML += `<option value="${s}">${s}</option>`);
    Object.keys(PRIORITY_COLOR).forEach(p => document.getElementById('fPriority').innerHTML += `<option value="${p}">${p}</option>`);
    document.getElementById('fSearch').value = f.search;
    document.getElementById('fModule').value = f.module;
    document.getElementById('fStatus').value = f.status;
    document.getElementById('fPriority').value = f.priority;
    document.getElementById('fSearch').addEventListener('input', () => { f.search = document.getElementById('fSearch').value.toLowerCase(); renderBacklogRows(D); });
    document.getElementById('fModule').addEventListener('input', () => { f.module = document.getElementById('fModule').value; renderBacklogRows(D); });
    document.getElementById('fStatus').addEventListener('input', () => { f.status = document.getElementById('fStatus').value; renderBacklogRows(D); });
    document.getElementById('fPriority').addEventListener('input', () => { f.priority = document.getElementById('fPriority').value; renderBacklogRows(D); });
    thead.innerHTML = `<tr><th>Key</th><th>Title</th><th>Module</th><th>Priority</th><th>Status</th><th>Points</th></tr>`;
    renderBacklogRows(D);

  } else if (currentView === 'bugs' || currentView === 'subtasks') {
    const list = currentView === 'bugs' ? D.bugs_subtasks.bugs : D.bugs_subtasks.subtasks;
    const statuses = [...new Set(list.map(x => x.status))].sort();
    filtersEl.innerHTML = `<select id="fStatus2"><option value="">All Statuses</option></select>` +
      (currentView === 'subtasks' ? `<select id="fType"><option value="">All Types</option></select>` : '');
    statuses.forEach(s => document.getElementById('fStatus2').innerHTML += `<option value="${s}">${s}</option>`);
    document.getElementById('fStatus2').value = f.status;
    document.getElementById('fStatus2').addEventListener('input', () => { f.status = document.getElementById('fStatus2').value; renderView(); });
    if (currentView === 'subtasks') {
      [...new Set(list.map(x => x.subtask_type))].sort().forEach(t => document.getElementById('fType').innerHTML += `<option value="${t}">${t}</option>`);
      document.getElementById('fType').value = f.type;
      document.getElementById('fType').addEventListener('input', () => { f.type = document.getElementById('fType').value; renderView(); });
    }
    const rows = list.filter(x => (!f.status || x.status === f.status) && (!f.type || x.subtask_type === f.type));
    if (currentView === 'bugs') {
      thead.innerHTML = `<tr><th>Key</th><th>Title</th><th>Status</th><th>Priority</th><th>Related Story</th></tr>`;
      body.innerHTML = rows.length ? rows.map(b => `
        <tr><td>${b.web_url ? `<a class="link-cell" href="${b.web_url}" target="_blank">${b.jira_key}</a>` : b.jira_key}</td>
        <td>${b.web_url ? `<a class="link-cell" href="${b.web_url}" target="_blank">${b.title}</a>` : b.title}</td>
        <td><span class="badge" style="background:${STATUS_COLOR[b.status]||'#999'}">${b.status}</span></td>
        <td>${b.priority ? `<span class="badge" style="background:${PRIORITY_COLOR[b.priority]||'#999'}">${b.priority}</span>` : '-'}</td>
        <td>${b.related_key || '-'}</td></tr>`).join('')
        : '<tr><td colspan="5" class="table-empty">No matching bugs.</td></tr>';
    } else {
      thead.innerHTML = `<tr><th>Key</th><th>Title</th><th>Type</th><th>Status</th><th>Parent Story</th></tr>`;
      body.innerHTML = rows.length ? rows.map(t => `
        <tr><td>${t.web_url ? `<a class="link-cell" href="${t.web_url}" target="_blank">${t.jira_key}</a>` : t.jira_key}</td>
        <td>${t.web_url ? `<a class="link-cell" href="${t.web_url}" target="_blank">${t.title}</a>` : t.title}</td>
        <td><span class="badge" style="background:#94a3b8;">${t.subtask_type}</span></td>
        <td><span class="badge" style="background:${STATUS_COLOR[t.status]||'#999'}">${t.status}</span></td>
        <td>${t.related_key ? `${t.related_key}${t.related_summary ? ' - ' + t.related_summary : ''}` : '-'}</td></tr>`).join('')
        : '<tr><td colspan="5" class="table-empty">No matching subtasks.</td></tr>';
    }

  } else if (currentView === 'regression') {
    filtersEl.innerHTML = `<select id="fRegPriority"><option value="">All Priorities</option><option value="High">High</option><option value="Medium">Medium</option><option value="Low">Low</option></select>`;
    document.getElementById('fRegPriority').value = f.priority;
    document.getElementById('fRegPriority').addEventListener('input', () => { f.priority = document.getElementById('fRegPriority').value; renderView(); });
    thead.innerHTML = `<tr><th>#</th><th>Module</th><th>Priority</th><th>Changed Stories</th><th>Impacted Modules</th><th>Reasoning</th></tr>`;
    const rows = D.regression_rows.filter(r => !f.priority || r.regression_priority === f.priority);
    body.innerHTML = rows.length ? rows.map((r, i) => `
      <tr><td>${i + 1}</td><td>${r.module}</td>
      <td><span class="badge" style="background:${REGRESSION_COLOR[r.regression_priority]||'#999'}">${r.regression_priority}</span></td>
      <td>${r.changed_story_count}</td><td>${r.impacted_modules.join(', ') || '-'}</td>
      <td class="reasoning-cell">${r.reasoning}</td></tr>`).join('')
      : '<tr><td colspan="6" class="table-empty">No modules match.</td></tr>';

  } else if (currentView === 'risk') {
    filtersEl.innerHTML = `<select id="fLevel"><option value="">All Levels</option><option value="High">High</option><option value="Medium">Medium</option><option value="Low">Low</option></select>`;
    document.getElementById('fLevel').value = f.level;
    document.getElementById('fLevel').addEventListener('input', () => { f.level = document.getElementById('fLevel').value; renderView(); });
    thead.innerHTML = `<tr><th>Key</th><th>Title</th><th>Module</th><th>Status</th><th>Risk</th></tr>`;
    const rows = D.top_risk.filter(r => !f.level || r.risk_level === f.level);
    body.innerHTML = rows.length ? rows.map(r => `
      <tr><td>${r.web_url ? `<a class="link-cell" href="${r.web_url}" target="_blank">${r.jira_key}</a>` : r.jira_key}</td>
      <td>${r.web_url ? `<a class="link-cell" href="${r.web_url}" target="_blank">${r.title}</a>` : r.title}</td><td>${r.module}</td>
      <td><span class="badge" style="background:${STATUS_COLOR[r.status]||'#999'}">${r.status}</span></td>
      <td><span class="riskbar"><div style="width:${Math.min(r.risk_score*10,100)}%;background:${r.risk_score>=7?'var(--status-blocked)':r.risk_score>=4?'var(--status-inprogress)':'var(--status-done)'}"></div></span>${r.risk_score}</td></tr>`).join('')
      : '<tr><td colspan="5" class="table-empty">No stories at this risk level.</td></tr>';

  } else if (currentView === 'cascading') {
    thead.innerHTML = `<tr><th>Key</th><th>Title</th><th>Module</th><th># Stories Blocked</th></tr>`;
    body.innerHTML = D.cascading_blockers.length ? D.cascading_blockers.map(b => `
      <tr><td>${b.web_url ? `<a class="link-cell" href="${b.web_url}" target="_blank">${b.jira_key}</a>` : b.jira_key}</td>
      <td>${b.web_url ? `<a class="link-cell" href="${b.web_url}" target="_blank">${b.title}</a>` : b.title}</td><td>${b.module}</td><td>${b.blocks_count}</td></tr>`).join('')
      : '<tr><td colspan="4" class="table-empty">No cascading blockers in this sprint.</td></tr>';
  }
}

renderView();
</script>
</body>
</html>
"""

# =======================================================================
# formulas_methodology.html - the Formulas & Methodology page, split out
# of dashboard.html into its own standalone file so the "Formulas &
# Methodology" button on the main dashboard can open it in a new tab
# (same pattern as dashboard_details.html) instead of it taking up space
# at the bottom of the main page. Same math, same source (FORMULAS
# above) - just its own tab now.
# =======================================================================
FORMULAS_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>DeliverAI 360 - Formulas &amp; Methodology</title>
""" + HEAD_TAGS + """
<style>
""" + SHARED_CSS + """
</style>
</head>
<body>
""" + sidebar_html('formulas') + """
<header>
  <h1>DeliverAI 360 - Formulas &amp; Methodology</h1>
  <p id="subtitle"></p>
  <div class="header-controls">
    <a class="refresh-btn" href="dashboard.html" target="_blank">&#8592; Back to Dashboard</a>
  </div>
</header>
<div class="wrap">
  <div class="panel" style="margin-top:0;">
    <p style="font-size:12.5px;color:var(--muted);margin:0 0 16px;">
      Same for every sprint - this is the exact math behind every number, summary, and chart on the dashboard,
      pulled directly from the pipeline's source code so it can't drift out of sync with what's actually calculated.
    </p>
    <div id="formulasBody"></div>
  </div>
</div>
</div></div>
<script>
const DATA = __FORMULAS_JSON__;
document.getElementById('subtitle').textContent =
  `${DATA.project_key} - built ${DATA.built_at}`;

function renderFormulas() {
  const F = DATA.formulas;
  if (!F) return;
  const sectionKeys = ['grouping', 'risk', 'regression', 'readiness', 'overview_readiness_risk', 'bugs_subtasks', 'epic_health', 'narrative'];
  document.getElementById('formulasBody').innerHTML = sectionKeys.map(key => {
    const sec = F[key];
    if (!sec) return '';
    const constEntries = Object.entries(sec).filter(([k]) => k !== 'title' && k !== 'items');
    const constsHtml = constEntries.map(([k, v]) => {
      const label = k.replaceAll('_', ' ');
      let val;
      if (Array.isArray(v)) val = v.join(', ');
      else if (typeof v === 'object') val = Object.entries(v).map(([a, b]) => `${a}=${b}`).join(', ');
      else val = v;
      return `<span class="formula-const">${label}: ${val}</span>`;
    }).join('');
    return `
      <div class="formula-section">
        <h3>${sec.title}</h3>
        ${constsHtml ? `<div class="formula-consts">${constsHtml}</div>` : ''}
        <ul class="formula-list">${sec.items.map(i => `<li>${i}</li>`).join('')}</ul>
      </div>`;
  }).join('');
}
renderFormulas();
</script>
</body>
</html>
"""

# ---------------------------------------------------------------------
# Step 3: stitch the data into each template (swap the "__DATA_JSON__"
# placeholder for the real JSON built above) and write all three files.
# ---------------------------------------------------------------------
HTML = HTML.replace("__DATA_JSON__", DATA_JSON)
(BASE / "dashboard.html").write_text(HTML, encoding="utf-8")

DETAILS_HTML = DETAILS_HTML.replace("__DATA_JSON__", DATA_JSON)
(BASE / "dashboard_details.html").write_text(DETAILS_HTML, encoding="utf-8")

FORMULAS_HTML = FORMULAS_HTML.replace("__FORMULAS_JSON__", FORMULAS_JSON)
(BASE / "formulas_methodology.html").write_text(FORMULAS_HTML, encoding="utf-8")

print("Wrote dashboard.html, dashboard_details.html, and formulas_methodology.html")
print(f"Sprints in dashboard: {sprint_order}")
for name in sprint_order:
    d = by_sprint[name]
    print(f"  {name}: {d['total_stories']} stories ({d['real_count']} real, {d['sample_count']} sample), "
          f"readiness {d['readiness_score']}/100 ({d['readiness_verdict']})")
