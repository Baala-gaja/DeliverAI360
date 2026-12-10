"""
ai_assistant_engine.py

The AI Scrum Master Assistant - the "AI Assistant" box in the DeliverAI
360 architecture diagram, sitting on top of everything the pipeline
already computes (structured_store.json, and the same grouping/risk/
regression/readiness engines build_dashboard.py uses).

This is deliberately NOT a second data pipeline. It reuses the exact
same engine functions the dashboard is built from, so an answer this
module gives ("why isn't Sprint 4 ready?") can never disagree with what
the dashboard shows for Sprint 4 - both are reading the same numbers.

Two public entry points, used by assistant_server.py:

  ask_question(question, sprint_name)
      Free-text Q&A. Covers "Sprint Q&A", "Story Summary" (auto-detected
      via a Jira-key pattern like SCRUM-123 in the question), "Ask
      Anything", "Daily Focus / What should I focus on today", "Release
      Recommendation / Decision Advisor", and "Client Questions" - all
      of these are really the same capability (stuff the relevant
      already-computed JSON into a prompt and ask Claude), just
      different question text. One function, many quick-action buttons.

  draft_email(sprint_name, extra_instructions)
      Drafts a status-update email (subject + body). Returns a DRAFT
      only - nothing in this module ever sends anything. The human
      reviews it in the UI and sends it themselves from their own email
      client, same principle as every other "AI drafts, human decides"
      pattern in this project.

Both try the real Claude API first and fall back to a deterministic,
non-LLM answer if no key/network is available - same "never blank,
never crash, always label the source" philosophy as
llm_summary_engine.py's generate_ai_narrative().

Requirements:
    pip install anthropic flask

Needs ANTHROPIC_API_KEY set in config.py (see that file's comment for
where to get one) plus outbound network access to api.anthropic.com.
"""

import json
import re
from pathlib import Path

try:
    import anthropic
except ImportError:
    anthropic = None

try:
    from config import ANTHROPIC_API_KEY
except ImportError:
    ANTHROPIC_API_KEY = None

from grouping_engine import compute_grouped_backlog
from risk_dependency_engine import compute_risk_report
from regression_recommendation_engine import compute_regression
from deployment_readiness_engine import compute_readiness

BASE = Path(__file__).parent
MODEL = "claude-sonnet-5"

JIRA_KEY_RE = re.compile(r"\b([A-Z][A-Z0-9]+-\d+)\b")

SYSTEM_PROMPT = """You are the AI Scrum Master Assistant inside DeliverAI 360, \
a Jira-connected sprint intelligence tool. You help a human Scrum Master \
understand sprint health, blockers, dependencies, and what to do next - \
the same way a sharp, experienced Scrum Master would answer a teammate's \
question in Slack: direct, specific, a few sentences to a short list, no \
padding.

You will be given a JSON snapshot of ONE sprint (and sometimes one \
specific story within it) - stories, their status/priority/module/\
dependencies, cascading blockers, unmet dependencies, the deployment \
readiness score and its reasoning, regression-test priorities, and a \
must-fix-before-deploy checklist. This JSON is ALWAYS the source of \
truth - never invent a story key, status, number, or person that isn't \
in it. If the data doesn't answer the question, say so plainly instead \
of guessing.

Always cite specific Jira keys, module names, and numbers when they're \
relevant to the answer - "2 stories are blocked (SCRUM-88, SCRUM-91)" \
is useful, "some stories are blocked" is not. Keep answers tight: a \
Scrum Master reading this on their phone before stand-up should get the \
point in under 10 seconds.

This is a multi-turn conversation - earlier questions and your own \
earlier answers may be included above the latest message. Use them for \
context (e.g. "the second one" refers back to something you both just \
discussed), but always ground factual claims in the freshest JSON \
snapshot attached to the LATEST message, since that's the most current \
data.

After your answer, on its own new line, add exactly one line in this \
exact format (used by the UI to render clickable follow-up chips - it \
is never shown to the user as raw text):
FOLLOWUPS: <question 1> | <question 2> | <question 3>
Make these three short, natural follow-up questions a Scrum Master would \
plausibly ask next, grounded in the same data - not generic ("tell me \
more") and not repeats of the question just asked.
"""

