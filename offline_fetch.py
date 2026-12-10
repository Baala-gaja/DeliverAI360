import json
from pathlib import Path
from fetch_jira_data import (normalize_issue, load_csv_dependency_map, compute_new_since_last_fetch,
                               CSV_FILE, ID_MAP_FILE, OUT_FILE, NEW_SINCE_FILE, JIRA_PROJECT_KEY, JIRA_SITE)

raw_issues = json.load(open("raw_issues.json", encoding="utf-8"))
csv_lookup = load_csv_dependency_map(CSV_FILE, ID_MAP_FILE)
records = [normalize_issue(issue, csv_lookup, JIRA_SITE) for issue in raw_issues]
records.sort(key=lambda r: int(r["jira_key"].split("-")[1]))

new_since = compute_new_since_last_fetch(records, OUT_FILE)

stories = [r for r in records if r["issue_type"] == "Story"]
bugs = [r for r in records if r["issue_type"] == "Bug"]
subtasks = [r for r in records if r["issue_type"] == "Subtask"]

sprints_found = sorted({r["sprint_name"] for r in stories if r["sprint_name"]})
store = {
    "project_key": JIRA_PROJECT_KEY,
    "sprint": sprints_found[0] if len(sprints_found) == 1 else f"Multiple Sprints ({len(sprints_found)})",
    "sprints": sprints_found,
    "record_count": len(stories),
    "stories": stories,
    "bugs": bugs,
    "subtasks": subtasks,
}
with open(OUT_FILE, "w", encoding="utf-8") as f:
    json.dump(store, f, indent=2)
with open(NEW_SINCE_FILE, "w", encoding="utf-8") as f:
    json.dump(new_since, f, indent=2)
print(f"Wrote {len(stories)} stories, {len(bugs)} bugs, {len(subtasks)} subtasks")
print(f"Sprints found: {sprints_found}")
