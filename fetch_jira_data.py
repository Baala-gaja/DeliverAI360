"""
fetch_jira_data.py

Integration Layer + Data Layer for the DeliverAI 360 pipeline.

Implements the "Jira REST API Client", "Data Fetch Service", and
"Data Normalizer" boxes from the architecture diagram, and writes the
"Structured Store" (JSON) that the AI/Logic layer will read from next.

This calls the real Jira REST API directly (Basic Auth with an API
token), so it needs to run somewhere with outbound network access to
*.atlassian.net (this sandbox's proxy blocks that domain, which is why
the current structured_store.json in this folder was produced via the
Atlassian MCP connector instead - see NOTE at the bottom of this file).

Requirements:
    pip install requests

Before running:
    1. config.py must be filled in with real JIRA_EMAIL, JIRA_API_TOKEN,
       JIRA_SITE, JIRA_PROJECT_KEY (already present in this folder).
    2. sample_jira_test_data.csv must be present (used only to backfill
       the "dependencies" field, which Jira does not store natively for
       these issues - see NOTE below).

Run with:
    python fetch_jira_data.py
"""

# --- Standard library imports --------------------------------------------
# csv  -> reads sample_jira_test_data.csv (used only to recover the
#         "dependencies"/"module" info that never made it into Jira - see
#         load_csv_dependency_map() below)
# json -> writes the final structured_store.json file
# re   -> used by derive_sprint_name() below to recover a sprint bucket
#         from an issue's labels when it was never placed in a real Jira
#         Sprint container (see that function's docstring)
# sys  -> lets us print a message and exit cleanly if config.py is missing
import csv
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

# Matches labels like "Sprint-21" or "Sprint-22" (upload_to_jira.py /
# createJiraIssue calls apply these since Jira labels can't contain
# spaces - see sanitize() in build_dashboard.py). Converted back to
# "Sprint 21" for display, matching how build_sample_new_sprints.py
# names sprints from the CSV.
SPRINT_LABEL_RE = re.compile(r"^Sprint-(\d+)$")
# Labels like "Release-July2026" already match the desired display name
# as-is (the original sprint name had no spaces), so no conversion needed.
RELEASE_LABEL_RE = re.compile(r"^Release-")

# --- Third-party imports ---------------------------------------------------
# requests                    -> makes the HTTP calls to the Jira REST API
# requests.auth.HTTPBasicAuth -> packages email + API token for Jira's
#                                 "Basic Auth" login scheme
import requests
from requests.auth import HTTPBasicAuth

try:
    from config import JIRA_EMAIL, JIRA_API_TOKEN, JIRA_SITE, JIRA_PROJECT_KEY
except ImportError:
    print("ERROR: config.py not found or incomplete.")
    sys.exit(1)

BASE_URL = f"https://{JIRA_SITE}/rest/api/3"
AUTH = HTTPBasicAuth(JIRA_EMAIL, JIRA_API_TOKEN)
HEADERS = {"Accept": "application/json"}

CSV_FILE = "sample_jira_test_data.csv"
OUT_FILE = "structured_store.json"
# Written every run, alongside structured_store.json - see
# compute_new_since_last_fetch()'s docstring. Read by build_dashboard.py
# to show a "New Since Last Refresh" panel with full details (module,
# priority, status, points, sprint) for anything added since the
# previous fetch, or an explicit "nothing new" message when empty.
NEW_SINCE_FILE = "new_since_last_fetch.json"
# Written by upload_to_jira.py after it creates issues for real - maps
# each CSV row's own "id" (e.g. "PROJ-1001") to the real Jira key Jira
# assigned it (e.g. "SCRUM-142"). Once new sprints have actually been
# uploaded, this lets us recover dependency/module info by real key
# instead of guessing a position-based key that only ever worked for
# the original single-sprint 100-row dataset (see
# load_csv_dependency_map()'s docstring below).
ID_MAP_FILE = "id_to_jira_key.json"