EMAIL_SYSTEM_PROMPT = """You are the AI Scrum Master Assistant inside \
DeliverAI 360. Draft a professional sprint status-update email from the \
JSON snapshot you're given. Write it the way an experienced Scrum Master \
would: factual, calm, no hype, no apology, cites concrete numbers and \
blockers where relevant, ends with a clear statement of whether the \
sprint is on track. This is a DRAFT the Scrum Master will review and \
edit before sending themselves - never write as if it has already been \
sent, and never invent a sign-off name if none is given.

Respond ONLY with a raw JSON object with exactly two keys: "subject" \
and "body" (body as plain text with \\n\\n between paragraphs, no \
markdown, no HTML). No commentary before or after the JSON.
"""


# ---------------------------------------------------------------------
# Data loading - same shape build_dashboard.py's Step 1/1c/build_panel_data
# produce, kept independent here (not imported from build_dashboard.py,
# which runs its computation as top-level script code, not via a
# function) so this module can be imported cleanly by assistant_server.py
# without re-running the whole dashboard build. Computed once at import
# time and cached; call reload() if structured_store.json changes underneath
# a long-running server (e.g. after re-running the pipeline).
# ---------------------------------------------------------------------
_CACHE = {}


def _load_extra_issues(store, key):
    out = []
    for s in store.get(key, []):
        s = dict(s)
        if not s.get("sprint_name"):
            s["sprint_name"] = "No Sprint (Unlabeled)"
        out.append(s)
    return out


def reload():
    """(Re)load structured_store.json and recompute every sprint's
    grouped/risk/regression/readiness data. Called once at import, and
    can be called again (e.g. from a server endpoint) after re-running
    the pipeline against fresh Jira data."""
    store = json.load(open(BASE / "structured_store.json", encoding="utf-8"))
    project_key = store["project_key"]

    stories = []
    for s in store["stories"]:
        s = dict(s)
        if not s.get("sprint_name"):
            s["sprint_name"] = "No Sprint (Unlabeled)"
        stories.append(s)
    bugs = _load_extra_issues(store, "bugs")
    subtasks = _load_extra_issues(store, "subtasks")

    sprint_names = list(dict.fromkeys(s["sprint_name"] for s in stories))
    all_sprints_key = "All Sprints"
    sprint_order = [all_sprints_key] + sprint_names

    by_sprint = {}
    for name in sprint_order:
        slice_stories = stories if name == all_sprints_key else [s for s in stories if s["sprint_name"] == name]
        grouped = compute_grouped_backlog(slice_stories, project_key, name)
        risk = compute_risk_report(slice_stories, project_key, name)
        regression = compute_regression(slice_stories, risk, project_key, name)
        readiness = compute_readiness(slice_stories, risk, regression, project_key, name)
        by_sprint[name] = {
            "stories": slice_stories,
            "bugs": bugs if name == all_sprints_key else [b for b in bugs if b["sprint_name"] == name],
            "subtasks": subtasks if name == all_sprints_key else [t for t in subtasks if t["sprint_name"] == name],
            "grouped": grouped,
            "risk": risk,
            "regression": regression,
            "readiness": readiness,
        }

    _CACHE["project_key"] = project_key
    _CACHE["sprint_order"] = sprint_order
    _CACHE["default_sprint"] = all_sprints_key
    _CACHE["by_sprint"] = by_sprint
    # key -> story/bug/subtask dict, across every sprint, for story-level lookups
    all_issues = {}
    for s in stories + bugs + subtasks:
        all_issues[s["jira_key"]] = s
    _CACHE["all_issues"] = all_issues
    return _CACHE


def list_sprints():
    if not _CACHE:
        reload()
    return _CACHE["sprint_order"]


# ---------------------------------------------------------------------
# Context builders - trim each sprint's computed data down to what's
# actually useful for the LLM to reason over (drop chart-only fields,
# keep everything a Scrum Master would ask about).
# ---------------------------------------------------------------------
def _story_summary_fields(s):
    return {
        "jira_key": s["jira_key"], "title": s.get("title"), "status": s.get("status"),
        "priority": s.get("priority"), "module": s.get("module"), "story_points": s.get("story_points"),
        "assignee": s.get("assignee"), "epic_name": s.get("epic_name"),
        "dependencies": s.get("dependencies") or [], "sprint_name": s.get("sprint_name"),
    }


