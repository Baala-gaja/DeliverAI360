"""
build_sample_new_sprints.py

Generates sample_new_sprints_data.json - a LOCAL PREVIEW of the stories
for the 3 new sprints (Release-July2026, Sprint 21, Sprint 22) that live
in sample_jira_test_data.csv but have NOT been created in real Jira yet.

This is intentionally kept separate from structured_store.json (which
only holds real, already-fetched Jira data) so nothing here can be
mistaken for confirmed Jira state. Once you run upload_to_jira.py for
real (see README) and re-run fetch_jira_data.py, the real issues will
replace this preview data automatically and this file becomes unused.

Every story in this file has "is_sample": true, and its "jira_key" is
just the CSV row's own id (e.g. "PROJ-1001") since no real Jira key
exists for it yet.

Run with:
    python build_sample_new_sprints.py
"""
import csv
import json
from pathlib import Path

BASE = Path(__file__).parent
CSV_FILE = BASE / "sample_jira_test_data.csv"
OUT_FILE = BASE / "sample_new_sprints_data.json"

# sample_jira_test_data.csv uses "Critical" where the rest of the app
# (and the real Jira data already fetched) uses "Highest" - normalize so
# color-coding/priority filters behave the same across real + sample data.
PRIORITY_MAP = {"Critical": "Highest", "High": "High", "Medium": "Medium", "Low": "Low"}


def main():
    with open(CSV_FILE, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    stories = []
    for row in rows:
        deps = [d.strip() for d in row["dependencies"].split(";") if d.strip()]
        assignee = row["assignee"].strip()
        stories.append({
            "jira_key": row["id"],
            "title": row["title"],
            "module": row["module"],
            "labels": [row["module"].replace(" ", "-").replace("&", "and")],
            "priority": PRIORITY_MAP.get(row["priority"], row["priority"]),
            "status": row["status"],
            "story_points": int(row["story_points"]) if row["story_points"].strip() else None,
            "sprint_name": row["sprint"].strip(),
            "sprint_id": None,
            "assignee": None,
            "csv_assignee_hint": None if assignee.lower() == "unassigned" else assignee,
            "dependencies": deps,
            "web_url": None,
            "is_sample": True,
        })

    sprints = list(dict.fromkeys(s["sprint_name"] for s in stories))

    output = {
        "project_key": "SCRUM",
        "sprints": sprints,
        "record_count": len(stories),
        "is_sample": True,
        "note": ("Preview data only - these stories are not yet created in real "
                 "Jira. Run upload_to_jira.py (from a machine with network access "
                 "to your Jira site) to create them for real, then re-run "
                 "fetch_jira_data.py to replace this preview with the real data."),
        "stories": stories,
    }

    with open(OUT_FILE, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2)

    print(f"Wrote {len(stories)} sample stories across {len(sprints)} sprint(s) to {OUT_FILE}")
    print("Sprints:", sprints)


if __name__ == "__main__":
    main()
