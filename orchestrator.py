"""
orchestrator.py

Pipeline Orchestrator - the Application/Backend layer box in the
DeliverAI 360 architecture diagram. This is the single entry point:
fill in config.py once, then run

    python orchestrator.py

and every stage runs in order - fetch, normalize, group, detect risk,
summarize, recommend regression, score deployment readiness, and build
both the Excel report and the web dashboard - with no manual steps in
between.

Stages (in order):
  1. Integration + Data Layer   -> fetch_jira_data.py       -> structured_store.json
  2. Grouping Engine            -> grouping_engine.py        -> grouped_backlog.json
  3. Risk & Dependency Detection-> risk_dependency_engine.py -> risk_report.json
  4. LLM API Summary Generation -> llm_summary_engine.py     -> sprint_summary.json
  5. Regression Recommendation  -> regression_recommendation_engine.py -> regression_recommendations.json
  6. Deployment Readiness Score -> deployment_readiness_engine.py -> deployment_readiness.json
  7. Auto-Generated Report      -> build_excel_report.py     -> DeliverAI360_Sample_Report.xlsx
  8. Raw Backlog Export (Excel) -> structured_store_to_excel.py -> structured_store.xlsx
  9. Web Dashboard              -> build_dashboard.py        -> dashboard.html

Steps 1 and 4 need outbound network access (to your Jira site and to
the LLM provider's API respectively). If that network isn't available
right now, the orchestrator doesn't hard-fail the whole run: it warns
and falls back to whatever output file from a previous run already
exists in this folder, so steps 2-9 can still proceed on the last good
data. Every other step is pure local computation and always runs.

After the pipeline finishes, this script also makes sure Sam (the AI
Scrum Master Assistant chat server, assistant_server.py) is up and
serving the fresh data - see ensure_assistant_server() below. That's
what lets the "AI Assistant Sam" button on the dashboard just work
without ever running "python assistant_server.py" by hand: running
"python orchestrator.py" is the only command you need.

Usage:
    python orchestrator.py                  # run everything
    python orchestrator.py --skip-fetch      # reuse existing structured_store.json
    python orchestrator.py --skip-summary    # skip the LLM summary call
    python orchestrator.py --stop-on-error   # abort on the first failure instead of degrading gracefully
    python orchestrator.py --no-assistant    # don't start/reload Sam's chat server
"""

# --- Standard library imports --------------------------------------------
# argparse    -> reads the --skip-fetch / --skip-summary / --stop-on-error
#                command-line flags described in the usage note above
# subprocess  -> runs each pipeline stage as its own separate
#                "python some_script.py" process (see run_step() below),
#                and also launches assistant_server.py as a detached
#                background process (see ensure_assistant_server())
# socket      -> quick "is port 5050 already answering" check, so we don't
#                spawn a second assistant server on top of one already running
# urllib.request -> tiny built-in HTTP client, just enough to call Sam's
#                /api/reload endpoint - no need for the `requests` package
# sys         -> gives us sys.executable (the exact Python interpreter
#                currently running this script, so each stage runs with
#                the same Python/packages) and sys.exit() for aborting
# time        -> measures how long each stage takes to run, and gives Sam's
#                server a moment to boot before we check it's alive
# pathlib.Path -> friendlier file-path handling
import argparse
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BASE = Path(__file__).parent
PYTHON = sys.executable
ASSISTANT_HOST = "127.0.0.1"
ASSISTANT_PORT = 5050

