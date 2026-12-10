"""
llm_summary_engine.py

LLM API Summary Generation - third module of the AI/Logic Layer in the
DeliverAI 360 architecture (follows Grouping Engine and Risk &
Dependency Detection).

Turns the structured outputs of the earlier stages -
  - grouped_backlog.json  (Grouping Engine: by-module / by-priority rollups)
  - risk_report.json      (Risk & Dependency Detection: blockers, unmet
                            dependencies, risk scores)
into natural-language text a Scrum Master / Release Manager can read in
seconds: one executive sprint summary, one short summary per module,
and one risk narrative - by calling an LLM through its API.

This calls the real Anthropic Messages API, so it needs:
  1. ANTHROPIC_API_KEY added to config.py (not committed here - keep
     secrets out of source control, same pattern as JIRA_API_TOKEN).
  2. Outbound network access to api.anthropic.com. This sandbox's
     network policy blocks most external hosts the same way it blocks
     *.atlassian.net, so this script could not be executed here - see
     the NOTE at the bottom of this file for how sprint_summary.json in
     this folder was actually produced instead.

Requirements:
    pip install anthropic

Run with:
    python llm_summary_engine.py
"""

# --- Standard library imports --------------------------------------------
# json          -> read the two input JSON files / write sprint_summary.json
# pathlib.Path  -> friendlier file-path handling
import json
from pathlib import Path

# The "anthropic" package is the official Python client for Claude's API.
# It's optional at import time (wrapped in try/except) so the rest of
# this script can still be read/imported even if it isn't installed -
# call_llm() will raise a clear error only if you actually try to run it.
try:
    import anthropic
except ImportError:
    anthropic = None

try:
    from config import ANTHROPIC_API_KEY
except ImportError:
    ANTHROPIC_API_KEY = None

BASE = Path(__file__).parent
GROUPED_FILE = BASE / "grouped_backlog.json"
RISK_FILE = BASE / "risk_report.json"
OUT_FILE = BASE / "sprint_summary.json"

MODEL = "claude-sonnet-5"

PROMPT_TEMPLATE = """You are the summarization module of an AI Scrum Master \
pipeline. You are given two JSON documents: a grouped sprint backlog \
(by module and by priority) and a risk/dependency report. Write:

1. "sprint_summary": a 3-5 sentence executive summary of the sprint's \
overall health (progress, points, biggest risks).
2. "module_summaries": one 1-2 sentence summary per module, focused on \
what's done vs. at risk in that module.
3. "risk_summary": a short narrative synthesizing the cascading \
blockers, unmet dependencies, and cross-module dependency risk into \
plain language a manager can act on.
4. "recommendations": 3-5 short, concrete suggested actions ranked by \
impact.

Respond ONLY with a JSON object with exactly those four keys.

GROUPED BACKLOG:
{grouped}

RISK REPORT:
{risk}
"""

# Same idea as PROMPT_TEMPLATE above, but used per-sprint by
# call_llm_for_sprint()/generate_ai_narrative() below: it also feeds the
# LLM the regression recommendations and deployment readiness numbers
# (PROMPT_TEMPLATE predates the multi-sprint dashboard and only ever
# saw grouped+risk), and it names the specific sprint so the summary
# talks about "this sprint" correctly instead of assuming there's only
# one in the whole project.
SPRINT_PROMPT_TEMPLATE = """You are the summarization module of an AI Scrum \
Master pipeline. You are given four JSON documents for ONE sprint \
("{sprint_label}"): a grouped backlog (by module and by priority), a \
risk/dependency report, a regression-recommendation report, and a \
deployment-readiness report. Write:

1. "sprint_summary": a 3-5 sentence executive summary of this sprint's \
overall health (progress, points, biggest risks, readiness verdict).
2. "module_summaries": an object with one 1-2 sentence summary per \
module name (use the exact module names from the grouped backlog), \
focused on what's done vs. at risk in that module.
3. "risk_summary": a short narrative synthesizing the cascading \
blockers, unmet dependencies, and cross-module dependency risk into \
plain language a manager can act on.
4. "recommendations": a list of 3-5 short, concrete suggested actions \
ranked by impact.

Respond ONLY with a raw JSON object with exactly those four keys (no \
markdown code fences, no extra commentary before or after it).

GROUPED BACKLOG:
{grouped}

RISK REPORT:
{risk}

REGRESSION RECOMMENDATIONS:
{regression}

DEPLOYMENT READINESS:
{readiness}
"""


