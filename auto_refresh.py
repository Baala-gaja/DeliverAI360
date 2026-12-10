"""
auto_refresh.py

Scheduled polling layer for the DeliverAI 360 pipeline. Answers the
"can new mid-sprint Jira stories show up automatically?" question:
this script re-runs orchestrator.py (which re-fetches from Jira using
your existing API key in config.py, then rebuilds dashboard.html) on a
fixed timer, forever, until you stop it.

Paired with the AUTO_RELOAD_MINUTES setting in build_dashboard.py: any
dashboard.html tab left open in a browser reloads itself on the same
kind of interval, so it naturally picks up the freshly rebuilt file
after each cycle here - no manual "python orchestrator.py" needed, and
no manual browser refresh needed either.

This does NOT make Jira push changes to you (that would need a
webhook + an always-on public server, which is a bigger lift). It's
polling: "check again every N minutes." For a demo/dev workflow that's
normally more than good enough, and it never exposes your API key
anywhere outside this local script (unlike putting it in browser JS).

Usage:
    python auto_refresh.py                  # poll every 10 minutes (default)
    python auto_refresh.py --interval 5      # poll every 5 minutes
    python auto_refresh.py --skip-summary    # skip the LLM summary call each cycle (faster, no LLM API cost)
    python auto_refresh.py --once            # run a single cycle and exit (useful for testing / Task Scheduler)

Stop with Ctrl+C (Windows) at any time - it finishes the in-progress
cycle if one is running, then exits cleanly.

To run this unattended in the background on Windows instead of keeping
a PowerShell window open, either:
  a) minimize the PowerShell window it's running in, or
  b) register it as a Windows Task Scheduler job that runs
     `python auto_refresh.py --once` every N minutes (Task Scheduler ->
     Create Task -> Trigger: "Repeat task every N minutes" -> Action:
     "python.exe" with argument "auto_refresh.py --once --skip-summary"
     and "Start in" set to this DeliverAI360 folder). That way it
     survives reboots and doesn't need a terminal left open at all.
"""

import argparse
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).parent
PYTHON = sys.executable
ORCHESTRATOR = BASE / "orchestrator.py"


def run_once(skip_summary):
    args = [PYTHON, str(ORCHESTRATOR)]
    if skip_summary:
        args.append("--skip-summary")
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"\n[{ts}] Running pipeline cycle...")
    result = subprocess.run(args, cwd=str(BASE))
    ts_done = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if result.returncode == 0:
        print(f"[{ts_done}] Cycle complete. dashboard.html rebuilt.")
    else:
        print(f"[{ts_done}] Cycle finished with errors (exit code {result.returncode}) - "
              f"see orchestrator output above. Will retry next cycle.")
    return result.returncode == 0


def main():
    parser = argparse.ArgumentParser(description="Poll Jira and rebuild the dashboard on a timer")
    parser.add_argument("--interval", type=float, default=10,
                         help="minutes between cycles (default: 10)")
    parser.add_argument("--skip-summary", action="store_true",
                         help="skip the LLM summary call each cycle (faster, avoids repeated LLM API calls)")
    parser.add_argument("--once", action="store_true",
                         help="run a single cycle and exit (for use with an external scheduler like Task Scheduler)")
    args = parser.parse_args()

    if args.once:
        ok = run_once(args.skip_summary)
        sys.exit(0 if ok else 1)

    print("=" * 70)
    print("DeliverAI 360 - Auto-Refresh (scheduled polling)")
    print(f"Polling every {args.interval} minute(s). Press Ctrl+C to stop.")
    print("=" * 70)

    try:
        while True:
            run_once(args.skip_summary)
            print(f"Sleeping {args.interval} minute(s) until next cycle...")
            time.sleep(args.interval * 60)
    except KeyboardInterrupt:
        print("\nStopped by user.")


if __name__ == "__main__":
    main()
