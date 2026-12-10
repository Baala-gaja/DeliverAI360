"""
deployment_readiness_engine.py

Deployment Readiness Scoring - fifth and final module of the AI/Logic
Layer in the DeliverAI 360 architecture. Synthesizes everything the
earlier modules found into the one question a Release Manager actually
needs answered: "can we ship this sprint, and if not, what's blocking
it?"

Reads:
  - structured_store.json          (Data Layer: status/priority per story)
  - risk_report.json               (Risk & Dependency Detection)
  - regression_recommendations.json (Regression Recommendation Engine)

Produces a 0-100 readiness score with a transparent breakdown (every
point deducted is tied to a specific, named risk factor - no black
box), an overall verdict, per-module readiness, and a ranked
must-fix-before-deploy checklist.

Run with:
    python deployment_readiness_engine.py
"""

# --- Standard library imports --------------------------------------------
# json                    -> read the three input JSON files / write the output one
# collections.defaultdict -> auto-creates an empty list the first time a
#                            new dict key (module name) is used
# pathlib.Path            -> friendlier file-path handling
import json
from collections import defaultdict
from pathlib import Path

BASE = Path(__file__).parent
STORE_FILE = BASE / "structured_store.json"
RISK_FILE = BASE / "risk_report.json"
REGRESSION_FILE = BASE / "regression_recommendations.json"
OUT_FILE = BASE / "deployment_readiness.json"

# Overall score weights - each is a deduction out of 100, capped so no
# single factor alone can force the score all the way to zero.
# The scoring works like a "100 minus penalties" report card: everyone
# starts at 100, and each risk factor below subtracts some points.
W_BLOCKED_RATIO = 50      # blocked_ratio * this
W_CASCADING_PER = 6       # per cascading blocker
W_CASCADING_CAP = 30      # ...but never deduct more than this many points for cascading blockers alone
W_UNMET_RATIO = 30        # unmet_dependency_ratio * this
W_CRITICAL_PER = 4        # per Highest-priority story that's Blocked/unmet
W_CRITICAL_CAP = 20       # ...capped the same way


def load(path):
    """Read a JSON file off disk into a plain Python dict."""
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def verdict_for(score):
    """Translate a 0-100 numeric score into one of three plain-English
    verdicts a manager can act on without doing any math themselves."""
    if score >= 80:
        return "Ready"
    if score >= 50:
        return "Ready with Caution"
    return "Not Ready"


