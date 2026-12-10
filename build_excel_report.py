"""
build_excel_report.py

Sample "Auto-Generated Report" (Presentation Layer) for DeliverAI 360.

Reads the outputs already produced by earlier pipeline stages -
structured_store.json (Data Layer), grouped_backlog.json (Grouping
Engine), risk_report.json (Risk & Dependency Detection) - and builds a
single Excel workbook a Scrum Master / Release Manager can open
directly, with color-coded status/priority, an icon set on risk score,
autofilter, and live formulas (COUNTIF/SUMIF) so the summary sheets
recalculate if the Backlog sheet is edited.

Run with:
    python build_excel_report.py
"""

# --- Standard library imports --------------------------------------------
# json          -> read the JSON files this report is built from
# pathlib.Path  -> friendlier file-path handling
import json
from pathlib import Path

# --- Third-party imports (openpyxl) ----------------------------------------
# Workbook                     -> the in-memory Excel file we build up,
#                                 sheet by sheet, then save at the end
# Font/PatternFill/Alignment/Border/Side -> cell styling (bold text,
#                                 background colors, text wrapping, borders)
# IconSetRule/ColorScaleRule    -> "conditional formatting" - lets Excel
#                                 itself color/icon-code cells based on
#                                 their value (e.g. red/yellow/green risk
#                                 icons) instead of us picking colors row
#                                 by row in Python
# get_column_letter             -> converts a column number (1, 2, 3...)
#                                 into its Excel letter (A, B, C...)
# Table/TableStyleInfo          -> (imported for potential use elsewhere;
#                                 this script currently uses the simpler
#                                 ws.auto_filter for filterable columns)
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.formatting.rule import IconSetRule, ColorScaleRule
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.table import Table, TableStyleInfo

BASE = Path(__file__).parent
store = json.load(open(BASE / "structured_store.json", encoding="utf-8"))
grouped = json.load(open(BASE / "grouped_backlog.json", encoding="utf-8"))
risk = json.load(open(BASE / "risk_report.json", encoding="utf-8"))
regression = json.load(open(BASE / "regression_recommendations.json", encoding="utf-8"))
readiness = json.load(open(BASE / "deployment_readiness.json", encoding="utf-8"))

REGRESSION_FILL = {"High": "FFC7CE", "Medium": "FFEB9C", "Low": "C6EFCE"}
REGRESSION_FONT = {"High": "9C0006", "Medium": "9C6500", "Low": "006100"}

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


def style_header(ws, row=1):
    """Apply the standard dark-blue/bold/white-text header styling to
    every cell in the given row of a worksheet. Used at the top of every
    sheet in this workbook so they all look consistent."""
    for cell in ws[row]:
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = BORDER


def autofit(ws, widths):
    """Set a fixed width for each column in order (openpyxl has no
    built-in 'autofit to content' like Excel's double-click-the-border
    trick, so we just hand-pick sensible widths per sheet instead)."""
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w


wb = Workbook()

# ---------------------------------------------------------------------
# Sheet 1: Summary
# ---------------------------------------------------------------------
ws = wb.active
ws.title = "Summary"
ws["A1"] = "DeliverAI 360 - Sprint 1 Summary"
ws["A1"].font = Font(name=FONT_NAME, bold=True, size=16, color="1F4E78")
ws["A2"] = f"Project: {store['project_key']}  |  Sprint: {store['sprint']}"
ws["A2"].font = Font(name=FONT_NAME, italic=True, size=10, color="595959")

labels = [
    ("Total Stories", "=COUNTA(Backlog!A2:A101)"),
    ("Total Story Points", "=SUM(Backlog!F2:F101)"),
    ("Done", '=COUNTIF(Backlog!E2:E101,"Done")'),
    ("In Progress", '=COUNTIF(Backlog!E2:E101,"In Progress")'),
    ("In Review", '=COUNTIF(Backlog!E2:E101,"In Review")'),
    ("Blocked", '=COUNTIF(Backlog!E2:E101,"Blocked")'),
    ("To Do", '=COUNTIF(Backlog!E2:E101,"To Do")'),
    ("Cascading Blockers (blocking other work)", risk["summary"]["cascading_blocker_count"]),
    ("Stories With Unmet Dependencies", risk["summary"]["unmet_dependency_count"]),
    ("Cross-Module Dependencies", risk["summary"]["cross_module_dependency_count"]),
    ("Highest Risk Score", risk["summary"]["top_risk_score"]),
    ("Deployment Readiness Score", f"{readiness['readiness_score']}/100"),
    ("Deployment Verdict", readiness["verdict"]),
]
ws.append([])
ws.append(["Metric", "Value"])
style_header(ws, row=4)
for label, val in labels:
    ws.append([label, val])
