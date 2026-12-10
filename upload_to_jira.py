"""
upload_to_jira.py

Reads sample_jira_test_data.csv and creates all 100 stories in your Jira
Cloud project automatically via the Jira REST API - AND puts each story
into a real Jira Sprint (the same "Sprint" concept you see in the
Backlog view), grouped the same way the CSV's own "sprint" column
groups them.

WHY THIS MATTERS / WHAT CHANGED
--------------------------------
An earlier version of this script only ever set a Jira *label* (based on
the story's module, e.g. "Dashboard") - labels are just text tags, so
Jira's Backlog view has no idea they mean "this story belongs to Sprint
21". A label can't start/close a sprint, can't show burndown charts, and
doesn't group stories under a "Sprint 1 / Sprint 2" heading in the
Backlog screen the way real Sprints do.

This version instead uses Jira's *Agile* REST API
(/rest/agile/1.0/...), which is the actual API behind Sprints:
  1. It finds the Scrum board for your project.
  2. For every distinct sprint name in the CSV, it re-uses an existing
     Jira Sprint with that name if one already exists, or creates a
     brand-new one if it doesn't.
  3. After all 100 stories are created, it moves each story into the
     correct Sprint using the official "move issues to sprint" endpoint.

The end result: opening your project's Backlog view in Jira will show
the stories grouped under their real Sprints, not just tagged with a
label.

Requirements:
    pip install requests

Before running:
    1. Make sure config.py is in the SAME folder as this script, filled in with
       your real email, API token, site, and project key.
    2. Make sure sample_jira_test_data.csv is in the SAME folder as this script.
    3. Your Jira project needs a Scrum board (Team-managed and
       Company-managed Scrum projects both have one by default). Kanban
       -only projects don't support Sprints and this script will fail
       with a clear error message telling you that.

Run with:
    python upload_to_jira.py
"""

# --- Standard library imports --------------------------------------------
# csv     -> reads sample_jira_test_data.csv into a list of dictionaries
# json    -> turns Python dicts into the JSON text the Jira API expects
# sys     -> lets us print a message and stop the script cleanly on setup errors
from collections import defaultdict
import csv
import json
import sys
from pathlib import Path

# --- Third-party imports ---------------------------------------------------
# requests            -> makes the actual HTTP calls to Jira's REST API
# requests.auth.HTTPBasicAuth -> packages your email + API token the way
#                        Jira Cloud expects for "Basic Auth"
import requests
from requests.auth import HTTPBasicAuth

# --- Your Jira credentials/settings, loaded from config.py -----------------
# config.py is NOT committed anywhere - it just lives in this folder with
# your real email, API token, site, and project key filled in.
try:
    from config import JIRA_EMAIL, JIRA_API_TOKEN, JIRA_SITE, JIRA_PROJECT_KEY
except ImportError:
    print("ERROR: config.py not found or incomplete.")
    print("Make sure config.py is in the same folder as this script, with your real values filled in.")
    sys.exit(1)

CSV_FILE = "sample_jira_test_data.csv"
# Written after upload so fetch_jira_data.py can later recover each
# story's module/dependency info by its REAL Jira key instead of
# guessing a position-based one - see fetch_jira_data.py's
# load_csv_dependency_map() for why that matters once more than one
# batch of stories (i.e. more than one sprint) has been uploaded.
ID_MAP_FILE = "id_to_jira_key.json"

# Two different Jira REST APIs are used in this script:
#   /rest/api/3/...   - the standard "Jira Platform" API (creating issues)
#   /rest/agile/1.0/... - the "Jira Software" API (boards + sprints)
BASE_URL = f"https://{JIRA_SITE}/rest/api/3"
AGILE_URL = f"https://{JIRA_SITE}/rest/agile/1.0"

AUTH = HTTPBasicAuth(JIRA_EMAIL, JIRA_API_TOKEN)
HEADERS = {"Accept": "application/json", "Content-Type": "application/json"}

# Jira's Agile API will only move up to 50 issues into a sprint per
# request, so if a sprint ends up with more than 50 stories we have to
# split the request into batches of this size.
SPRINT_ASSIGN_BATCH_SIZE = 50

# Map our CSV priority names to Jira's default priority names
PRIORITY_MAP = {
    "Critical": "Highest",
    "High": "High",
    "Medium": "Medium",
    "Low": "Low",
}


def build_description(text):
    """Jira Cloud requires description in Atlassian Document Format (ADF), not plain text."""
    return {
        "type": "doc",
        "version": 1,
        "content": [
            {
                "type": "paragraph",
                "content": [{"type": "text", "text": text}],
            }
        ],
    }


# ---------------------------------------------------------------------
# Step 1: find the Scrum board for this project
# ---------------------------------------------------------------------
def get_scrum_board(project_key):
    """Look up the Scrum board attached to this project.

    Sprints in Jira always belong to a board, so before we can create or
    look up any Sprints we first need that board's numeric id. Returns
    None if no Scrum board is found (e.g. the project is Kanban-only).
    """
    params = {"projectKeyOrId": project_key, "type": "scrum"}
    resp = requests.get(f"{AGILE_URL}/board", headers=HEADERS, auth=AUTH, params=params)
    resp.raise_for_status()
    boards = resp.json().get("values", [])
    return boards[0] if boards else None


