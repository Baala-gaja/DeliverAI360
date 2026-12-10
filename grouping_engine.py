"""
grouping_engine.py

Grouping Engine (Priority + Module) - first module of the AI/Logic Layer
in the DeliverAI 360 architecture.

Reads the Structured Store (structured_store.json, produced by the
Integration Layer / Data Layer) and groups the 100 Sprint 1 stories two
ways:

  1. by_module   - every module, with its priority mix, status mix,
                   point total, and full story list
  2. by_priority - every priority level, with its module mix, point
                   total, and full story list

Also computes top-line rollups (points by status, blocked/at-risk
modules) that downstream modules (Risk & Dependency Detection,
Deployment Readiness Scoring) and the dashboard/report layer can reuse
directly instead of re-reading the raw store.

Run with:
    python grouping_engine.py
"""

# --- Standard library imports --------------------------------------------
# json                          -> read structured_store.json / write grouped_backlog.json
# collections.Counter           -> an easy way to count how many stories
#                                  have each priority/status value
# collections.defaultdict       -> a dict that auto-creates an empty list
#                                  the first time you use a new key, so we
#                                  don't have to check "does this module
#                                  already have a list?" every time
# pathlib.Path                  -> friendlier file-path handling
import json
from collections import Counter, defaultdict
from pathlib import Path

IN_FILE = Path(__file__).parent / "structured_store.json"
OUT_FILE = Path(__file__).parent / "grouped_backlog.json"

# The natural business order for priorities (Jira would otherwise just
# alphabetize them, which reads oddly: "High, Highest, Low, Medium").
PRIORITY_ORDER = ["Highest", "High", "Medium", "Low"]


def load_store(path):
    """Read structured_store.json off disk into a plain Python dict."""
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def story_summary(story):
    """Slim view of a story used inside group listings."""
    return {
        "jira_key": story["jira_key"],
        "title": story["title"],
        "priority": story["priority"],
        "status": story["status"],
        "story_points": story["story_points"],
        "module": story["module"],
        "dependencies": story["dependencies"],
        "web_url": story["web_url"],
    }


def group_by_module(stories):
    """Bucket every story by its module, then compute per-module stats
    (how many stories, total points, priority/status mix, how many are
    Blocked, how many have dependencies)."""
    # First pass: just sort every story into a list under its module name.
    modules = defaultdict(list)
    for s in stories:
        modules[s["module"] or "Unassigned"].append(s)

    # Second pass: turn each module's raw story list into a summary dict.
    result = {}
    for module, group in modules.items():
        priority_counts = Counter(s["priority"] for s in group)
        status_counts = Counter(s["status"] for s in group)
        total_points = sum(s["story_points"] or 0 for s in group)
        blocked = status_counts.get("Blocked", 0)
        with_deps = sum(1 for s in group if s["dependencies"])

        result[module] = {
            "story_count": len(group),
            "total_points": total_points,
            "priority_breakdown": dict(priority_counts),
            "status_breakdown": dict(status_counts),
            "blocked_count": blocked,
            "stories_with_dependencies": with_deps,
            "stories": [story_summary(s) for s in sorted(
                group, key=lambda r: int(r["jira_key"].split("-")[1]))],
        }

    # Order modules by total points descending (biggest modules first)
    return dict(sorted(result.items(), key=lambda kv: -kv[1]["total_points"]))


def group_by_priority(stories):
    """Same idea as group_by_module(), but bucketed by priority level
    (Highest/High/Medium/Low) instead of by module."""
    priorities = defaultdict(list)
    for s in stories:
        priorities[s["priority"] or "Unspecified"].append(s)

    result = {}
    for priority, group in priorities.items():
        module_counts = Counter(s["module"] for s in group)
        status_counts = Counter(s["status"] for s in group)
        total_points = sum(s["story_points"] or 0 for s in group)

        result[priority] = {
            "story_count": len(group),
            "total_points": total_points,
            "module_breakdown": dict(module_counts),
            "status_breakdown": dict(status_counts),
            "stories": [story_summary(s) for s in sorted(
                group, key=lambda r: int(r["jira_key"].split("-")[1]))],
        }

    # Order by the natural priority scale, unknowns last
    ordered = {p: result[p] for p in PRIORITY_ORDER if p in result}
    for p in result:
        if p not in ordered:
            ordered[p] = result[p]
    return ordered


def top_line_rollups(stories, by_module):
    """Compute sprint-wide numbers that don't belong to any one module or
    priority: overall status counts, points per status, and a ranked
    list of which modules have the highest share of Blocked work."""
    status_counts = Counter(s["status"] for s in stories)
    points_by_status = defaultdict(int)
    for s in stories:
        points_by_status[s["status"]] += s["story_points"] or 0

    # Modules most at risk: highest share of Blocked stories
    at_risk_modules = sorted(
        (
            {
                "module": m,
                "blocked_count": v["blocked_count"],
                "story_count": v["story_count"],
                "blocked_ratio": round(v["blocked_count"] / v["story_count"], 2),
            }
            for m, v in by_module.items() if v["blocked_count"] > 0
        ),
        key=lambda r: -r["blocked_ratio"],
    )

    return {
        "total_stories": len(stories),
        "total_points": sum(s["story_points"] or 0 for s in stories),
        "status_breakdown": dict(status_counts),
        "points_by_status": dict(points_by_status),
        "modules_with_blocked_work": at_risk_modules,
    }


def compute_grouped_backlog(stories, project_key, sprint_label):
    """Run all three groupings for an arbitrary story list and return the
    same dict shape main() writes to grouped_backlog.json.

    Pulled out of main() so callers that only want one sprint's slice of
    stories (e.g. build_dashboard.py's sprint selector) can reuse the
    exact same grouping logic instead of duplicating it.
    """
    by_module = group_by_module(stories)
    by_priority = group_by_priority(stories)
    rollups = top_line_rollups(stories, by_module)

    return {
        "source": "structured_store.json",
        "project_key": project_key,
        "sprint": sprint_label,
        "rollups": rollups,
        "by_module": by_module,
        "by_priority": by_priority,
    }


def main():
    # 1. Load the raw story list.
    store = load_store(IN_FILE)
    stories = store["stories"]

    # 2. Group it three different ways and assemble the output dict.
    output = compute_grouped_backlog(stories, store["project_key"], store["sprint"])
    by_module = output["by_module"]
    by_priority = output["by_priority"]
    rollups = output["rollups"]

    # 3. Save everything to grouped_backlog.json for the next stages
    #    (risk detection, LLM summaries, dashboards, etc.) to reuse.
    with open(OUT_FILE, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2)

    print(f"Wrote grouped backlog to {OUT_FILE}")
    print(f"Modules: {len(by_module)}")
    print(f"Priority levels: {list(by_priority.keys())}")
    print("Rollups:", json.dumps(rollups, indent=2)[:800])


if __name__ == "__main__":
    main()