for r in range(5, 5 + len(labels)):
    ws.cell(r, 1).font = Font(name=FONT_NAME)
    ws.cell(r, 2).font = Font(name=FONT_NAME, bold=True)
autofit(ws, [42, 16])

# ---------------------------------------------------------------------
# Sheet 2: Backlog (all 100 stories)
# ---------------------------------------------------------------------
ws = wb.create_sheet("Backlog")
headers = ["Jira Key", "Title", "Module", "Priority", "Status",
           "Story Points", "Assignee", "Depends On", "Link"]
ws.append(headers)
style_header(ws)

for s in store["stories"]:
    row = [
        s["jira_key"], s["title"], s["module"], s["priority"], s["status"],
        s["story_points"], s["csv_assignee_hint"] or "Unassigned",
        ", ".join(s["dependencies"]) or "-", s["web_url"],
    ]
    ws.append(row)

for r in range(2, 2 + len(store["stories"])):
    status = ws.cell(r, 5).value
    priority = ws.cell(r, 4).value
    ws.cell(r, 5).fill = PatternFill("solid", start_color=STATUS_FILL.get(status, "FFFFFF"))
    ws.cell(r, 5).font = Font(name=FONT_NAME, color=STATUS_FONT.get(status, "000000"), bold=True)
    ws.cell(r, 4).fill = PatternFill("solid", start_color=PRIORITY_FILL.get(priority, "FFFFFF"))
    ws.cell(r, 4).font = Font(name=FONT_NAME, color="FFFFFF", bold=True)
    link_cell = ws.cell(r, 9)
    link_cell.hyperlink = link_cell.value
    link_cell.value = "Open in Jira"
    link_cell.font = Font(name=FONT_NAME, color="0563C1", underline="single")
    for c in range(1, 9):
        ws.cell(r, c).font = Font(name=FONT_NAME)
        ws.cell(r, c).border = BORDER

ws.auto_filter.ref = f"A1:I{1 + len(store['stories'])}"
ws.freeze_panes = "A2"
autofit(ws, [12, 42, 18, 11, 13, 12, 14, 22, 14])

# ---------------------------------------------------------------------
# Sheet 3: By Module (live formulas against Backlog)
# ---------------------------------------------------------------------
ws = wb.create_sheet("By Module")
ws.append(["Module", "Story Count", "Total Points", "Blocked Count", "% Blocked"])
style_header(ws)
modules = list(grouped["by_module"].keys())
for i, module in enumerate(modules):
    r = i + 2
    ws.append([
        module,
        f'=COUNTIF(Backlog!C:C,A{r})',
        f'=SUMIF(Backlog!C:C,A{r},Backlog!F:F)',
        f'=COUNTIFS(Backlog!C:C,A{r},Backlog!E:E,"Blocked")',
        f'=D{r}/B{r}',
    ])
for r in range(2, 2 + len(modules)):
    ws.cell(r, 5).number_format = "0%"
    for c in range(1, 6):
        ws.cell(r, c).font = Font(name=FONT_NAME)
        ws.cell(r, c).border = BORDER
ws.conditional_formatting.add(
    f"E2:E{1+len(modules)}",
    ColorScaleRule(start_type="min", start_color="C6EFCE",
                    end_type="max", end_color="FFC7CE"))
autofit(ws, [24, 13, 13, 15, 11])

# ---------------------------------------------------------------------
# Sheet 4: By Priority (live formulas against Backlog)
# ---------------------------------------------------------------------
ws = wb.create_sheet("By Priority")
ws.append(["Priority", "Story Count", "Total Points", "Blocked Count"])
style_header(ws)
priorities = list(grouped["by_priority"].keys())
for i, p in enumerate(priorities):
    r = i + 2
    ws.append([
        p,
        f'=COUNTIF(Backlog!D:D,A{r})',
        f'=SUMIF(Backlog!D:D,A{r},Backlog!F:F)',
        f'=COUNTIFS(Backlog!D:D,A{r},Backlog!E:E,"Blocked")',
    ])