def sprint_context(sprint_name):
    if not _CACHE:
        reload()
    if sprint_name not in _CACHE["by_sprint"]:
        sprint_name = _CACHE["default_sprint"]
    d = _CACHE["by_sprint"][sprint_name]
    readiness = d["readiness"]
    risk = d["risk"]
    regression = d["regression"]
    grouped = d["grouped"]
    return {
        "sprint_name": sprint_name,
        "total_stories": len(d["stories"]),
        "total_points": sum(s.get("story_points") or 0 for s in d["stories"]),
        "status_breakdown": grouped["rollups"]["status_breakdown"],
        "by_module": {m: {"story_count": v["story_count"], "blocked_count": v["blocked_count"]}
                      for m, v in grouped["by_module"].items()},
        "stories": [_story_summary_fields(s) for s in d["stories"]],
        "bugs": [{"jira_key": b["jira_key"], "title": b.get("title"), "status": b.get("status"),
                  "priority": b.get("priority")} for b in d["bugs"]],
        "cascading_blockers": risk["cascading_blockers"],
        "unmet_dependencies": risk["unmet_dependencies"],
        "cross_module_dependencies": risk["cross_module_dependencies"],
        "top_risk_stories": risk["risk_scored_stories"][:10],
        "regression_priority_order": regression["priority_test_order"],
        "regression_modules": regression["modules"],
        "readiness_score": readiness["readiness_score"],
        "readiness_verdict": readiness["verdict"],
        "readiness_reasoning": readiness["reasoning"],
        "must_fix_before_deploy": readiness["must_fix_before_deploy"],
    }


def story_context(jira_key):
    if not _CACHE:
        reload()
    issue = _CACHE["all_issues"].get(jira_key)
    if not issue:
        return None
    ctx = dict(issue)
    # Who depends on this story (reverse lookup), and its own subtasks/
    # linked bugs, if it's a Story - gives the LLM the same "why is this
    # blocked / who's waiting on it" picture a Scrum Master would dig for
    # manually across several Jira tabs.
    ctx["depended_on_by"] = [
        s["jira_key"] for s in _CACHE["all_issues"].values()
        if jira_key in (s.get("dependencies") or []) and s["jira_key"] != jira_key
    ]
    ctx["subtasks"] = [
        {"jira_key": s["jira_key"], "title": s.get("title"), "status": s.get("status")}
        for s in _CACHE["all_issues"].values() if s.get("parent_key") == jira_key
    ]
    return ctx


# ---------------------------------------------------------------------
# Claude API call wrapper - same try/except-and-fall-back philosophy as
# llm_summary_engine.py's call_llm_for_sprint()/generate_ai_narrative().
# Takes a full `messages` list (not just one string) so callers can pass
# prior conversation turns for multi-turn context - see ask_question().
# ---------------------------------------------------------------------
def _call_claude(system, messages, max_tokens=1200):
    if anthropic is None or not ANTHROPIC_API_KEY:
        raise RuntimeError("anthropic package or ANTHROPIC_API_KEY not available")
    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
    response = client.messages.create(
        model=MODEL, max_tokens=max_tokens, system=system, messages=messages,
    )
    return response.content[0].text.strip()


# How many prior turns (user+assistant messages combined) to resend for
# conversational context. Capped so a long-running chat doesn't quietly
# balloon token usage/cost turn after turn - recent context matters far
# more than the first question from ten messages ago.
MAX_HISTORY_MESSAGES = 12


def _parse_answer_and_followups(raw_text):
    """Split Claude's raw response into (clean_answer, [followup, ...]),
    based on the trailing "FOLLOWUPS: a | b | c" line SYSTEM_PROMPT asks
    for. If that line is missing (older response, or the rule-based
    fallback path, which never adds it) just return the text as-is with
    no follow-ups - this is a nice-to-have, not something to crash over."""
    marker = "FOLLOWUPS:"
    idx = raw_text.rfind(marker)
    if idx == -1:
        return raw_text.strip(), []
    answer = raw_text[:idx].strip()
    followups = [f.strip() for f in raw_text[idx + len(marker):].split("|") if f.strip()]
    return answer, followups[:3]


