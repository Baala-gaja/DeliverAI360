"""
regression_recommendation_engine.py

Regression Recommendation Engine - fourth module of the AI/Logic Layer
in the DeliverAI 360 architecture (follows LLM API Summary Generation).

Answers the question a Release Manager actually asks before a release:
"what should QA regression-test this sprint, and in what order?"

For every module it looks at:
  - changed_stories   - stories that moved to Done or In Review this
                        sprint (their code has actually changed and is
                        candidate for release, so it needs verification)
  - impacted_modules  - other modules whose stories depend on this one
                        (from risk_report.json's cross_module_dependencies)
                        - if this module's code changed, those modules
                        are exposed to regressions even though nobody
                        touched their code directly
  - regression_priority - High/Medium/Low, from a score combining
                        change volume, cross-module blast radius, and
                        how many of the changed stories were
                        Highest/High priority

Output: regression_recommendations.json, plus a priority_test_order
list so QA knows what to run first.

Run with:
    python regression_recommendation_engine.py
"""

# --- Standard library imports --------------------------------------------
# json                    -> read the two input JSON files / write the output one
# collections.defaultdict -> auto-creates an empty list/set the first
#                            time a new dict key is used
# pathlib.Path            -> friendlier file-path handling
import json
from collections import defaultdict
from pathlib import Path

BASE = Path(__file__).parent
STORE_FILE = BASE / "structured_store.json"
RISK_FILE = BASE / "risk_report.json"
OUT_FILE = BASE / "regression_recommendations.json"

# A story counts as "changed this sprint" if it reached one of these
# statuses - i.e. its code is actually different now, so it's a
# candidate for regression testing.
CHANGED_STATUSES = {"Done", "In Review"}
HIGH_PRIORITY = {"Highest", "High"}


def load(path):
    """Read a JSON file off disk into a plain Python dict."""
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def build_impact_map(cross_module_deps):
    """module -> set of other modules exposed to its changes.

    A cross-module dependency entry means: entry['module']'s story
    depends on entry['depends_on_module']. So if depends_on_module
    changes, entry['module'] is impacted.
    """
    impact = defaultdict(set)
    for dep in cross_module_deps:
        impact[dep["depends_on_module"]].add(dep["module"])
    return impact


def score_module(changed_stories, impacted_modules):
    """Combine three factors into one number: how much changed, how
    important the changes were, and how far the ripple effects could
    reach into other modules."""
    score = len(changed_stories)
    score += 3 * sum(1 for s in changed_stories if s["priority"] in HIGH_PRIORITY)
    # Blast radius only matters if this module actually shipped something
    # this sprint - if nothing changed here, there's nothing to ripple out
    # to the modules that depend on it, no matter how many there are.
    if changed_stories:
        score += 2 * len(impacted_modules)
    return score


def classify(score):
    """Turn a raw numeric score into a plain-English High/Medium/Low
    label - the cutoffs (8 and 4) were picked so a module needs either a
    lot of changes or a few very impactful ones to count as High."""
    if score >= 8:
        return "High"
    if score >= 4:
        return "Medium"
    return "Low"


def compute_regression(stories, risk, project_key, sprint_label):
    """Score every module's regression-test priority for an arbitrary
    story list + its matching risk report, and return the same dict
    shape main() writes to regression_recommendations.json.

    Pulled out of main() so callers that only want one sprint's slice of
    stories (e.g. build_dashboard.py's sprint selector) can reuse the
    exact same scoring logic instead of duplicating it. `risk` must be
    the risk report computed from the *same* story list (so its
    cross_module_dependencies lines up).
    """
    # 1. Bucket stories by module (same pattern used in grouping_engine.py).
    by_module = defaultdict(list)
    for s in stories:
        by_module[s["module"] or "Unassigned"].append(s)

    # 2. Figure out which modules are exposed to which other modules'
    #    changes, via the cross-module dependency data already computed
    #    by risk_dependency_engine.py.
    impact_map = build_impact_map(risk["cross_module_dependencies"])

    modules_out = {}
    for module, mod_stories in by_module.items():
        changed = [
            {"jira_key": s["jira_key"], "title": s["title"], "priority": s["priority"],
             "status": s["status"], "story_points": s["story_points"], "web_url": s["web_url"]}
            for s in mod_stories if s["status"] in CHANGED_STATUSES
        ]
        impacted = sorted(impact_map.get(module, set()))
        score = score_module(changed, impacted)
        priority = classify(score)

        reasoning_parts = []
        if changed:
            reasoning_parts.append(f"{len(changed)} story(ies) reached Done/In Review this sprint")
        else:
            reasoning_parts.append("no completed/near-complete code changes this sprint")
        high_pri_changed = [s for s in changed if s["priority"] in HIGH_PRIORITY]
        if high_pri_changed:
            reasoning_parts.append(f"{len(high_pri_changed)} of those are Highest/High priority")
        if impacted and changed:
            reasoning_parts.append(f"changes here can ripple into {len(impacted)} other module(s): {', '.join(impacted)}")
        elif impacted:
            reasoning_parts.append(f"{len(impacted)} module(s) depend on this one ({', '.join(impacted)}) but nothing shipped here this sprint, so no ripple risk right now")

        modules_out[module] = {
            "regression_priority": priority,
            "score": score,
            "changed_story_count": len(changed),
            "changed_stories": changed,
            "impacted_modules": impacted,
            "reasoning": "; ".join(reasoning_parts) + ".",
        }

    priority_rank = {"High": 0, "Medium": 1, "Low": 2}
    priority_test_order = sorted(
        modules_out.keys(),
        key=lambda m: (priority_rank[modules_out[m]["regression_priority"]], -modules_out[m]["score"])
    )

    return {
        "source": ["structured_store.json", "risk_report.json"],
        "project_key": project_key,
        "sprint": sprint_label,
        "priority_test_order": priority_test_order,
        "modules": modules_out,
    }


def main():
    # 1. Load the stories and the already-computed dependency risk report.
    store = load(STORE_FILE)
    risk = load(RISK_FILE)
    stories = store["stories"]

    # 2. Score every module's regression-test priority.
    output = compute_regression(stories, risk, store["project_key"], store["sprint"])
    modules_out = output["modules"]
    priority_test_order = output["priority_test_order"]

    with open(OUT_FILE, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2)

    print(f"Wrote regression recommendations to {OUT_FILE}")
    print("\nSuggested regression test order:")
    for i, m in enumerate(priority_test_order, start=1):
        info = modules_out[m]
        print(f"  {i}. {m} ({info['regression_priority']}, score {info['score']}): {info['reasoning']}")


if __name__ == "__main__":
    main()