# The full pipeline, in the order it must run (each stage's output file
# is what the next stage reads as input). "network": True marks the two
# stages that need internet access (talking to Jira / the LLM API) - see
# run_step()'s docstring for what happens if those fail.
STEPS = [
    {"key": "fetch", "name": "Integration + Data Layer (fetch & normalize)",
     "script": "fetch_jira_data.py", "output": "structured_store.json", "network": True},
    {"key": "group", "name": "Grouping Engine",
     "script": "grouping_engine.py", "output": "grouped_backlog.json", "network": False},
    {"key": "risk", "name": "Risk & Dependency Detection",
     "script": "risk_dependency_engine.py", "output": "risk_report.json", "network": False},
    {"key": "summary", "name": "LLM API Summary Generation",
     "script": "llm_summary_engine.py", "output": "sprint_summary.json", "network": True},
    {"key": "regression", "name": "Regression Recommendation Engine",
     "script": "regression_recommendation_engine.py", "output": "regression_recommendations.json", "network": False},
    {"key": "readiness", "name": "Deployment Readiness Scoring",
     "script": "deployment_readiness_engine.py", "output": "deployment_readiness.json", "network": False},
    {"key": "excel", "name": "Auto-Generated Report (Excel)",
     "script": "build_excel_report.py", "output": "DeliverAI360_Sample_Report.xlsx", "network": False},
    # "--no-open": structured_store_to_excel.py normally auto-opens the
    # workbook in Excel as a convenience when a person runs it directly by
    # hand - that's the wrong behavior here, since this step now runs
    # every time the orchestrator does (including unattended, on a timer,
    # via auto_refresh.py), and we don't want Excel popping open on screen
    # every few minutes. See structured_store_to_excel.py's main().
    {"key": "raw_excel", "name": "Raw Backlog Export (Excel)",
     "script": "structured_store_to_excel.py", "args": ["--no-open"],
     "output": "structured_store.xlsx", "network": False},
    {"key": "dashboard", "name": "Web Dashboard (HTML)",
     "script": "build_dashboard.py", "output": "dashboard.html", "network": False},
]


def run_step(step, timeout=120):
    """Run one pipeline stage as its own "python script.py" subprocess and
    report back whether it succeeded.

    Running each stage as a separate process (instead of importing and
    calling a function) mirrors exactly what happens if you ran that
    script by hand, and means one stage crashing can't take down the
    whole orchestrator - we just catch the failure and decide what to
    do next in main().
    """
    script_path = BASE / step["script"]
    started = time.time()
    try:
        result = subprocess.run(
            [PYTHON, str(script_path)] + step.get("args", []),
            cwd=str(BASE), capture_output=True, text=True, timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "elapsed": time.time() - started, "error": f"timed out after {timeout}s"}

    elapsed = time.time() - started
    if result.returncode != 0:
        err = (result.stderr or result.stdout or "unknown error").strip().splitlines()[-1:]
        return {"ok": False, "elapsed": elapsed, "error": err[0] if err else "unknown error"}
    return {"ok": True, "elapsed": elapsed, "stdout": result.stdout.strip()}


def _assistant_server_alive(timeout=0.5):
    """True if something is already answering on 127.0.0.1:5050 (almost
    certainly a previously-started assistant_server.py, since nothing
    else in this project uses that port)."""
    try:
        with socket.create_connection((ASSISTANT_HOST, ASSISTANT_PORT), timeout=timeout):
            return True
    except OSError:
        return False


def _reload_assistant_server():
    """Ask an already-running assistant server to re-read
    structured_store.json etc, so Sam answers from the data this run
    just produced instead of whatever was loaded when it started."""
    try:
        req = urllib.request.Request(
            f"http://{ASSISTANT_HOST}:{ASSISTANT_PORT}/api/reload", method="POST", data=b""
        )
        urllib.request.urlopen(req, timeout=3)
        return True
    except Exception:
        return False