# Jira stores "Story Points" and "Sprint" as custom fields rather than
# built-in ones, and every Jira site can number them differently. These
# two ids (customfield_10016 / customfield_10020) are what this
# particular Jira site uses - if you point this script at a different
# Jira site, check Jira's field settings for the right numbers.
STORY_POINTS_FIELD = "customfield_10016"
SPRINT_FIELD = "customfield_10020"
# The full list of fields we ask Jira to include in the API response for
# each issue (asking for only what we need keeps the response smaller
# and faster).
#
# components / parent / issuelinks / issuetype were added so this script
# can read Jira's REAL structured fields instead of only the label/CSV
# workarounds below - see derive_module(), derive_epic_and_parent(), and
# extract_dependencies_from_links(). Old issues that predate these fields
# being set still fall back to the label/CSV logic automatically, so
# nothing that already worked breaks.
FIELDS = ["summary", "description", "priority", "status", "labels",
          "assignee", STORY_POINTS_FIELD, SPRINT_FIELD,
          "components", "parent", "issuelinks", "issuetype"]

# Link-type phrases (Jira's own wording, e.g. "is blocked by", "depends
# on") that we treat as a real dependency - i.e. "this issue can't really
# be considered done until the other one is". Matched case-insensitively
# against whichever direction's phrase applies to THIS issue (see
# extract_dependencies_from_links()). Kept as a list of substrings
# instead of an exact set since different Jira sites/admins sometimes
# name a custom "Depends on" link type slightly differently.
DEPENDENCY_LINK_PHRASES = ("blocked by", "depends on")


# ---------------------------------------------------------------------
# Jira REST API Client + Data Fetch Service
# ---------------------------------------------------------------------
def fetch_all_issues(jql, fields, page_size=100):
    """Fetch every issue matching a JQL query, handling pagination.

    Jira never hands back more than ~100 issues in one API response, so
    if there are more than that, it gives us a "nextPageToken" we have
    to send back on the next request to get the following page. This
    loop keeps asking for "the next page" until Jira says there isn't
    one, collecting every issue along the way.
    """
    issues = []
    next_token = None

    while True:
        params = {
            "jql": jql,
            "fields": ",".join(fields),
            "maxResults": page_size,
        }
        if next_token:
            params["nextPageToken"] = next_token

        resp = requests.get(f"{BASE_URL}/search/jql", headers=HEADERS,
                            auth=AUTH, params=params)
        resp.raise_for_status()  # stop immediately with a clear error if Jira rejects the request
        data = resp.json()

        issues.extend(data.get("issues", []))
        next_token = data.get("nextPageToken")
        if not next_token or not data.get("issues"):
            break  # no more pages left

    return issues


