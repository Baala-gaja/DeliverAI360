"""
structured_store_to_excel.py

A small, standalone helper for DeliverAI 360.

WHAT THIS SCRIPT DOES
----------------------
1. Reads structured_store.json (the raw, normalized list of Sprint
   stories produced by fetch_jira_data.py).
2. Writes every story into a nicely-formatted Excel workbook
   (structured_store.xlsx) - one row per story, with the status and
   priority columns color-coded so it's easy to scan.
3. Automatically opens that workbook in Excel (or whatever program your
   computer uses to open .xlsx files) as soon as it's done, so you don't
   have to go find the file yourself.

This is intentionally simpler than build_excel_report.py (which reads
*five* different JSON files and builds a multi-sheet analysis report).
This script only needs structured_store.json and is meant for quick,
no-fuss "just show me the raw backlog in Excel" use.

Requirements:
    pip install openpyxl

Run with:
    python structured_store_to_excel.py
"""

# --- Standard library imports ------------------------------------------
# json   -> lets us read the .json file into a normal Python dict/list
# os     -> gives us os.startfile(), the Windows-only "open this file
#           with whatever program is normally used to open it" function
# platform -> tells us which operating system we're running on (Windows,
#             macOS, or Linux), so we can choose the right "open the
#             file" command for each one
# subprocess -> lets us run an external command (used for macOS/Linux)
# sys    -> lets us print error messages and exit cleanly if something
#           goes wrong
# pathlib.Path -> a friendlier way to build file paths than plain strings
from pathlib import Path
import json
import os
import platform
import subprocess
import sys

# --- Third-party import --------------------------------------------------
# openpyxl is the library that actually creates/writes .xlsx files.
# It is not part of core Python, so it must be installed separately
# with: pip install openpyxl
try:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter
except ImportError:
    print("ERROR: the 'openpyxl' package is required. Install it with:")
    print("    pip install openpyxl")
    sys.exit(1)

# --- File locations --------------------------------------------------------
# BASE is the folder this script lives in, so the script works no matter
# where you run it from (double-click, terminal, etc.) as long as the
# JSON file is sitting right next to it.
BASE = Path(__file__).parent
IN_FILE = BASE / "structured_store.json"
OUT_FILE = BASE / "structured_store.xlsx"

# --- Simple color lookup tables --------------------------------------------
# These map each possible Status/Priority value to a hex color code, so
# every "Blocked" story gets a red cell, every "Done" story gets a green
# cell, and so on. Using a dictionary like this means adding a new
# status later is a one-line change, not a rewrite.
FONT_NAME = "Calibri"
HEADER_FILL = PatternFill("solid", start_color="1F4E78")
HEADER_FONT = Font(name=FONT_NAME, bold=True, color="FFFFFF")
THIN = Side(style="thin", color="D9D9D9")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)

STATUS_FILL = {
    "Done": "C6EFCE",
    "In Progress": "FFEB9C",
    "In Review": "BDD7EE",
    "Blocked": "FFC7CE",
    "To Do": "E7E6E6",
}
STATUS_FONT = {
    "Done": "006100",
    "In Progress": "9C6500",
    "In Review": "1F4E78",
    "Blocked": "9C0006",
    "To Do": "595959",
}
PRIORITY_FILL = {
    "Highest": "C00000",
    "High": "ED7D31",
    "Medium": "FFC000",
    "Low": "70AD47",
}

# The column order for the "Stories" sheet, and the matching key in each
# story's dictionary (from structured_store.json) that supplies the value.
COLUMNS = [
    ("Jira Key", "jira_key"),
    ("Title", "title"),
    ("Module", "module"),
    ("Labels", "labels"),                 # list -> joined into a string
    ("Priority", "priority"),
    ("Status", "status"),
    ("Story Points", "story_points"),
    ("Sprint", "sprint_name"),
    ("Assignee", "csv_assignee_hint"),
    ("Depends On", "dependencies"),       # list -> joined into a string
    ("Link", "web_url"),
]


