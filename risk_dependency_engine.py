"""
risk_dependency_engine.py

Risk & Dependency Detection - second module of the AI/Logic Layer in the
DeliverAI 360 architecture (follows the Grouping Engine).

Reads the Structured Store (structured_store.json) and analyzes the
"dependencies" field on every story (story X depends on story Y meaning
X cannot really be considered done until Y is). Produces:

  1. cascading_blockers   - Blocked stories that other stories depend on
                            (fixing these unblocks the most downstream work)
  2. unmet_dependencies   - stories not yet Done whose own dependencies are
                            also not Done (their real status is optimistic)
  3. circular_dependencies - dependency cycles (A depends on B depends on A)
  4. cross_module_dependencies - dependencies that cross module boundaries
                            (coordination risk between different owners)
  5. risk_scored_stories  - every story with dependencies, ranked by a
                            simple additive risk score

Run with:
    python risk_dependency_engine.py
"""

# --- Standard library imports --------------------------------------------
# json                    -> read structured_store.json / write risk_report.json
# collections.defaultdict -> auto-creates an empty list the first time a
#                            new dictionary key is used (handy for
#                            building "who depends on me?" lookup tables)
# pathlib.Path            -> friendlier file-path handling
import json
from collections import defaultdict
from pathlib import Path

IN_FILE = Path(__file__).parent / "structured_store.json"
OUT_FILE = Path(__file__).parent / "risk_report.json"

# Any status other than "Done" still counts as "not really finished yet"
# for dependency-checking purposes.
NOT_DONE = {"To Do", "In Progress", "In Review", "Blocked"}
# Used by score_story() below to give Highest/High priority stories a
# bigger risk score bump than Low priority ones.
PRIORITY_WEIGHT = {"Highest": 3, "High": 2, "Medium": 1, "Low": 0}


def load_store(path):
    """Read structured_store.json off disk into a plain Python dict."""
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def build_indexes(stories):
    """Build two lookup tables used by every function below, so we never
    have to loop through the entire story list more than once to answer
    "what does this story depend on?" or "what depends on this story?".

    by_key     - jira_key -> the full story dict (fast lookup by key)
    dependents - jira_key -> list of jira_keys that depend on it (the
                 reverse of each story's own "dependencies" list)
    """
    by_key = {s["jira_key"]: s for s in stories}
    # reverse map: key -> list of keys that depend on it
    dependents = defaultdict(list)
    for s in stories:
        for dep in s["dependencies"]:
            dependents[dep].append(s["jira_key"])
    return by_key, dependents


def find_cascading_blockers(stories, by_key, dependents):
    """Find every Blocked story that at least one other story depends on.

    These are the highest-value stories to unblock first: fixing one of
    these frees up multiple other stories at once, instead of just
    itself.
    """
    results = []
    for s in stories:
        if s["status"] != "Blocked":
            continue
        downstream = dependents.get(s["jira_key"], [])
        if downstream:
            results.append({
                "jira_key": s["jira_key"],
                "title": s["title"],
                "module": s["module"],
                "priority": s["priority"],
                "blocks_count": len(downstream),
                "blocks": downstream,
                "web_url": s.get("web_url"),
            })
    return sorted(results, key=lambda r: -r["blocks_count"])


def find_unmet_dependencies(stories, by_key):
    """Find stories that aren't Done yet AND still have at least one
    dependency that also isn't Done. Their Jira status (e.g. "In
    Review") might look further along than they really are, since
    something they need hasn't actually finished."""
    results = []
    for s in stories:
        if s["status"] == "Done" or not s["dependencies"]:
            continue
        unmet = [
            {"jira_key": d, "status": by_key[d]["status"]}
            for d in s["dependencies"]
            if d in by_key and by_key[d]["status"] != "Done"
        ]
        if unmet:
            results.append({
                "jira_key": s["jira_key"],
                "title": s["title"],
                "module": s["module"],
                "status": s["status"],
                "unmet_dependencies": unmet,
            })
    return sorted(results, key=lambda r: -len(r["unmet_dependencies"]))


def find_cycles(stories, by_key):
    """DFS-based cycle detection over the depends-on graph.

    This walks the dependency graph the same way you'd explore a maze,
    marking each story as we visit it:
      WHITE = never visited yet
      GRAY  = currently being explored (it's an ancestor of whatever
              we're looking at right now)
      BLACK = fully explored, no cycle found through it
    If we ever reach a story that's still GRAY, that means we've looped
    back onto a story we're already in the middle of exploring - i.e. a
    circular dependency (A depends on B depends on ... depends on A).
    """
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {s["jira_key"]: WHITE for s in stories}
    cycles = []

    def dfs(node, path):
        color[node] = GRAY
        path.append(node)
        for dep in by_key.get(node, {}).get("dependencies", []):
            if dep not in by_key:
                continue
            if color[dep] == GRAY:
                # found a cycle - slice path from the repeated node
                start = path.index(dep)
                cycles.append(path[start:] + [dep])
            elif color[dep] == WHITE:
                dfs(dep, path)
        path.pop()
        color[node] = BLACK

    for s in stories:
        if color[s["jira_key"]] == WHITE:
            dfs(s["jira_key"], [])

    return cycles