def call_llm(grouped, risk):
    """Send the grouped backlog + risk report to Claude and get back the
    four-part summary described in PROMPT_TEMPLATE above, already
    parsed from JSON text into a Python dict."""
    if anthropic is None or not ANTHROPIC_API_KEY:
        raise RuntimeError(
            "anthropic package or ANTHROPIC_API_KEY not available - "
            "see NOTE at the bottom of this file."
        )
    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
    prompt = PROMPT_TEMPLATE.format(
        grouped=json.dumps(grouped, indent=2),
        risk=json.dumps(risk, indent=2),
    )
    response = client.messages.create(
        model=MODEL,
        max_tokens=2000,
        messages=[{"role": "user", "content": prompt}],
    )
    return json.loads(response.content[0].text)


def _pct(n, total):
    return round(100 * n / total) if total else 0


def generate_narrative(grouped, risk, regression, readiness, sprint_label):
    """Deterministic, rule-based stand-in for call_llm() above.

    The original sprint_summary.json was written by hand, once, to
    describe only the original 100-story "SCRUM Sprint 1" dataset - so
    every other sprint bucket (Release-July2026, Sprint 21, Sprint 22,
    All Sprints, ...) had no summary/risk-narrative/recommendations at
    all in the dashboard. This function builds the same four-part shape
    (sprint_summary / module_summaries / risk_summary / recommendations)
    straight from the already-computed grouped/risk/regression/readiness
    numbers for ANY sprint slice, with no network or LLM API call needed
    - so it's guaranteed to always match the numbers shown elsewhere on
    that sprint's dashboard panel (unlike a static, hand-written blurb
    that can drift out of sync as the underlying data changes).

    Swap this out for a real call_llm(grouped, risk) call (see PROMPT_TEMPLATE
    above) if you have network access + an ANTHROPIC_API_KEY and want
    genuinely LLM-authored prose instead.
    """
    rollups = grouped["rollups"]
    total = rollups["total_stories"]
    points = rollups["total_points"]
    status_counts = rollups["status_breakdown"]
    modules = grouped["by_module"]

    if total == 0:
        return {
            "sprint_summary": f"{sprint_label} has no stories yet.",
            "sprint_summary_bullets": [f"{sprint_label} has no stories yet."],
            "module_summaries": {},
            "risk_summary": "No stories, so no dependency risk to report.",
            "recommendations": [],
        }

    done = status_counts.get("Done", 0)
    in_review = status_counts.get("In Review", 0)
    blocked = status_counts.get("Blocked", 0)
    cascading = risk["cascading_blockers"]
    unmet = risk["summary"]["unmet_dependency_count"]
    cross_module = risk["summary"]["cross_module_dependency_count"]
    self_ref = risk["summary"].get("self_referential_dependency_count", 0)

    at_risk_modules = sorted(
        ((m, v) for m, v in modules.items() if v["blocked_count"] > 0),
        key=lambda kv: -(kv[1]["blocked_count"] / kv[1]["story_count"]),
    )[:2]

    # ---- 1. sprint_summary ----
    parts = [
        f"{sprint_label} carries {total} stor{'y' if total == 1 else 'ies'} worth {points} points "
        f"across {len(modules)} module{'s' if len(modules) != 1 else ''}, with {done} Done and "
        f"{in_review} In Review ({_pct(done + in_review, total)}% of the work at or past review)."
    ]
    if blocked:
        parts.append(f"{blocked} stor{'y is' if blocked == 1 else 'ies are'} currently Blocked "
                      f"({_pct(blocked, total)}% of the sprint).")
    if cascading:
        top = cascading[0]
        parts.append(
            f"{len(cascading)} of those Blocked stories are actively holding up other work; "
            f"{top['jira_key']} ({top['module']}) is the single biggest lever, gating "
            f"{top['blocks_count']} other stor{'y' if top['blocks_count'] == 1 else 'ies'}."
        )
    if unmet:
        parts.append(f"{unmet} stor{'y' if unmet == 1 else 'ies'} not yet Done still depend on "
                      f"something that isn't finished, so their status may be optimistic.")
    if at_risk_modules:
        names = ", ".join(m for m, _ in at_risk_modules)
        parts.append(f"{names} {'is' if len(at_risk_modules) == 1 else 'are'} under the most pressure "
                      f"right now by blocked ratio.")
    sprint_summary_text = " ".join(parts)
    # Same content as sprint_summary_text above, but kept as a list of
    # individual sentences too - so the dashboard can render this as a
    # bullet list instead of one dense paragraph, which reads faster for
    # a Scrum Master skimming between sprints.
    sprint_summary_bullets = parts

    # ---- 2. module_summaries ----
    module_summaries = {}
    for m, v in modules.items():
        bits = [f"{v['story_count']} stor{'y' if v['story_count'] == 1 else 'ies'}, {v['total_points']} points"]
        if v["blocked_count"]:
            ratio = _pct(v["blocked_count"], v["story_count"])
            bits.append(f"{v['blocked_count']} Blocked ({ratio}%)")
        else:
            bits.append("zero Blocked")
        m_cascading = [b for b in cascading if b["module"] == m]
        if m_cascading:
            worst = max(m_cascading, key=lambda b: b["blocks_count"])
            bits.append(f"includes {worst['jira_key']}, which alone blocks {worst['blocks_count']} other stor"
                        f"{'y' if worst['blocks_count'] == 1 else 'ies'}")
        reg_priority = regression["modules"].get(m, {}).get("regression_priority")
        if reg_priority == "High":
            bits.append("High regression-test priority this sprint")
        module_summaries[m] = ", ".join(bits) + "."

    # ---- 3. risk_summary ----
    risk_parts = []
    if cascading:
        keys = ", ".join(b["jira_key"] for b in cascading[:5])
        risk_parts.append(
            f"{len(cascading)} Blocked stor{'y is' if len(cascading) == 1 else 'ies are'} cascading "
            f"blocker{'s' if len(cascading) != 1 else ''} ({keys}) - other stories can't truly be "
            f"considered on-track until these clear."
        )
    else:
        risk_parts.append("No Blocked story is currently gating other work in this sprint.")
    if unmet:
        risk_parts.append(f"Separately, {unmet} stor{'y' if unmet == 1 else 'ies'} marked as in-progress "
                           f"actually depend on something that isn't Done yet, worth a spot-check before "
                           f"sprint review.")
    if cross_module:
        risk_parts.append(f"With {cross_module} dependenc{'y' if cross_module == 1 else 'ies'} crossing "
                           f"module boundaries, some of this work will need cross-team coordination rather "
                           f"than a single owner acting alone.")
    if self_ref:
        risk_parts.append(f"{self_ref} stor{'y lists' if self_ref == 1 else 'ies list'} itself as its own "
                           f"dependency - a data-quality artifact from the source data, not a real circular "
                           f"dependency, but worth cleaning up in Jira.")
    risk_summary_text = " ".join(risk_parts)

    # ---- 4. recommendations ----
    recs = []
    for b in cascading[:2]:
        recs.append(f"Prioritize unblocking {b['jira_key']} ({b['module']}) - it gates "
                     f"{b['blocks_count']} other stor{'y' if b['blocks_count'] == 1 else 'ies'}.")
    if at_risk_modules:
        names = " and ".join(m for m, _ in at_risk_modules)
        recs.append(f"Give {names} extra attention this week - highest blocked ratio in the sprint.")
    if unmet:
        recs.append(f"Spot-check the {unmet} stor{'y' if unmet == 1 else 'ies'} with unmet dependencies "
                     f"before sprint review.")
    high_regression = [m for m in regression["priority_test_order"]
                        if regression["modules"][m]["regression_priority"] == "High"]
    if high_regression:
        recs.append(f"Run regression testing on: {', '.join(high_regression)} before release.")
    if self_ref:
        recs.append("Clean up the self-referential dependency link(s) in Jira so they stop appearing "
                     "as false circular-dependency risks in future runs.")
    if not recs:
        recs.append("No outstanding risk factors detected - this sprint is tracking cleanly.")

    return {
        "sprint_summary": sprint_summary_text,
        "sprint_summary_bullets": sprint_summary_bullets,
        "module_summaries": module_summaries,
        "risk_summary": risk_summary_text,
        "recommendations": recs[:5],
    }