def ensure_assistant_server():
    """Make sure Sam (assistant_server.py) is running in the background
    with this run's fresh data, so clicking "AI Assistant Sam" on the
    dashboard just opens straight into a working chat - no separate
    "python assistant_server.py" step, ever.

    - If a server is already up (from an earlier orchestrator run, or
      started by hand), just tell it to reload the new data.
    - Otherwise, launch it as a detached background process that keeps
      running after this script exits, so it's still there whenever the
      dashboard is opened later.
    """
    print("\n" + "-" * 70)
    if _assistant_server_alive():
        print("[Sam ] Assistant server already running - reloading fresh data ...", end=" ", flush=True)
        print("done" if _reload_assistant_server() else "reload call failed (server is up, but may be serving stale data)")
        return

    print("[Sam ] Starting AI Scrum Master Assistant server in the background ...", end=" ", flush=True)
    script_path = BASE / "assistant_server.py"
    if not script_path.exists():
        print(f"skipped - {script_path.name} not found")
        return

    log_path = BASE / "assistant_server.log"
    try:
        log_file = open(log_path, "w", encoding="utf-8")
        popen_kwargs = {}
        if sys.platform == "win32":
            # DETACHED_PROCESS + CREATE_NEW_PROCESS_GROUP: survives this
            # script exiting and isn't tied to this console window.
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
        else:
            popen_kwargs["start_new_session"] = True
        subprocess.Popen(
            [PYTHON, str(script_path)],
            cwd=str(BASE), stdout=log_file, stderr=log_file, stdin=subprocess.DEVNULL, **popen_kwargs,
        )
    except Exception as e:
        print(f"failed ({e})")
        print("  Start it manually if needed: python assistant_server.py")
        return

    # Give it a couple seconds to boot, then confirm it's actually answering.
    for _ in range(10):
        time.sleep(0.5)
        if _assistant_server_alive():
            print(f"done - http://{ASSISTANT_HOST}:{ASSISTANT_PORT}")
            return
    print("started, but not responding yet")
    print(f"  Check {log_path.name} if the AI Assistant button doesn't work.")


def main():
    parser = argparse.ArgumentParser(description="DeliverAI 360 pipeline orchestrator")
    parser.add_argument("--skip-fetch", action="store_true", help="reuse existing structured_store.json")
    parser.add_argument("--skip-summary", action="store_true", help="skip the LLM summary call")
    parser.add_argument("--stop-on-error", action="store_true", help="abort on first failure")
    parser.add_argument("--no-assistant", action="store_true", help="don't start/reload the AI Assistant server")
    args = parser.parse_args()

    skip = {"fetch": args.skip_fetch, "summary": args.skip_summary}

    print("=" * 70)
    print("DeliverAI 360 - Pipeline Orchestrator")
    print("=" * 70)

    # Run every stage in order, keeping a record of how each one went in
    # `results` so we can print a summary table at the end.
    results = {}
    for step in STEPS:
        name, key = step["name"], step["key"]
        out_path = BASE / step["output"]

        if skip.get(key):
            print(f"[SKIP] {name} (--skip-{key.replace('summary','summary').replace('fetch','fetch')})")
            results[key] = {"ok": out_path.exists(), "skipped": True}
            continue

        print(f"[RUN ] {name} ...", end=" ", flush=True)
        res = run_step(step)
        results[key] = res

        if res["ok"]:
            print(f"done ({res['elapsed']:.1f}s)")
        else:
            existing = out_path.exists()
            if step["network"] and existing:
                # This stage needs the internet and failed (e.g. no
                # network access to Jira/Anthropic right now), but we
                # already have a usable output file from a previous
                # successful run - reuse it instead of stopping the
                # whole pipeline over a step that isn't pure computation.
                print(f"FAILED ({res['error']}) - network-dependent step, "
                      f"continuing with existing {step['output']} from a previous run")
                res["ok"] = True
                res["degraded"] = True
            else:
                print(f"FAILED ({res['error']})")
                if args.stop_on_error or not existing:
                    print(f"\nAborting: {name} failed and no usable {step['output']} exists.")
                    sys.exit(1)
                print(f"  continuing anyway with existing {step['output']} (may be stale)")

    print("\n" + "=" * 70)
    print("Pipeline summary")
    print("=" * 70)
    for step in STEPS:
        res = results[step["key"]]
        status = "OK" if res.get("ok") else "FAILED"
        note = " (skipped)" if res.get("skipped") else " (degraded - reused old output)" if res.get("degraded") else ""
        print(f"  {step['name']:<45} {status}{note}")

    readiness_file = BASE / "deployment_readiness.json"
    if readiness_file.exists():
        import json
        readiness = json.load(open(readiness_file, encoding="utf-8"))
        print(f"\nFinal deployment readiness: {readiness['readiness_score']}/100 - {readiness['verdict']}")

    print(f"\nOutputs are in: {BASE}")

    if args.no_assistant:
        print("\n[Sam ] Skipped (--no-assistant) - run 'python assistant_server.py' by hand if you need it.")
    else:
        ensure_assistant_server()


if __name__ == "__main__":
    main()