def load_structured_store(path):
    """Read structured_store.json off disk and hand back the parsed data.

    Exits with a friendly error message instead of a scary Python
    traceback if the file is missing (e.g. fetch_jira_data.py hasn't
    been run yet).
    """
    if not path.exists():
        print(f"ERROR: could not find {path.name} in this folder.")
        print("Run fetch_jira_data.py first to generate it.")
        sys.exit(1)
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def build_workbook(store):
    """Turn the parsed structured_store.json data into an openpyxl Workbook.

    Returns the finished Workbook object (still in memory - not saved
    to disk yet). Keeping this as its own function makes it easy to
    test or reuse without also triggering a save + auto-open.
    """
    stories = store["stories"]

    wb = Workbook()

    # ---- "Info" sheet: a quick header telling you what you're looking at ----
    info = wb.active
    info.title = "Info"
    info["A1"] = "DeliverAI 360 - structured_store.json export"
    info["A1"].font = Font(name=FONT_NAME, bold=True, size=14, color="1F4E78")
    info["A2"] = f"Project: {store.get('project_key')}"
    info["A3"] = f"Sprint: {store.get('sprint')}"
    info["A4"] = f"Story count: {store.get('record_count', len(stories))}"
    for row in ("A2", "A3", "A4"):
        info[row].font = Font(name=FONT_NAME, size=11)
    info.column_dimensions["A"].width = 50

    # ---- "Stories" sheet: one row per story, straight from the JSON ----
    ws = wb.create_sheet("Stories")

    # Write the header row (bold, dark-blue background, white text).
    headers = [label for label, _key in COLUMNS]
    ws.append(headers)
    for cell in ws[1]:
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = BORDER

    # Write one row per story. Some fields (labels, dependencies) are
    # lists in the JSON, so we join them into a comma-separated string
    # since a spreadsheet cell can only hold plain text/numbers.
    link_column_index = len(COLUMNS)  # "Link" is the last column
    for story in stories:
        row = []
        for _label, key in COLUMNS:
            value = story.get(key)
            if isinstance(value, list):
                value = ", ".join(value) if value else "-"
            row.append(value)
        ws.append(row)

    # Style each data row: color the Status/Priority cells, turn the
    # Link column into a clickable "Open in Jira" hyperlink, add thin
    # borders, and apply the base font everywhere.
    priority_col = [key for _label, key in COLUMNS].index("priority") + 1
    status_col = [key for _label, key in COLUMNS].index("status") + 1

    for r in range(2, 2 + len(stories)):
        status = ws.cell(r, status_col).value
        priority = ws.cell(r, priority_col).value
        ws.cell(r, status_col).fill = PatternFill("solid", start_color=STATUS_FILL.get(status, "FFFFFF"))
        ws.cell(r, status_col).font = Font(name=FONT_NAME, color=STATUS_FONT.get(status, "000000"), bold=True)
        ws.cell(r, priority_col).fill = PatternFill("solid", start_color=PRIORITY_FILL.get(priority, "FFFFFF"))
        ws.cell(r, priority_col).font = Font(name=FONT_NAME, color="FFFFFF", bold=True)

        link_cell = ws.cell(r, link_column_index)
        if link_cell.value:
            link_cell.hyperlink = link_cell.value
            link_cell.value = "Open in Jira"
            link_cell.font = Font(name=FONT_NAME, color="0563C1", underline="single")

        for c in range(1, len(COLUMNS) + 1):
            ws.cell(r, c).border = BORDER
            if ws.cell(r, c).font is None:
                ws.cell(r, c).font = Font(name=FONT_NAME)

    # Make the sheet pleasant to scroll/filter: a dropdown filter on the
    # header row, the header always visible while scrolling, and
    # reasonable column widths instead of Excel's default "too narrow".
    ws.auto_filter.ref = f"A1:{get_column_letter(len(COLUMNS))}{1 + len(stories)}"
    ws.freeze_panes = "A2"
    widths = [12, 45, 18, 16, 11, 13, 12, 16, 14, 24, 14]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w

    return wb


def open_in_excel(path):
    """Open the freshly-written file with whatever program the computer
    normally uses for .xlsx files (Excel, in almost all cases).

    Different operating systems need a different command to do this:
      - Windows: os.startfile() - built into Python, no extra install
      - macOS:   the "open" command
      - Linux:   the "xdg-open" command
    If none of that works for some reason, we don't crash the whole
    script - we just tell the user where to find the file so they can
    open it by hand.
    """
    system = platform.system()
    try:
        if system == "Windows":
            os.startfile(path)  # type: ignore[attr-defined]
        elif system == "Darwin":
            subprocess.run(["open", str(path)], check=False)
        else:
            subprocess.run(["xdg-open", str(path)], check=False)
        print(f"Opened {path.name} in your default spreadsheet program.")
    except Exception as exc:
        print(f"Could not auto-open the file ({exc}).")
        print(f"You can open it manually from:\n  {path}")


def main():
    # --no-open: added so orchestrator.py (and auto_refresh.py, which runs
    # orchestrator.py unattended on a timer) can call this script as a
    # pipeline step without Excel popping open on screen every single run -
    # auto-opening only makes sense when a person runs this script
    # directly, by hand, wanting to look at the result immediately.
    auto_open = "--no-open" not in sys.argv

    print(f"Reading {IN_FILE.name} ...")
    store = load_structured_store(IN_FILE)

    print("Building Excel workbook ...")
    wb = build_workbook(store)

    wb.save(OUT_FILE)
    print(f"Wrote {OUT_FILE.name} ({len(store['stories'])} stories).")

    if auto_open:
        open_in_excel(OUT_FILE)


if __name__ == "__main__":
    main()
