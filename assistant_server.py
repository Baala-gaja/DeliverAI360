"""
assistant_server.py

Local web server for the AI Scrum Master Assistant. dashboard.html and
dashboard_details.html are static files (no server needed, open them
directly in a browser) - but a live, free-text Q&A chat needs somewhere
to actually run the Claude API call (an API key can't be safely embedded
in a static HTML file that might get shared around), so this is a small
Flask app that:

  1. Serves assistant.html - the chat UI - at "/".
  2. Exposes a few JSON API endpoints assistant.html calls into:
       GET  /api/sprints            -> list of sprint names for the dropdown
       POST /api/ask                -> {question, sprint, history} ->
                                        {answer, source, followups}
                                        (history = prior {role, content}
                                        turns from this conversation, sent
                                        back by the client each time - see
                                        ai_assistant_engine.ask_question())
       POST /api/draft_email        -> {sprint, extra} -> {subject, body, source}
       POST /api/what_if            -> {sprint, jira_key, new_status} ->
                                        before/after readiness comparison +
                                        an AI/rule-based narrative - the
                                        "What-If Simulator" (see
                                        ai_assistant_engine.what_if_status_change())
       POST /api/reload             -> re-reads structured_store.json (call
                                        after re-running the pipeline against
                                        fresh Jira data, without restarting
                                        this server)

Everything else (the actual readiness/risk/regression numbers, the
Claude prompt, the rule-based fallback) lives in ai_assistant_engine.py -
this file is just the HTTP wrapper around it.

Requirements:
    pip install flask anthropic

Run with:
    python assistant_server.py
then open http://127.0.0.1:5050 in a browser.
"""

from pathlib import Path

from flask import Flask, jsonify, request, send_from_directory

import ai_assistant_engine as engine

BASE = Path(__file__).parent
app = Flask(__name__)

engine.reload()


@app.route("/")
def index():
    return send_from_directory(BASE, "assistant.html")


@app.route("/dashboard.html")
def dashboard():
    return send_from_directory(BASE, "dashboard.html")


@app.route("/dashboard_details.html")
def dashboard_details():
    return send_from_directory(BASE, "dashboard_details.html")


@app.route("/api/sprints")
def api_sprints():
    return jsonify({"sprints": engine.list_sprints(), "default": engine._CACHE["default_sprint"]})


@app.route("/api/ask", methods=["POST"])
def api_ask():
    data = request.get_json(force=True) or {}
    question = (data.get("question") or "").strip()
    sprint = data.get("sprint") or engine._CACHE.get("default_sprint")
    # Prior turns of THIS conversation, as sent back by the client - see
    # ask_question()'s docstring for why this is plain {role, content}
    # text only, no JSON data blobs. Trust but validate the shape a bit
    # so a malformed client payload can't crash the request.
    raw_history = data.get("history") or []
    history = [
        {"role": h.get("role"), "content": h.get("content")}
        for h in raw_history
        if isinstance(h, dict) and h.get("role") in ("user", "assistant") and h.get("content")
    ]
    if not question:
        return jsonify({"error": "question is required"}), 400
    answer, source, followups = engine.ask_question(question, sprint, history)
    return jsonify({"answer": answer, "source": source, "sprint": sprint, "followups": followups})


@app.route("/api/draft_email", methods=["POST"])
def api_draft_email():
    data = request.get_json(force=True) or {}
    sprint = data.get("sprint") or engine._CACHE.get("default_sprint")
    extra = (data.get("extra") or "").strip()
    result, source = engine.draft_email(sprint, extra)
    result["source"] = source
    result["sprint"] = sprint
    return jsonify(result)


@app.route("/api/what_if", methods=["POST"])
def api_what_if():
    # What-If Simulator: hypothetically change one story's status and
    # show the before/after impact on this sprint's risk/readiness
    # numbers - see ai_assistant_engine.what_if_status_change() for why
    # this is a status-change simulation rather than a date-based delay
    # (the data model has no real due dates to shift).
    data = request.get_json(force=True) or {}
    sprint = data.get("sprint") or engine._CACHE.get("default_sprint")
    jira_key = (data.get("jira_key") or "").strip().upper()
    new_status = (data.get("new_status") or "").strip()
    if not jira_key or not new_status:
        return jsonify({"error": "jira_key and new_status are required"}), 400
    result, narrative, source = engine.what_if_status_change(sprint, jira_key, new_status)
    if narrative is None:
        return jsonify(result), 404
    return jsonify({**result, "narrative": narrative, "source": source})


@app.route("/api/reload", methods=["POST"])
def api_reload():
    engine.reload()
    return jsonify({"ok": True, "sprints": engine.list_sprints()})


if __name__ == "__main__":
    print("=" * 70)
    print("DeliverAI 360 - AI Scrum Master Assistant")
    print("=" * 70)
    print(f"Sprints loaded: {engine.list_sprints()}")
    print("Open http://127.0.0.1:5050 in a browser.")
    print("(Dashboard is also reachable at /dashboard.html on this same server,")
    print(" or just open dashboard.html directly as a static file as before.)")
    app.run(host="127.0.0.1", port=5050, debug=False)