for r in range(2, 2 + len(priorities)):
    p = ws.cell(r, 1).value
    ws.cell(r, 1).fill = PatternFill("solid", start_color=PRIORITY_FILL.get(p, "FFFFFF"))
    ws.cell(r, 1).font = Font(name=FONT_NAME, color="FFFFFF", bold=True)
    for c in range(2, 5):
        ws.cell(r, c).font = Font(name=FONT_NAME)
        ws.cell(r, c).border = BORDER
autofit(ws, [14, 13, 13, 15])

# ---------------------------------------------------------------------
# Sheet 5: Risk (from Risk & Dependency Detection engine)
# ---------------------------------------------------------------------
ws = wb.create_sheet("Risk")
ws["A1"] = "Risk scores are computed by risk_dependency_engine.py (not a spreadsheet formula) - see that script for the scoring logic."
ws["A1"].font = Font(name=FONT_NAME, italic=True, size=9, color="808080")
headers = ["Rank", "Jira Key", "Title", "Module", "Status", "Risk Score", "Depends On", "Blocks", "Link"]
ws.append([])
ws.append(headers)
style_header(ws, row=3)

for i, s in enumerate(risk["risk_scored_stories"][:25], start=1):
    ws.append([
        i, s["jira_key"], s["title"], s["module"], s["status"], s["risk_score"],
        ", ".join(s["depends_on"]) or "-", ", ".join(s["blocks"]) or "-", s["web_url"],
    ])

last_row = 3 + len(risk["risk_scored_stories"][:25])
for r in range(4, last_row + 1):
    status = ws.cell(r, 5).value
    ws.cell(r, 5).fill = PatternFill("solid", start_color=STATUS_FILL.get(status, "FFFFFF"))
    ws.cell(r, 5).font = Font(name=FONT_NAME, color=STATUS_FONT.get(status, "000000"), bold=True)
    link_cell = ws.cell(r, 9)
    link_cell.hyperlink = link_cell.value
    link_cell.value = "Open in Jira"
    link_cell.font = Font(name=FONT_NAME, color="0563C1", underline="single")
    for c in range(1, 9):
        ws.cell(r, c).font = Font(name=FONT_NAME)
        ws.cell(r, c).border = BORDER

ws.conditional_formatting.add(
    f"F4:F{last_row}",
    IconSetRule(icon_style="3TrafficLights1", type="percent", values=[0, 33, 67], reverse=True))
ws.auto_filter.ref = f"A3:I{last_row}"
ws.freeze_panes = "A4"
autofit(ws, [7, 12, 42, 18, 13, 12, 22, 22, 14])


# ---------------------------------------------------------------------
# Sheet 6: Regression Plan (from Regression Recommendation Engine)
# ---------------------------------------------------------------------
ws = wb.create_sheet("Regression Plan")
ws["A1"] = "Suggested regression test order - see regression_recommendation_engine.py for the scoring logic."
ws["A1"].font = Font(name=FONT_NAME, italic=True, size=9, color="808080")
headers = ["Rank", "Module", "Priority", "Score", "Changed Stories", "Impacted Modules", "Reasoning"]
ws.append([])
ws.append(headers)
style_header(ws, row=3)

for i, module in enumerate(regression["priority_test_order"], start=1):
    info = regression["modules"][module]
    ws.append([
        i, module, info["regression_priority"], info["score"], info["changed_story_count"],
        ", ".join(info["impacted_modules"]) or "-", info["reasoning"],
    ])

last_row = 3 + len(regression["priority_test_order"])
for r in range(4, last_row + 1):
    p = ws.cell(r, 3).value
    ws.cell(r, 3).fill = PatternFill("solid", start_color=REGRESSION_FILL.get(p, "FFFFFF"))
    ws.cell(r, 3).font = Font(name=FONT_NAME, color=REGRESSION_FONT.get(p, "000000"), bold=True)
    for c in [1, 2, 4, 5, 6, 7]:
        ws.cell(r, c).font = Font(name=FONT_NAME)
        ws.cell(r, c).alignment = Alignment(wrap_text=True, vertical="top") if c == 7 else Alignment(vertical="top")
    for c in range(1, 8):
        ws.cell(r, c).border = BORDER

