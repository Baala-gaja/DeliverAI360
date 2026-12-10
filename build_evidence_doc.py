"""
build_evidence_doc.py

One-off script to compile dashboard screenshots into a single Word
document as backup Output Artifacts evidence for the hackathon
submission (per DEFINITION_OF_DONE.md - "Output artifacts ... Take
screenshots of the dashboard as backup evidence").

Not part of the main pipeline - run manually whenever new screenshots
need to be compiled.
"""
from docx import Document
from docx.shared import Inches, Pt
from docx.enum.text import WD_ALIGN_PARAGRAPH

IMG_DIR = r"c:\Users\Gaja\AppData\Roaming\Code\User\globalStorage\github.copilot-chat\copilot-cli-images"

# (filename, display title, short description)
IMAGES = [
    (
        "1784130789521-95z96i52.png",
        "1. Sprint Dashboard - Overview & Summary",
        "Main dashboard view: sprint header, Overall Progress bar, "
        "AI-generated Sprint Summary, and Must Fix Before Deploy count.",
    ),
    (
        "1784130789522-lobfjmtu.png",
        "2. Deployment Readiness Score & Priority Breakdown",
        "Deployment Readiness Score (43/100, Not Ready) with points-deducted "
        "breakdown and Recommended Actions, alongside the High/Medium/Low "
        "priority breakdown by status.",
    ),
    (
        "1784130789522-n6acc2oc.png",
        "3. Epic Status Breakdown Chart",
        "Per-epic story counts by status (To Do, In Progress, Blocked, Done) "
        "across all modules for the sprint.",
    ),
    (
        "1784130789522-fye8fvg0.png",
        "4. Bugs & Subtasks / Regression Test Order",
        "Bug and subtask counts by status/type, and the Regression Test "
        "Order module with module/priority breakdown.",
    ),
    (
        "1784130789522-3drwl1va.png",
        "5. Epic Health Snapshot & Formulas Methodology",
        "Per-epic readiness scores and verdicts (Not Ready / Ready with "
        "Caution / Ready) across every module, with link to the Formulas "
        "& Methodology page.",
    ),
    (
        "1784130789522-gmrm0prg.png",
        "6. Full Backlog - Ticket Details",
        "Full Backlog view showing individual ticket-level detail: key, "
        "title, module, priority, status, and points.",
    ),
]


def build():
    doc = Document()

    title = doc.add_heading("DeliverAI 360 - Dashboard Output Artifacts (Screenshot Evidence)", level=0)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER

    intro = doc.add_paragraph(
        "This document contains screenshots of the DeliverAI 360 Sprint "
        "Dashboard as backup evidence for the hackathon submission's "
        "Output Artifacts requirement, in case a judge is unable to run "
        "the live demo."
    )
    intro.italic = True

    for filename, heading_text, description in IMAGES:
        doc.add_heading(heading_text, level=1)
        doc.add_paragraph(description)
        doc.add_picture(f"{IMG_DIR}\\{filename}", width=Inches(6.3))
        doc.add_paragraph()  # spacing

    out_path = r"C:\Users\Gaja\DeliverAI360\DeliverAI360_Dashboard_Screenshots.docx"
    doc.save(out_path)
    print(f"Saved: {out_path}")


if __name__ == "__main__":
    build()