def _extract_json(text):
    """Claude sometimes wraps its JSON answer in a ```json ... ``` fence
    even when explicitly asked not to - strip that off if present before
    parsing, so call_llm_for_sprint() doesn't fail on an otherwise-good
    response just because of formatting."""
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.startswith("json"):
            text = text[4:]
    return json.loads(text.strip())


def call_llm_for_sprint(grouped, risk, regression, readiness, sprint_label):
    """Call the real Anthropic API for ONE sprint's slice of data, asking
    for the same four-part shape generate_narrative() produces below, but
    with genuinely AI-authored prose instead of rule-based text.

    Raises on ANY failure (package/key missing, network error, bad JSON,
    missing keys) - by design. Callers should not call this directly;
    use generate_ai_narrative() below, which catches every failure mode
    here and falls back to generate_narrative() automatically.
    """
    if anthropic is None or not ANTHROPIC_API_KEY:
        raise RuntimeError("anthropic package or ANTHROPIC_API_KEY not available")
    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
    prompt = SPRINT_PROMPT_TEMPLATE.format(
        sprint_label=sprint_label,
        grouped=json.dumps(grouped, indent=2),
        risk=json.dumps(risk, indent=2),
        regression=json.dumps(regression, indent=2),
        readiness=json.dumps(readiness, indent=2),
    )
    response = client.messages.create(
        model=MODEL,
        max_tokens=2000,
        messages=[{"role": "user", "content": prompt}],
    )
    result = _extract_json(response.content[0].text)
    required_keys = {"sprint_summary", "module_summaries", "risk_summary", "recommendations"}
    missing = required_keys - result.keys()
    if missing:
        raise ValueError(f"LLM response is missing required key(s): {missing}")
    if not isinstance(result["module_summaries"], dict) or not isinstance(result["recommendations"], list):
        raise ValueError("LLM response has the wrong shape for module_summaries/recommendations")
    return result