def _fallback_answer(question, sprint_name, mentioned_story):
    """No-LLM fallback: route the question to whichever already-computed
    fact it most likely wants, so the assistant is still useful (just
    less conversational) when there's no API key/network - same honesty
    principle as the rest of this project: never silently pretend."""
    prefix = "[Rule-based answer - live AI Q&A unavailable: no ANTHROPIC_API_KEY/network] "
    ctx = sprint_context(sprint_name)
    q = question.lower()

    if mentioned_story:
        s = story_context(mentioned_story)
        if not s:
            return prefix + f"I don't have any story called {mentioned_story} in this project's data."
        bits = [f"{s['jira_key']} - {s.get('title') or '(no title)'}",
                f"Status: {s.get('status')}, Priority: {s.get('priority')}, Module: {s.get('module')}",
                f"Assignee: {s.get('assignee') or 'unassigned'}"]
        if s.get("description"):
            bits.append(f"Description: {s['description'][:400]}")
        if s.get("dependencies"):
            bits.append(f"Depends on: {', '.join(s['dependencies'])}")
        if s.get("depended_on_by"):
            bits.append(f"Blocks/is depended on by: {', '.join(s['depended_on_by'])}")
        if s.get("subtasks"):
            bits.append(f"Subtasks: {', '.join(t['jira_key'] for t in s['subtasks'])}")
        return prefix + " | ".join(bits)

    if "ready" in q or "release" in q:
        return (prefix + f"{sprint_name} readiness score is {ctx['readiness_score']}/100 "
                f"({ctx['readiness_verdict']}). {ctx['readiness_reasoning']}")
    if "blocked" in q:
        blocked = [s["jira_key"] for s in ctx["stories"] if s["status"] == "Blocked"]
        return prefix + (f"{len(blocked)} blocked stor{'y' if len(blocked)==1 else 'ies'}: "
                          f"{', '.join(blocked)}." if blocked else "No stories are currently Blocked.")
    if "focus" in q or "today" in q or "priorit" in q:
        items = ctx["must_fix_before_deploy"][:4]
        if not items:
            return prefix + "Nothing outstanding on the must-fix checklist for this sprint right now."
        return prefix + " | ".join(f"{i['priority']}: {i['action']}" for i in items)

    return (prefix + f"{sprint_name}: {ctx['total_stories']} stories, {ctx['total_points']} points, "
            f"readiness {ctx['readiness_score']}/100 ({ctx['readiness_verdict']}). "
            f"Ask about a specific story key, \"blocked\", \"ready\", or \"focus\" for a more targeted answer, "
            f"or set up ANTHROPIC_API_KEY for full free-text Q&A.")


def ask_question(question, sprint_name, history=None):
    """Answer any free-text question about one sprint (or a specific
    story within it, auto-detected from a Jira-key pattern in the
    question text, e.g. "Summarize SCRUM-125" or "Why is SCRUM-88
    blocked?").

    `history` is an optional list of prior {"role": "user"|"assistant",
    "content": <plain text>} turns from THIS conversation (no JSON data
    blobs - just the plain question/answer text, kept light on purpose).
    When given, it's resent ahead of the new question so follow-ups like
    "what about the second one" resolve correctly, while the fresh
    sprint/story JSON is still attached only to the newest message - see
    MAX_HISTORY_MESSAGES above for why prior turns don't carry data too.

    Returns (answer_text, source, followups) where source is "ai" or
    "rule-based", and followups is a list of 0-3 suggested next
    questions (always [] on the rule-based path)."""
    if not _CACHE:
        reload()
    match = JIRA_KEY_RE.search(question)
    mentioned_story = match.group(1) if match else None

    ctx = sprint_context(sprint_name)
    payload = {"sprint": ctx}
    if mentioned_story:
        s = story_context(mentioned_story)
        if s:
            payload["focus_story"] = s

    user_content = (
        f"SPRINT DATA:\n{json.dumps(payload, indent=2, default=str)}\n\n"
        f"QUESTION: {question}"
    )
    messages = list(history or [])[-MAX_HISTORY_MESSAGES:] + [{"role": "user", "content": user_content}]
    try:
        raw = _call_claude(SYSTEM_PROMPT, messages)
        answer, followups = _parse_answer_and_followups(raw)
        return answer, "ai", followups
    except Exception as exc:
        print(f"  NOTE: ask_question falling back to rule-based answer ({exc}).")
        return _fallback_answer(question, sprint_name, mentioned_story), "rule-based", []