def compute_readiness(stories, risk, regression, project_key, sprint_label):
    """Run the full readiness scoring pass for an arbitrary story list +
    its matching risk/regression reports, and return the same dict shape
    main() writes to deployment_readiness.json.

    Pulled out of main() so callers that only want one sprint's slice of
    stories (e.g. build_dashboard.py's sprint selector) can reuse the
    exact same scoring logic instead of duplicating it. `risk` and
    `regression` must be computed from the *same* story list.
    """
    total = len(stories)
    if total == 0:
        # An empty sprint slice (e.g. a brand-new sprint with no stories
        # yet) - avoid dividing by zero and just report a neutral,
        # fully-ready state with nothing to flag.
        return {
            "source": ["structured_store.json", "risk_report.json", "regression_recommendations.json"],
            "project_key": project_key,
            "sprint": sprint_label,
            "readiness_score": 100,
            "verdict": "Ready",
            "reasoning": "No stories in this sprint yet.",
            "score_breakdown": {
                "starting_score": 100,
                "deductions": {"blocked_work": 0, "cascading_blockers": 0,
                               "unmet_dependencies": 0, "critical_priority_at_risk": 0},
                "total_deduction": 0,
                "final_score": 100,
            },
            "modules": {},
            "must_fix_before_deploy": [],
            "critical_story_keys": [],
        }

    # 2. Figure out the raw ingredients for the score: which stories are
    #    "critical risk" (Highest priority AND either Blocked or resting
    #    on an unfinished dependency), and the overall blocked/unmet ratios.
    unmet_keys = {u["jira_key"] for u in risk["unmet_dependencies"]}
    critical_stories = [
        s for s in stories
        if s["priority"] == "Highest" and (s["status"] == "Blocked" or s["jira_key"] in unmet_keys)
    ]

    blocked_count = sum(1 for s in stories if s["status"] == "Blocked")
    blocked_ratio = blocked_count / total
    cascading_count = risk["summary"]["cascading_blocker_count"]
    unmet_ratio = risk["summary"]["unmet_dependency_count"] / total

    # 3. Turn those raw numbers into point deductions using the W_*
    #    weights defined near the top of this file, then compute the
    #    final 0-100 score (starting_score=100 minus every deduction,
    #    never going below 0).
    deductions = {
        "blocked_work": round(blocked_ratio * W_BLOCKED_RATIO, 1),
        "cascading_blockers": min(cascading_count * W_CASCADING_PER, W_CASCADING_CAP),
        "unmet_dependencies": round(unmet_ratio * W_UNMET_RATIO, 1),
        "critical_priority_at_risk": min(len(critical_stories) * W_CRITICAL_PER, W_CRITICAL_CAP),
    }
    total_deduction = sum(deductions.values())
    score = max(0, round(100 - total_deduction))
    verdict = verdict_for(score)

    # 4. Repeat a very similar scoring process, but once per module, so
    #    a Release Manager can see which specific modules are dragging
    #    the overall score down (not just the sprint-wide total).
    # ---- per-module readiness ----
    by_module = defaultdict(list)
    for s in stories:
        by_module[s["module"] or "Unassigned"].append(s)
    cascading_by_module = defaultdict(int)
    for b in risk["cascading_blockers"]:
        cascading_by_module[b["module"]] += 1

    modules_out = {}
    for module, mod_stories in by_module.items():
        m_total = len(mod_stories)
        m_blocked = sum(1 for s in mod_stories if s["status"] == "Blocked")
        m_blocked_ratio = m_blocked / m_total if m_total else 0
        m_critical = sum(1 for s in mod_stories if s in critical_stories)
        m_cascading = cascading_by_module.get(module, 0)
        regression_priority = regression["modules"].get(module, {}).get("regression_priority", "Low")

        m_deduction = (
            m_blocked_ratio * 50
            + min(m_cascading * 10, 30)
            + min(m_critical * 8, 24)
            + {"High": 10, "Medium": 5, "Low": 0}[regression_priority]
        )
        m_score = max(0, round(100 - m_deduction))
        modules_out[module] = {
            "score": m_score,
            "verdict": verdict_for(m_score),
            "blocked_count": m_blocked,
            "story_count": m_total,
            "cascading_blockers_in_module": m_cascading,
            "critical_priority_at_risk": m_critical,
            "regression_priority": regression_priority,
        }

    module_order = sorted(modules_out.keys(), key=lambda m: modules_out[m]["score"])

    # 5. Build the ranked "must fix before deploy" checklist: cascading
    #    blockers first (priority 1, biggest bang for the buck), then
    #    individual at-risk Highest-priority stories (priority 2), then
    #    a reminder to regression-test any High-priority modules (priority 3).
    checklist = []
    for b in risk["cascading_blockers"]:
        checklist.append({
            "priority": 1,
            "action": f"Unblock {b['jira_key']} ({b['module']}) - currently blocking {b['blocks_count']} other stor{'y' if b['blocks_count']==1 else 'ies'}",
            "web_url": next((s["web_url"] for s in stories if s["jira_key"] == b["jira_key"]), None),
            # jira_key added so a UI can link a checklist entry straight to
            # that one story's details (dashboard's Must Fix Before Deploy
            # card group uses this - see build_dashboard.py).
            "jira_key": b["jira_key"],
        })
    for s in critical_stories:
        checklist.append({
            "priority": 2,
            "action": f"Resolve {s['jira_key']} ({s['module']}, Highest priority, {s['status']}) before deploy",
            "web_url": s["web_url"],
            "jira_key": s["jira_key"],
        })
    high_regression_modules = [m for m in module_order if regression["modules"][m]["regression_priority"] == "High"]
    if high_regression_modules:
        checklist.append({
            "priority": 3,
            "action": f"Run regression testing on: {', '.join(high_regression_modules)} before release",
            "web_url": None,
            # No single story - this item points at a set of modules
            # instead (see high_regression_modules just above).
            "jira_key": None,
        })

    reasoning = (
        f"{blocked_count} of {total} stories are Blocked ({round(blocked_ratio*100)}%), "
        f"{cascading_count} of which are actively blocking other stories. "
        f"{risk['summary']['unmet_dependency_count']} stories ({round(unmet_ratio*100)}%) have a dependency "
        f"that isn't Done yet, so their status may be optimistic. "
        f"{len(critical_stories)} Highest-priority stories are currently Blocked or have unmet dependencies - "
        f"these are the biggest risk to a clean deployment."
    )

    return {
        "source": ["structured_store.json", "risk_report.json", "regression_recommendations.json"],
        "project_key": project_key,
        "sprint": sprint_label,
        "readiness_score": score,
        "verdict": verdict,
        "reasoning": reasoning,
        "score_breakdown": {
            "starting_score": 100,
            "deductions": deductions,
            "total_deduction": round(total_deduction, 1),
            "final_score": score,
        },
        "modules": {m: modules_out[m] for m in module_order},
        "must_fix_before_deploy": checklist,
        # Plain jira_key list of the critical_stories computed above -
        # lets a dashboard card link straight to just these stories
        # (via dashboard_details.html's ?keys=) without having to
        # re-derive them from the checklist text.
        "critical_story_keys": [s["jira_key"] for s in critical_stories],
    }


def main():
    # 1. Load everything the earlier pipeline stages already computed.
    store = load(STORE_FILE)
    risk = load(RISK_FILE)
    regression = load(REGRESSION_FILE)
    stories = store["stories"]

    # 2. Run the full readiness scoring pass.
    output = compute_readiness(stories, risk, regression, store["project_key"], store["sprint"])

    with open(OUT_FILE, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2)

    print(f"Wrote deployment readiness report to {OUT_FILE}")
    print(f"\nReadiness Score: {output['readiness_score']}/100 - {output['verdict']}")
    print(output["reasoning"])
    print("\nModules needing attention first:")
    module_order = list(output["modules"].keys())
    for m in module_order[:5]:
        info = output["modules"][m]
        print(f"  {m}: {info['score']}/100 ({info['verdict']})")


if __name__ == "__main__":
    main()