def find_cross_module_dependencies(stories, by_key):
    """Find dependencies where a story depends on a story owned by a
    *different* module. These are the riskiest kind of dependency in
    practice, because unblocking them usually requires two different
    people/teams to coordinate, not just one person finishing their own
    work."""
    results = []
    for s in stories:
        for dep in s["dependencies"]:
            dep_story = by_key.get(dep)
            if dep_story and dep_story["module"] != s["module"]:
                results.append({
                    "jira_key": s["jira_key"],
                    "module": s["module"],
                    "depends_on": dep,
                    "depends_on_module": dep_story["module"],
                    "depends_on_status": dep_story["status"],
                })
    return results


def score_story(s, by_key, dependents):
    """Compute one story's overall "risk score" - a simple point total
    added up from several risk factors (being Blocked itself, blocking
    other unfinished work, depending on Blocked/unfinished work, and its
    own priority). Higher score = riskier / more worth paying attention
    to."""
    score = 0
    if s["status"] == "Blocked":
        score += 3
    # cascading impact only applies while this story is itself unfinished -
    # a Done story isn't the reason its dependents are still pending
    if s["status"] != "Done":
        downstream = dependents.get(s["jira_key"], [])
        for dep_key in downstream:
            if by_key[dep_key]["status"] != "Done":
                score += 2
    for dep_key in s["dependencies"]:
        dep_story = by_key.get(dep_key)
        if dep_story and dep_story["status"] == "Blocked":
            score += 2
        elif dep_story and dep_story["status"] != "Done":
            score += 1
    score += PRIORITY_WEIGHT.get(s["priority"], 0)
    return score


def score_all_stories(stories, by_key, dependents):
    """Run score_story() over every story that's actually involved in a
    dependency (either depends on something, or something depends on
    it), skip everyone else, and sort the result from riskiest to
    least risky."""
    scored = []
    for s in stories:
        if not s["dependencies"] and not dependents.get(s["jira_key"]):
            continue  # no dependency involvement at all, skip from ranking
        score = score_story(s, by_key, dependents)
        if score <= 0:
            continue
        scored.append({
            "jira_key": s["jira_key"],
            "title": s["title"],
            "module": s["module"],
            "priority": s["priority"],
            "status": s["status"],
            "risk_score": score,
            "depends_on": s["dependencies"],
            "blocks": dependents.get(s["jira_key"], []),
            "web_url": s["web_url"],
        })
    return sorted(scored, key=lambda r: -r["risk_score"])


def compute_risk_report(stories, project_key, sprint_label):
    """Run all five risk analyses for an arbitrary story list and return
    the same dict shape main() writes to risk_report.json.

    Pulled out of main() so callers that only want one sprint's slice of
    stories (e.g. build_dashboard.py's sprint selector) can reuse the
    exact same risk logic instead of duplicating it.
    """
    by_key, dependents = build_indexes(stories)

    cascading_blockers = find_cascading_blockers(stories, by_key, dependents)
    unmet_dependencies = find_unmet_dependencies(stories, by_key)
    cycles = find_cycles(stories, by_key)
    cross_module = find_cross_module_dependencies(stories, by_key)
    risk_scored = score_all_stories(stories, by_key, dependents)

    # A "cycle" of length 2 where both ends are the same key (e.g.
    # SCRUM-9 -> SCRUM-9) isn't a real circular dependency between two
    # different stories - it's just bad data (a story mistakenly listed
    # as its own dependency). We separate those out so they get reported
    # as a data-quality note instead of a scary "circular dependency".
    self_referential = [c[0] for c in cycles if len(c) == 2 and c[0] == c[1]]
    real_cycles = [c for c in cycles if not (len(c) == 2 and c[0] == c[1])]

    return {
        "source": "structured_store.json",
        "project_key": project_key,
        "sprint": sprint_label,
        "summary": {
            "stories_with_dependencies": sum(1 for s in stories if s["dependencies"]),
            "cascading_blocker_count": len(cascading_blockers),
            "unmet_dependency_count": len(unmet_dependencies),
            "circular_dependency_count": len(real_cycles),
            "self_referential_dependency_count": len(self_referential),
            "cross_module_dependency_count": len(cross_module),
            "top_risk_score": risk_scored[0]["risk_score"] if risk_scored else 0,
        },
        "cascading_blockers": cascading_blockers,
        "unmet_dependencies": unmet_dependencies,
        "circular_dependencies": real_cycles,
        "self_referential_dependencies": self_referential,
        "cross_module_dependencies": cross_module,
        "risk_scored_stories": risk_scored,
    }


def main():
    # 1. Load the stories.
    store = load_store(IN_FILE)
    stories = store["stories"]

    # 2. Run each of the five analyses described at the top of this file.
    report = compute_risk_report(stories, store["project_key"], store["sprint"])

    with open(OUT_FILE, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)

    print(f"Wrote risk report to {OUT_FILE}")
    print(json.dumps(report["summary"], indent=2))
    print("\nTop 5 riskiest stories:")
    for r in report["risk_scored_stories"][:5]:
        print(f"  {r['jira_key']} (score {r['risk_score']}, {r['status']}, "
              f"{r['module']}): {r['title']}")


if __name__ == "__main__":
    main()