def _fallback_email(sprint_name):
    ctx = sprint_context(sprint_name)
    blocked = [s["jira_key"] for s in ctx["stories"] if s["status"] == "Blocked"]
    body = (
        f"{sprint_name} is currently at a Deployment Readiness score of {ctx['readiness_score']}/100 "
        f"({ctx['readiness_verdict']}).\n\n"
        f"{ctx['total_stories']} stories are in scope for {ctx['total_points']} points. "
        + (f"{len(blocked)} stories are Blocked ({', '.join(blocked)}). " if blocked else "No stories are currently Blocked. ")
        + f"\n\n{ctx['readiness_reasoning']}\n\nRegards,\nScrum Master"
    )
    return {"subject": f"{sprint_name} Status Update", "body": body}, "rule-based"


def draft_email(sprint_name, extra_instructions=""):
    """Draft a status-update email for one sprint. Returns
    ({"subject", "body"}, source). Never sends anything - the caller
    (assistant_server.py / assistant.html) only ever displays this for
    the human to review, edit, and send themselves."""
    if not _CACHE:
        reload()
    ctx = sprint_context(sprint_name)
    user_content = f"SPRINT DATA:\n{json.dumps(ctx, indent=2, default=str)}\n\n"
    if extra_instructions:
        user_content += f"ADDITIONAL INSTRUCTIONS FROM THE SCRUM MASTER: {extra_instructions}\n\n"
    user_content += "Draft the status update email now."
    try:
        raw = _call_claude(EMAIL_SYSTEM_PROMPT, [{"role": "user", "content": user_content}], max_tokens=900)
        text = raw.strip()
        if text.startswith("```"):
            text = text.strip("`")
            if text.startswith("json"):
                text = text[4:]
        result = json.loads(text.strip())
        if "subject" not in result or "body" not in result:
            raise ValueError("LLM email response missing subject/body")
        return result, "ai"
    except Exception as exc:
        print(f"  NOTE: draft_email falling back to rule-based draft ({exc}).")
        return _fallback_email(sprint_name)


WHATIF_SYSTEM_PROMPT = """You are the AI Scrum Master Assistant inside \
DeliverAI 360. You will be given a JSON "what-if" simulation result: one \
story's status was hypothetically changed, and the sprint's risk/\
readiness engines were re-run on that modified snapshot. Write a tight, \
2-4 sentence explanation of what this simulation means for the sprint - \
lead with the readiness score change (better/worse/no change and by how \
much), then call out anything now newly a cascading blocker or newly an \
unmet dependency, and which other stories (by Jira key) are directly \
downstream and would be exposed. If nothing meaningfully changed, say so \
plainly instead of padding. No preamble, no restating the question.
"""


def _fallback_whatif_narrative(result):
    prefix = "[Rule-based answer - live AI unavailable: no ANTHROPIC_API_KEY/network] "
    delta = result["score_delta"]
    direction = "would drop" if delta < 0 else "would rise" if delta > 0 else "would stay the same"
    bits = [
        f"If {result['jira_key']} changes from {result['old_status']} to {result['new_status']}, "
        f"readiness {direction} from {result['before']['readiness_score']}/100 "
        f"({result['before']['readiness_verdict']}) to {result['after']['readiness_score']}/100 "
        f"({result['after']['readiness_verdict']})."
    ]
    if result["newly_cascading_blockers"]:
        bits.append(f"Would newly become/expose cascading blocker(s): {', '.join(result['newly_cascading_blockers'])}.")
    if result["newly_unmet_dependencies"]:
        bits.append(f"Would newly create unmet dependency issues on: {', '.join(result['newly_unmet_dependencies'])}.")
    if result["dependents"]:
        bits.append(f"Directly downstream (depends on this story): {', '.join(result['dependents'])}.")
    else:
        bits.append("No other story directly depends on this one.")
    return prefix + " ".join(bits)