# ---------------------------------------------------------------------
# Step 2: look up every Sprint that already exists on that board
# ---------------------------------------------------------------------
def get_existing_sprints(board_id):
    """Return {sprint_name: sprint_id} for every sprint already on the board
    (future, active, and closed), so we don't create duplicate sprints if
    this script is run more than once.

    Jira returns results a page at a time (up to 50 by default), so we
    keep asking for the next page ("startAt") until Jira tells us
    "isLast": true.
    """
    sprints = {}
    start_at = 0
    while True:
        params = {"startAt": start_at, "maxResults": 50, "state": "active,future,closed"}
        resp = requests.get(f"{AGILE_URL}/board/{board_id}/sprint", headers=HEADERS, auth=AUTH, params=params)
        resp.raise_for_status()
        data = resp.json()
        for sprint in data.get("values", []):
            sprints[sprint["name"]] = sprint["id"]
        if data.get("isLast", True):
            break
        start_at += data.get("maxResults", 50)
    return sprints


# ---------------------------------------------------------------------
# Step 3: create any Sprints that don't exist yet
# ---------------------------------------------------------------------
def create_sprint(board_id, name):
    """Create a brand-new (empty, 'future') Sprint on the board with this name.

    We deliberately don't set startDate/endDate - the sprint is created
    in the "future" state, which is exactly what you want when bulk
    importing historical/sample data: it shows up correctly grouped in
    the Backlog view without pretending it's the currently active sprint.
    """
    payload = {"name": name, "originBoardId": board_id}
    resp = requests.post(f"{AGILE_URL}/sprint", headers=HEADERS, auth=AUTH, data=json.dumps(payload))
    resp.raise_for_status()
    return resp.json()["id"]


def ensure_sprints_exist(board_id, sprint_names):
    """Given every distinct sprint name found in the CSV, make sure a real
    Jira Sprint exists for each one - reusing one that's already there,
    or creating a new one. Returns {sprint_name: sprint_id}.
    """
    existing = get_existing_sprints(board_id)
    sprint_ids = {}

    for name in sprint_names:
        if name in existing:
            sprint_ids[name] = existing[name]
            print(f"  Using existing sprint '{name}' (id {existing[name]})")
        else:
            new_id = create_sprint(board_id, name)
            sprint_ids[name] = new_id
            print(f"  Created new sprint '{name}' (id {new_id})")

    return sprint_ids


# ---------------------------------------------------------------------
# Step 4: create the issues (unchanged from before, minus any sprint tagging)
# ---------------------------------------------------------------------
def create_issue(row, use_priority=True):
    fields = {
        "project": {"key": JIRA_PROJECT_KEY},
        "summary": row["title"],
        "description": build_description(row["description"]),
        "issuetype": {"name": "Story"},
        "labels": [row["module"].replace(" ", "-").replace("&", "and")],
    }

    if use_priority:
        mapped = PRIORITY_MAP.get(row["priority"], "Medium")
        fields["priority"] = {"name": mapped}

    payload = {"fields": fields}

    response = requests.post(
        f"{BASE_URL}/issue",
        headers=HEADERS,
        auth=AUTH,
        data=json.dumps(payload),
    )
    return response


# ---------------------------------------------------------------------
# Step 5: move the newly-created issues into their Sprints
# ---------------------------------------------------------------------
def assign_issues_to_sprint(sprint_id, issue_keys):
    """Move a batch of issues into a Sprint using Jira's official
    'move issues to sprint' endpoint - this is what actually makes them
    show up grouped under that sprint in the Backlog view.

    Jira caps this endpoint at 50 issues per call, so we split larger
    groups into chunks of SPRINT_ASSIGN_BATCH_SIZE.
    """
    for start in range(0, len(issue_keys), SPRINT_ASSIGN_BATCH_SIZE):
        batch = issue_keys[start:start + SPRINT_ASSIGN_BATCH_SIZE]
        payload = {"issues": batch}
        resp = requests.post(
            f"{AGILE_URL}/sprint/{sprint_id}/issue",
            headers=HEADERS, auth=AUTH, data=json.dumps(payload),
        )
        if resp.status_code >= 300:
            print(f"    WARNING: failed to move {len(batch)} issue(s) into sprint {sprint_id}: "
                  f"{resp.status_code} - {resp.text[:200]}")