# ---------------------------------------------------------------------
# Data Normalizer
# ---------------------------------------------------------------------
def load_csv_dependency_map(csv_path, id_map_path=None):
    """Build a PROJ-id -> real-Jira-key map and per-story dependency/module lookup.

    NOTE: the CSV's "dependencies" column (PROJ-xxxx ids) was never written
    into Jira as real issue links when the stories were bulk-created - Jira
    only got summary/description/priority/labels. This function recovers
    that dependency information from the CSV so the structured store still
    carries it. If you later add real "blocks / is blocked by" issue links
    in Jira, prefer reading those instead (via the issuelinks field).

    Two ways to map a CSV row's own "id" (e.g. "PROJ-1001") to the real
    Jira key it became:
      1. Preferred: id_to_jira_key.json (written by upload_to_jira.py
         after it actually creates the issues) - this is accurate for
         ANY CSV, including ones with multiple sprints uploaded at
         different times.
      2. Fallback: assume row order maps 1:1 to SCRUM-5, SCRUM-6, ... -
         this only holds for the original single-sprint 100-row dataset
         this project shipped with, kept for backward compatibility.
    """
    with open(csv_path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    id_map = {}
    if id_map_path and Path(id_map_path).exists():
        with open(id_map_path, encoding="utf-8") as f:
            id_map = json.load(f)

    if id_map:
        proj_to_key = {row["id"]: id_map.get(row["id"], row["id"]) for row in rows}
    else:
        proj_to_key = {row["id"]: f"SCRUM-{i + 5}" for i, row in enumerate(rows)}

    csv_by_key = {}
    for row in rows:
        key = proj_to_key[row["id"]]
        deps_raw = [d.strip() for d in row["dependencies"].split(";") if d.strip()]
        csv_by_key[key] = {
            "module": row["module"],
            "csv_assignee_hint": row["assignee"],
            "dependencies": [proj_to_key.get(d, d) for d in deps_raw],
        }
    return csv_by_key


def derive_module_name(labels):
    """Recover a story's module from its labels.

    upload_to_jira.py tags every story it creates with a sanitized
    version of its module name as a Jira label (see create_issue():
    `row["module"].replace(" ", "-").replace("&", "and")` - e.g.
    "Login & Auth" -> "Login-and-Auth", "File Upload" -> "File-Upload").
    That label is present on every real story regardless of which batch
    created it, so it's a more reliable source of truth than the CSV
    lookup below (which only ever covers whichever single batch of
    stories was most recently uploaded - see load_csv_dependency_map()'s
    docstring). We just have to skip past the OTHER kind of label an
    issue might carry (a Sprint-NN / Release-* label - see
    derive_sprint_name() above) to find it.
    """
    for label in labels:
        if SPRINT_LABEL_RE.match(label) or RELEASE_LABEL_RE.match(label):
            continue
        return label.replace("-and-", " & ").replace("-", " ")
    return None


def derive_module(fields, labels, csv_module):
    """Figure out an issue's module/feature-area, preferring the real
    Jira data over the workarounds this pipeline originally shipped with.

    Three sources, in order of trust:
      1. Components - Jira's real, built-in field for exactly this
         purpose. If the issue has one or more Components set, use the
         first one. This is the CORRECT source going forward - set
         Components on new issues instead of relying on labels.
      2. The module label (see derive_module_name()'s docstring) - kept
         as a fallback for the original 100+ sample stories, which were
         bulk-created with a label instead of a real Component.
      3. The CSV lookup - last resort, only ever covers whichever single
         upload batch is still reflected in sample_jira_test_data.csv.
    """
    components = fields.get("components") or []
    if components:
        return components[0].get("name")
    return derive_module_name(labels) or csv_module


def derive_epic_and_parent(fields):
    """Read the issue's Parent field and figure out whether that parent
    is an Epic (for a Story/Bug) or just a parent Story/Bug (for a
    Subtask) - team-managed projects like this one use a single "Parent"
    field for both relationships, not a separate "Epic Link" field.

    Returns (epic_key, epic_name, parent_key, parent_summary) - epic_*
    is populated only when the parent is genuinely an Epic; parent_* is
    populated for a Subtask's immediate parent regardless of that
    parent's own type (a Subtask's parent is always some other issue,
    never an Epic directly).
    """
    parent = fields.get("parent")
    if not parent:
        return None, None, None, None
    parent_fields = parent.get("fields") or {}
    parent_key = parent.get("key")
    parent_summary = parent_fields.get("summary")
    parent_type = ((parent_fields.get("issuetype") or {}).get("name") or "")
    if parent_type == "Epic":
        return parent_key, parent_summary, None, None
    return None, None, parent_key, parent_summary


def extract_dependencies_from_links(fields):
    """Read real Jira Issue Links and pull out the ones that represent a
    genuine dependency ("this issue depends on / is blocked by that
    one"), instead of relying on the CSV backfill.

    Each entry in the issuelinks field describes one link from this
    issue's perspective, and carries EITHER an "inwardIssue" or an
    "outwardIssue" (never both) plus a type object with "inward"/
    "outward" phrases (e.g. type.inward = "is blocked by", type.outward
    = "blocks"). Whichever one of those two keys is present tells you
    which phrase applies to THIS issue - e.g. if "inwardIssue" is
    present, this issue plays the "inward" role, so type.inward
    ("is blocked by") is the phrase describing the relationship from
    this issue's side.

    Only links whose applicable phrase matches DEPENDENCY_LINK_PHRASES
    (e.g. "is blocked by", a custom "depends on" type) count as a
    dependency - a plain "relates to" link does not.
    """
    deps = []
    for link in fields.get("issuelinks") or []:
        link_type = link.get("type") or {}
        if "inwardIssue" in link:
            phrase = (link_type.get("inward") or "").lower()
            other = link["inwardIssue"]
        elif "outwardIssue" in link:
            phrase = (link_type.get("outward") or "").lower()
            other = link["outwardIssue"]
        else:
            continue
        if any(p in phrase for p in DEPENDENCY_LINK_PHRASES):
            deps.append(other.get("key"))
    return deps


def derive_sprint_name(sprint_list, labels):
    """Figure out which sprint bucket an issue belongs to.

    Preferred: the real Jira Sprint custom field (sprint_list) - this is
    set when an issue actually lives inside a Jira Agile Sprint container.

    Fallback: issues created via the Atlassian REST API's plain
    createJiraIssue call (as opposed to the Agile Sprint-assignment API,
    which isn't reachable from every environment - see upload_to_jira.py's
    NOTE) never get a real Sprint field, only a descriptive label like
    "Sprint-21" or "Release-July2026". Recover the sprint name from that
    label instead of leaving it blank - this is what fixes the old bug
    where every such issue silently fell into a single bogus
    "Multiple Sprints (N)" bucket.

    Only if neither is present does this return None (a genuinely
    un-sprinted, unlabeled issue).
    """
    if sprint_list:
        return sprint_list[0]["name"], sprint_list[0]["id"]
    for label in labels:
        m = SPRINT_LABEL_RE.match(label)
        if m:
            return f"Sprint {m.group(1)}", None
        if RELEASE_LABEL_RE.match(label):
            return label, None
    return None, None


def compute_new_since_last_fetch(records, out_file):
    """Diff this run's fetched issues against the PREVIOUS structured_store.json
    (the one about to be overwritten) to find anything genuinely new -
    i.e. added to Jira since the last time this script ran.

    This is what makes "did anyone add a mid-sprint story?" answerable
    without a person having to eyeball the whole dashboard: every run
    writes new_since_last_fetch.json with the full details (module,
    priority, status, points, sprint - everything normalize_issue()
    already produces) of just the new issues, or an empty list if none.

    Must be called BEFORE structured_store.json is overwritten with this
    run's data, since it needs to read the PREVIOUS run's keys first.

    The very first time this ever runs (no previous structured_store.json
    on disk yet), every fetched issue would technically look "new" - that's
    not useful information, so this case is flagged as
    baseline_established=True with an empty new_issues list instead of
    dumping the entire project as "new".
    """
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    prev_path = Path(out_file)
    if not prev_path.exists():
        return {"checked_at": now, "baseline_established": True, "new_count": 0, "new_issues": []}

    try:
        prev_store = json.load(open(prev_path, encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        # Previous file is missing/corrupt - treat like a first run rather
        # than crash or wrongly flag everything as new.
        return {"checked_at": now, "baseline_established": True, "new_count": 0, "new_issues": []}

    prev_keys = set()
    for section in ("stories", "bugs", "subtasks"):
        prev_keys.update(r["jira_key"] for r in prev_store.get(section, []))

    new_issues = [r for r in records if r["jira_key"] not in prev_keys]
    new_issues.sort(key=lambda r: int(r["jira_key"].split("-")[1]))
    return {
        "checked_at": now,
        "baseline_established": False,
        "new_count": len(new_issues),
        "new_issues": new_issues,
    }


def _plain_text_from_adf(node):
    """Flatten a Jira "description" field to plain text.

    Team-managed Jira projects store rich-text fields (description,
    comments) as Atlassian Document Format - a nested JSON tree of
    paragraph/text/bulletList/etc. nodes - rather than a plain string.
    This walks that tree and concatenates every "text" node's content,
    inserting a blank line between top-level blocks (paragraphs, list
    items, headings) so multi-paragraph descriptions stay readable.
    Handles the plain-string case too (some older issues/imports still
    have a bare string here), and returns None for a genuinely empty
    description instead of an empty string, so callers can do a simple
    `if story["description"]:` check.
    """
    if node is None:
        return None
    if isinstance(node, str):
        text = node.strip()
        return text or None

    lines = []

    def walk(n):
        if isinstance(n, dict):
            if n.get("type") == "text":
                lines.append(n.get("text", ""))
            for child in n.get("content", []) or []:
                walk(child)
            if n.get("type") in ("paragraph", "heading", "listItem"):
                lines.append("\n")
        elif isinstance(n, list):
            for child in n:
                walk(child)

    walk(node)
    text = "".join(lines).strip()
    # Collapse the run of single "\n" separators walk() emits between
    # blocks down to at most a blank line, and drop leading/trailing junk.
    text = "\n".join(line for line in text.splitlines() if line.strip() or line == "")
    return text or None


def normalize_issue(issue, csv_lookup, site):
    """Turn one raw Jira API issue object into our own flat, simple dict.

    Jira's raw API response nests everything (fields.priority.name,
    fields.status.name, etc). This function "flattens" all of that,
    picks sensible defaults when a field is empty, and merges in the
    extra module/dependency info recovered from the CSV - so every
    later script in the pipeline can just do story["priority"] instead
    of story["fields"]["priority"]["name"].
    """
    fields = issue["fields"]
    key = issue["key"]

    issue_type = (fields.get("issuetype") or {}).get("name")
    priority = (fields.get("priority") or {}).get("name")
    status = (fields.get("status") or {}).get("name")
    assignee = fields.get("assignee")
    assignee_name = assignee.get("displayName") if assignee else None
    labels = fields.get("labels", [])
    # The Sprint custom field holds a *list* (an issue can technically be
    # in more than one sprint historically) - we only care about the
    # current/most-recent one, so we take the first entry if present.
    # See derive_sprint_name() for the label-based fallback.
    sprint_list = fields.get(SPRINT_FIELD) or []
    sprint_name, sprint_id = derive_sprint_name(sprint_list, labels)

    extra = csv_lookup.get(key, {})
    # Module: real Components field first, then the module label, then
    # the CSV lookup - see derive_module()'s docstring.
    module = derive_module(fields, labels, extra.get("module"))

    # Epic / parent: read from the real Parent field (team-managed
    # projects use one Parent field for both "Story's Epic" and
    # "Subtask's parent Story" - see derive_epic_and_parent()'s docstring).
    epic_key, epic_name, parent_key, parent_summary = derive_epic_and_parent(fields)

    # Dependencies: prefer REAL Jira Issue Links (is blocked by / depends
    # on) over the CSV backfill - see extract_dependencies_from_links()'s
    # docstring. Only fall back to the CSV for issues that don't have any
    # real dependency links yet (e.g. the original 100 sample stories,
    # which were bulk-created without issue links - see
    # load_csv_dependency_map()'s docstring).
    jira_deps = extract_dependencies_from_links(fields)
    if jira_deps:
        dependencies, dependencies_source = jira_deps, "jira_links"
    elif extra.get("dependencies"):
        dependencies, dependencies_source = extra["dependencies"], "csv_backfill"
    else:
        dependencies, dependencies_source = [], "none"

    # Description comes back from Jira as Atlassian Document Format (a
    # nested JSON structure), not plain text - flatten it to plain text
    # here so every downstream consumer (esp. the AI Assistant, which
    # feeds this straight into an LLM prompt) can just read a string.
    # Older/plain-text description fields (or a missing description)
    # both degrade gracefully to None.
    description_text = _plain_text_from_adf(fields.get("description"))

    return {
        "jira_key": key,
        "issue_type": issue_type,
        "title": fields.get("summary"),
        "description": description_text,
        "module": module,
        "epic_key": epic_key,
        "epic_name": epic_name,
        "parent_key": parent_key,
        "parent_summary": parent_summary,
        "labels": labels,
        "priority": priority,
        "status": status,
        "story_points": fields.get(STORY_POINTS_FIELD),
        "sprint_name": sprint_name,
        "sprint_id": sprint_id,
        "assignee": assignee_name,
        "csv_assignee_hint": extra.get("csv_assignee_hint"),
        "dependencies": dependencies,
        "dependencies_source": dependencies_source,
        "web_url": f"https://{site}/browse/{key}",
    }


def main():
    # 1. Ask Jira (via JQL, its search query language) for every Story,
    #    Bug, and Subtask in this project, across ALL sprints - not just
    #    Sprint 1. Each issue's own sprint_name/sprint_id (set below by
    #    normalize_issue) is what the rest of the pipeline uses to tell
    #    sprints apart, so there's no need to filter by sprint here.
    #
    #    This used to also require "labels is not EMPTY" to keep out
    #    Jira's own auto-generated onboarding/demo issues (e.g. "Task 1",
    #    "Task 2"). That's no longer needed now that "Task" isn't in the
    #    issuetype list below, AND it was silently dropping real stories
    #    that a teammate created straight in the Jira UI without adding a
    #    label - now that Components/Parent are read directly (see
    #    derive_module()/derive_epic_and_parent()), a real issue no
    #    longer needs a label at all to be picked up correctly.
    jql = (f"project = {JIRA_PROJECT_KEY} AND issuetype in (Story, Bug, Subtask) "
           f"ORDER BY key ASC")
    print(f"Fetching issues: {jql}")
    raw_issues = fetch_all_issues(jql, FIELDS)
    print(f"Fetched {len(raw_issues)} issues")

    # 2. Load the CSV so we can recover "dependencies" info Jira itself
    #    doesn't have (see load_csv_dependency_map's docstring for why -
    #    "module" is now read from each issue's own Jira label instead,
    #    via derive_module_name() above, since the CSV only ever covers
    #    whichever single batch of stories was most recently uploaded).
    #    Prefers id_to_jira_key.json (written by upload_to_jira.py) if
    #    present, so this works correctly even after multiple
    #    upload_to_jira.py runs have added new sprints.
    csv_lookup = load_csv_dependency_map(CSV_FILE, ID_MAP_FILE)

    # 3. Flatten every raw Jira issue into our own simple dict shape, and
    #    put them back in Jira-key order (SCRUM-5, SCRUM-6, ...) since
    #    Jira's API doesn't always return them pre-sorted that way.
    records = [normalize_issue(issue, csv_lookup, JIRA_SITE) for issue in raw_issues]
    records.sort(key=lambda r: int(r["jira_key"].split("-")[1]))

    # 3b. Figure out what's new since the LAST time this script ran, by
    #     diffing against the structured_store.json that's still on disk
    #     from the previous run (about to be overwritten below). Must
    #     happen before that overwrite - see the function's docstring.
    new_since = compute_new_since_last_fetch(records, OUT_FILE)
    if new_since["baseline_established"]:
        print("First run (no previous structured_store.json found) - establishing baseline; "
              "nothing to report as 'new' yet.")
    elif new_since["new_count"]:
        new_keys = ", ".join(r["jira_key"] for r in new_since["new_issues"])
        print(f"{new_since['new_count']} new issue(s) since last fetch: {new_keys}")
    else:
        print("No new issues since last fetch.")

    # Split by issue type. The grouping/risk/regression/readiness engines
    # and the dashboard were all built and tested against Story-only
    # data, so "stories" stays Story-only for backward compatibility -
    # nothing downstream breaks or silently starts mixing Bug/Subtask
    # counts into "Total Stories". Bugs and Subtasks are still fetched
    # and normalized in full (including their own dependencies/links) and
    # written out under their own top-level keys below, ready for a
    # future dashboard section to consume - they're just not folded into
    # the existing Story-only calculations yet.
    stories = [r for r in records if r["issue_type"] == "Story"]
    bugs = [r for r in records if r["issue_type"] == "Bug"]
    subtasks = [r for r in records if r["issue_type"] == "Subtask"]

    # Dependency-source visibility: how many stories are relying on the
    # CSV backfill vs. real Jira Issue Links vs. having no dependency
    # data at all. New issues created with real "is blocked by"/"depends
    # on" links pick that up automatically (see
    # extract_dependencies_from_links()); only issues with neither real
    # links nor a CSV row fall through with empty dependencies.
    dep_source_counts = {"jira_links": 0, "csv_backfill": 0, "none": 0}
    for r in stories:
        dep_source_counts[r["dependencies_source"]] += 1
    if dep_source_counts["none"]:
        print(f"NOTE: {dep_source_counts['none']} stor{'y' if dep_source_counts['none']==1 else 'ies'} "
              f"have no dependency data at all (no real Jira Issue Links, no CSV row) - this may "
              f"reflect a genuine absence of dependencies, or just data that hasn't been linked yet.")
    print(f"Dependency sources across stories: {dep_source_counts['jira_links']} from real Jira Issue "
          f"Links, {dep_source_counts['csv_backfill']} from the CSV backfill, "
          f"{dep_source_counts['none']} with none.")

    # 4. Wrap everything up with a bit of metadata and write it out as
    #    structured_store.json - this is the single file every other
    #    script in the pipeline (grouping, risk detection, dashboards,
    #    etc.) reads from. "sprints" lists every distinct sprint found
    #    across all fetched Story issues (build_dashboard.py's sprint
    #    selector reads this); "sprint" is kept for backward compatibility
    #    with scripts/tools that only expect a single label - it's purely
    #    informational now, since every story gets its own real
    #    sprint_name from normalize_issue()/derive_sprint_name() above
    #    (no per-story fallback onto this value happens anymore).
    sprints_found = sorted({r["sprint_name"] for r in stories if r["sprint_name"]})
    unsprinted = sum(1 for r in stories if not r["sprint_name"])
    store = {
        "project_key": JIRA_PROJECT_KEY,
        "sprint": sprints_found[0] if len(sprints_found) == 1 else f"Multiple Sprints ({len(sprints_found)})",
        "sprints": sprints_found,
        "record_count": len(stories),
        "stories": stories,
        # New: fetched and normalized, not yet consumed by the
        # calculation engines/dashboard - see the comment above the
        # stories/bugs/subtasks split for why.
        "bugs": bugs,
        "subtasks": subtasks,
    }
    if unsprinted:
        print(f"WARNING: {unsprinted} stor{'y' if unsprinted==1 else 'ies'} have no real Sprint field and no "
              f"recognizable Sprint-NN/Release-* label - they'll show up as "
              f"'No Sprint' in the dashboard.")

    with open(OUT_FILE, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=2)

    with open(NEW_SINCE_FILE, "w", encoding="utf-8") as f:
        json.dump(new_since, f, indent=2)

    print(f"Wrote {len(stories)} stories, {len(bugs)} bugs, {len(subtasks)} subtasks to {OUT_FILE}")
    print(f"Sprints found: {sprints_found}")


if __name__ == "__main__":
    main()

# ---------------------------------------------------------------------
# NOTE on how structured_store.json in this folder was actually produced:
#
# This sandbox's network policy blocks outbound calls to *.atlassian.net,
# so this script could not be run here (same issue as upload_to_jira.py).
# The current structured_store.json was instead produced by fetching the
# same 100 issues through the connected Atlassian Rovo MCP connector and
# running them through equivalent normalization logic. Run this script
# from an environment with network access to regenerate the store
# directly from the REST API.
# ---------------------------------------------------------------------