def generate_ai_narrative(grouped, risk, regression, readiness, sprint_label):
    """Single entry point build_dashboard.py calls for every sprint slice.

    Tries the real Claude API first (call_llm_for_sprint() above) - this
    needs ANTHROPIC_API_KEY set in config.py plus network access to
    api.anthropic.com (e.g. a work VDI that allows it, unlike a personal
    laptop with no key configured, or this project's own dev sandbox
    which blocks *.anthropic.net-style hosts the same way it blocks
    *.atlassian.net - see fetch_jira_data.py's NOTE). If that's
    unavailable for ANY reason - no key, package not installed, no
    network, API error, malformed response - it automatically falls back
    to generate_narrative()'s deterministic, rule-based text instead.

    This means the exact same code, run unmodified, gives you genuinely
    AI-written summaries wherever a key + network are available, and
    still-always-correct rule-based summaries everywhere else - the
    dashboard's summary/risk/recommendations panels are never blank and
    the build never crashes either way. Returns (narrative_dict, source)
    where source is "ai", "rule-based", or "none" (empty sprint) - the
    dashboard uses this to label which one produced the text you're
    reading, so nobody mistakes rule-based text for an LLM's words or
    vice versa.
    """
    if grouped["rollups"]["total_stories"] == 0:
        return generate_narrative(grouped, risk, regression, readiness, sprint_label), "none"

    try:
        result = call_llm_for_sprint(grouped, risk, regression, readiness, sprint_label)
        return result, "ai"
    except Exception as exc:
        print(f"  NOTE: '{sprint_label}' summary falling back to rule-based text "
              f"(AI generation unavailable: {exc}).")
        return generate_narrative(grouped, risk, regression, readiness, sprint_label), "rule-based"


def main():
    # 1. Load the two inputs this stage needs.
    grouped = json.load(open(GROUPED_FILE, encoding="utf-8"))
    risk = json.load(open(RISK_FILE, encoding="utf-8"))

    # 2. Ask Claude to write the four-part natural-language summary.
    summary = call_llm(grouped, risk)
    # 3. Stamp on a bit of metadata (which project/sprint/model this came
    #    from) so downstream files like the dashboard can label it correctly.
    summary["project_key"] = grouped["project_key"]
    summary["sprint"] = grouped["sprint"]
    summary["model"] = MODEL

    with open(OUT_FILE, "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2)

    print(f"Wrote LLM-generated summary to {OUT_FILE}")


if __name__ == "__main__":
    main()

# ---------------------------------------------------------------------
# NOTE on how sprint_summary.json in this folder was actually produced:
#
# This sandbox's network policy blocks outbound calls to api.anthropic.com
# (same restriction that blocks *.atlassian.net - see fetch_jira_data.py's
# NOTE for the same issue). Since Claude is itself the LLM this module
# calls, the summary was generated directly - reading grouped_backlog.json
# and risk_report.json and writing the exact same JSON shape this script
# would produce, using the PROMPT_TEMPLATE above as the basis for what
# to write. Run this script from an environment with network access and
# a real ANTHROPIC_API_KEY to regenerate it via the actual API call.
# ---------------------------------------------------------------------