def main():
    print(f"Connecting to: {JIRA_SITE}")
    print(f"Project key: {JIRA_PROJECT_KEY}")
    print(f"Reading stories from: {CSV_FILE}\n")

    try:
        with open(CSV_FILE, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
    except FileNotFoundError:
        print(f"ERROR: Could not find {CSV_FILE} in this folder.")
        print("Make sure the CSV file is in the same folder as this script.")
        sys.exit(1)

    print(f"Found {len(rows)} stories. Starting upload...\n")

    # ---- Set up real Jira Sprints before creating any issues ----
    print("Looking up the Scrum board for this project...")
    try:
        board = get_scrum_board(JIRA_PROJECT_KEY)
    except requests.RequestException as exc:
        print(f"ERROR: could not reach Jira to look up the board ({exc}).")
        sys.exit(1)

    if not board:
        print(f"ERROR: no Scrum board found for project '{JIRA_PROJECT_KEY}'.")
        print("Sprints only exist on Scrum boards - if this is a Kanban-only")
        print("project, add/enable a Scrum board first, then re-run this script.")
        sys.exit(1)

    board_id = board["id"]
    print(f"Found board '{board['name']}' (id {board_id})\n")

    # The CSV's own "sprint" column is our source of truth for which
    # sprint each story belongs to (e.g. "Sprint 21", "Sprint 22"). We
    # keep them in the order they first appear in the CSV so Sprint
    # creation order matches the order they show up in your data.
    sprint_names = list(dict.fromkeys(row["sprint"].strip() for row in rows if row.get("sprint", "").strip()))

    print(f"Found {len(sprint_names)} distinct sprint(s) in the CSV: {', '.join(sprint_names)}")
    print("Making sure each one exists as a real Jira Sprint...")
    sprint_ids = ensure_sprints_exist(board_id, sprint_names)
    print()

    # ---- Create every issue, remembering which sprint each one belongs to ----
    success_count = 0
    fail_count = 0
    priority_disabled = False
    # issue keys grouped by sprint name, so we can bulk-move them afterward
    created_by_sprint = defaultdict(list)
    # CSV row id (e.g. "PROJ-1001") -> the real Jira key it became, so
    # fetch_jira_data.py can recover module/dependency info accurately
    # later instead of guessing (see ID_MAP_FILE comment above).
    id_to_key = {}

    for i, row in enumerate(rows, start=1):
        response = create_issue(row, use_priority=not priority_disabled)

        if response.status_code == 201:
            issue_key = response.json().get("key")
            print(f"[{i}/{len(rows)}] Created {issue_key}: {row['title'][:50]}")
            success_count += 1

        elif response.status_code == 400 and "priority" in response.text.lower() and not priority_disabled:
            # Priority field not enabled on this project type — retry without it
            print("NOTE: Priority field isn't available on this project. Retrying without it...")
            priority_disabled = True
            response = create_issue(row, use_priority=False)
            if response.status_code == 201:
                issue_key = response.json().get("key")
                print(f"[{i}/{len(rows)}] Created {issue_key}: {row['title'][:50]}")
                success_count += 1
            else:
                issue_key = None
                print(f"[{i}/{len(rows)}] FAILED: {response.status_code} - {response.text[:200]}")
                fail_count += 1
        else:
            issue_key = None
            print(f"[{i}/{len(rows)}] FAILED: {response.status_code} - {response.text[:200]}")
            fail_count += 1

        sprint_name = row.get("sprint", "").strip()
        if issue_key and sprint_name:
            created_by_sprint[sprint_name].append(issue_key)
        if issue_key:
            id_to_key[row["id"]] = issue_key

    # ---- Move every created story into its correct Sprint ----
    print(f"\nAssigning created stories to their sprints...")
    for sprint_name, issue_keys in created_by_sprint.items():
        sprint_id = sprint_ids.get(sprint_name)
        if not sprint_id:
            print(f"  WARNING: no sprint id found for '{sprint_name}' - skipping {len(issue_keys)} issue(s)")
            continue
        assign_issues_to_sprint(sprint_id, issue_keys)
        print(f"  {sprint_name}: {len(issue_keys)} stor{'y' if len(issue_keys)==1 else 'ies'} assigned")

    # ---- Save the CSV-id -> real-Jira-key mapping for later re-fetches ----
    # Merge with any existing mapping file rather than overwrite, so
    # running this script again for a different batch of sprints doesn't
    # lose the earlier batch's mapping.
    existing_map = {}
    if Path(ID_MAP_FILE).exists():
        with open(ID_MAP_FILE, encoding="utf-8") as f:
            existing_map = json.load(f)
    existing_map.update(id_to_key)
    with open(ID_MAP_FILE, "w", encoding="utf-8") as f:
        json.dump(existing_map, f, indent=2)
    print(f"\nWrote {len(id_to_key)} new id->key mapping(s) to {ID_MAP_FILE} "
          f"({len(existing_map)} total) - fetch_jira_data.py uses this to recover "
          "module/dependency info by real key on future runs.")

    print(f"\nDone. {success_count} created, {fail_count} failed.")
    if priority_disabled:
        print("Note: Priority values were skipped because this project type doesn't support the Priority field by default.")
        print("Module names were still added as labels on each issue, so grouping/filtering by module still works.")
    print("Stories are now grouped under their real Sprints in Jira's Backlog view.")


if __name__ == "__main__":
    main()