def what_if_status_change(sprint_name, jira_key, new_status):
    """Simulate one story's status hypothetically changing (e.g. to
    "Blocked") and show the before/after impact on this sprint's risk/
    readiness numbers - the "What-If Simulator".

    This data model has no real due dates (stories don't carry a target
    finish date, only a sprint and a status), so a literal "delay this
    by N days" isn't something that can be honestly modeled here. A
    status-change simulation - "what if this becomes Blocked / stays
    not-Done" - is the closest honest equivalent, and it reuses the
    exact same risk/regression/readiness engine functions the dashboard
    and the rest of this assistant are built from, so the "before"
    numbers always match what's already on screen, and "after" is
    produced by the identical formulas, not a hand-rolled estimate.

    Returns (result_dict, narrative_text, source) where source is "ai"
    or "rule-based", or ({"error": ...}, None, None) if the sprint or
    story key isn't found.
    """
    if not _CACHE:
        reload()
    if sprint_name not in _CACHE["by_sprint"]:
        return {"error": f"No sprint called {sprint_name!r}."}, None, None
    d = _CACHE["by_sprint"][sprint_name]
    original_stories = d["stories"]
    target = next((s for s in original_stories if s["jira_key"] == jira_key), None)
    if not target:
        return {"error": f"{jira_key} is not in {sprint_name}."}, None, None

    old_status = target.get("status")

    # ---- BEFORE: reuse this sprint's already-computed numbers (the
    # exact same ones the dashboard/assistant already show elsewhere -
    # never recomputed here, so they can never drift from what's on
    # screen). ----
    before_risk = d["risk"]
    before_readiness = d["readiness"]

    # ---- AFTER: deep-copy every story in this sprint, flip just the
    # target story's status, and re-run compute_risk_report /
    # compute_regression / compute_readiness on that modified snapshot -
    # the identical functions build_dashboard.py's build_panel_data()
    # calls for the real numbers, just fed a hypothetical input. ----
    project_key = _CACHE["project_key"]
    modified_stories = [dict(s) for s in original_stories]
    for s in modified_stories:
        if s["jira_key"] == jira_key:
            s["status"] = new_status

    after_risk = compute_risk_report(modified_stories, project_key, sprint_name)
    after_regression = compute_regression(modified_stories, after_risk, project_key, sprint_name)
    after_readiness = compute_readiness(modified_stories, after_risk, after_regression, project_key, sprint_name)

    # ---- Downstream impact: who directly depends on this story (would
    # be exposed if it goes Blocked), and whether any story newly shows
    # up as a cascading blocker or unmet dependency as a result. ----
    dependents = [
        s["jira_key"] for s in original_stories
        if jira_key in (s.get("dependencies") or []) and s["jira_key"] != jira_key
    ]
    before_cascading_keys = {b["jira_key"] for b in before_risk["cascading_blockers"]}
    after_cascading_keys = {b["jira_key"] for b in after_risk["cascading_blockers"]}
    newly_cascading = sorted(after_cascading_keys - before_cascading_keys)

    before_unmet_keys = {u["jira_key"] for u in before_risk["unmet_dependencies"]}
    after_unmet_keys = {u["jira_key"] for u in after_risk["unmet_dependencies"]}
    newly_unmet = sorted(after_unmet_keys - before_unmet_keys)

    result = {
        "jira_key": jira_key,
        "title": target.get("title"),
        "sprint_name": sprint_name,
        "old_status": old_status,
        "new_status": new_status,
        "dependents": dependents,
        "before": {
            "readiness_score": before_readiness["readiness_score"],
            "readiness_verdict": before_readiness["verdict"],
            "cascading_blocker_count": len(before_risk["cascading_blockers"]),
            "unmet_dependency_count": before_risk["summary"]["unmet_dependency_count"],
        },
        "after": {
            "readiness_score": after_readiness["readiness_score"],
            "readiness_verdict": after_readiness["verdict"],
            "cascading_blocker_count": len(after_risk["cascading_blockers"]),
            "unmet_dependency_count": after_risk["summary"]["unmet_dependency_count"],
        },
        "newly_cascading_blockers": newly_cascading,
        "newly_unmet_dependencies": newly_unmet,
    }
    result["score_delta"] = result["after"]["readiness_score"] - result["before"]["readiness_score"]

    try:
        raw = _call_claude(
            WHATIF_SYSTEM_PROMPT,
            [{"role": "user", "content": json.dumps(result, indent=2, default=str)}],
            max_tokens=400,
        )
        return result, raw.strip(), "ai"
    except Exception as exc:
        print(f"  NOTE: what_if_status_change falling back to rule-based narrative ({exc}).")
        return result, _fallback_whatif_narrative(result), "rule-based"


if __name__ == "__main__":
    # Quick manual smoke test: `python ai_assistant_engine.py`
    reload()
    print(f"Loaded sprints: {list_sprints()}")
    default = _CACHE["default_sprint"]
    answer, source, followups = ask_question("Why isn't this sprint ready?", default)
    print(f"\n[{source}] {answer}")
    if followups:
        print(f"Follow-ups: {followups}")