ws.auto_filter.ref = f"A3:G{last_row}"
ws.freeze_panes = "A4"
autofit(ws, [7, 22, 11, 9, 16, 30, 60])

# ---------------------------------------------------------------------
# Sheet 7: Deployment Readiness (from Deployment Readiness Scoring engine)
# ---------------------------------------------------------------------
ws = wb.create_sheet("Deployment Readiness")
ws["A1"] = f"Overall Readiness: {readiness['readiness_score']}/100 - {readiness['verdict']}"
ws["A1"].font = Font(name=FONT_NAME, bold=True, size=15, color="1F4E78")
ws["A2"] = readiness["reasoning"]
ws["A2"].font = Font(name=FONT_NAME, size=10, color="595959")
ws["A2"].alignment = Alignment(wrap_text=True)
ws.merge_cells("A2:F2")
ws.row_dimensions[2].height = 45

ws["A4"] = "Score Breakdown (100 - deductions)"
ws["A4"].font = Font(name=FONT_NAME, bold=True, size=12)
ws.append([])
ws.append(["Factor", "Points Deducted"])
style_header(ws, row=6)
for factor, val in readiness["score_breakdown"]["deductions"].items():
    ws.append([factor.replace("_", " ").title(), val])
ws.append(["Final Score", readiness["score_breakdown"]["final_score"]])
for r in range(7, 7 + len(readiness["score_breakdown"]["deductions"]) + 1):
    ws.cell(r, 1).font = Font(name=FONT_NAME)
    ws.cell(r, 2).font = Font(name=FONT_NAME, bold=True)

start_module_row = 7 + len(readiness["score_breakdown"]["deductions"]) + 3
ws.cell(start_module_row, 1, "Per-Module Readiness").font = Font(name=FONT_NAME, bold=True, size=12)
header_row = start_module_row + 1
mod_headers = ["Module", "Score", "Verdict", "Blocked", "Cascading Blockers", "Critical At Risk", "Regression Priority"]
for c, h in enumerate(mod_headers, start=1):
    ws.cell(header_row, c, h)
style_header(ws, row=header_row)

r = header_row + 1
for module, info in readiness["modules"].items():
    ws.cell(r, 1, module)
    ws.cell(r, 2, info["score"])
    ws.cell(r, 3, info["verdict"])
    ws.cell(r, 4, f"{info['blocked_count']}/{info['story_count']}")
    ws.cell(r, 5, info["cascading_blockers_in_module"])
    ws.cell(r, 6, info["critical_priority_at_risk"])
    ws.cell(r, 7, info["regression_priority"])
    verdict_color = {"Ready": "C6EFCE", "Ready with Caution": "FFEB9C", "Not Ready": "FFC7CE"}
    ws.cell(r, 3).fill = PatternFill("solid", start_color=verdict_color.get(info["verdict"], "FFFFFF"))
    for c in range(1, 8):
        ws.cell(r, c).font = Font(name=FONT_NAME)
        ws.cell(r, c).border = BORDER
    r += 1
last_module_row = r - 1

checklist_row = last_module_row + 3
ws.cell(checklist_row, 1, "Must Fix Before Deploy").font = Font(name=FONT_NAME, bold=True, size=12)
r = checklist_row + 1
ws.cell(r, 1, "Priority"); ws.cell(r, 2, "Action")
style_header(ws, row=r)
r += 1
for item in readiness["must_fix_before_deploy"]:
    ws.cell(r, 1, item["priority"])
    ws.cell(r, 2, item["action"])
    ws.cell(r, 1).font = Font(name=FONT_NAME)
    ws.cell(r, 2).font = Font(name=FONT_NAME)
    ws.cell(r, 2).alignment = Alignment(wrap_text=True)
    r += 1

autofit(ws, [24, 10, 16, 10, 18, 14, 18])

wb.save(BASE / "DeliverAI360_Sample_Report.xlsx")
print("Wrote DeliverAI360_Sample_Report.xlsx")
