"""
verify_ai_assistant.py

One-shot health check for the AI Scrum Master Assistant. Run this FIRST
on the hackathon VDI, the moment ANTHROPIC_API_KEY is set in config.py -
before opening the chat UI, before the demo - to confirm the whole chain
(key -> network -> Claude API -> answer parsing) actually works, not
just that the code runs.

This makes a small number of cheap live API calls (Q&A, a follow-up
turn with conversation history, and an email draft) - nothing else. It
does not modify any project data.

Run with:
    python verify_ai_assistant.py
"""

import sys

CHECKS_PASSED = []
CHECKS_FAILED = []


def check(name, fn):
    print(f"[ ] {name} ...", end=" ", flush=True)
    try:
        detail = fn()
        print("PASS" + (f" - {detail}" if detail else ""))
        CHECKS_PASSED.append(name)
        return True
    except Exception as exc:
        print(f"FAIL - {exc}")
        CHECKS_FAILED.append((name, str(exc)))
        return False


def main():
    print("=" * 70)
    print("DeliverAI 360 - AI Assistant verification")
    print("=" * 70)

    # ---- 1. Package + key present ----
    def _check_key():
        try:
            import anthropic  # noqa: F401
        except ImportError:
            raise RuntimeError("anthropic package not installed - run: pip install anthropic")
        try:
            from config import ANTHROPIC_API_KEY
        except ImportError:
            ANTHROPIC_API_KEY = None
        if not ANTHROPIC_API_KEY or ANTHROPIC_API_KEY.startswith("sk-ant-...") or "..." in (ANTHROPIC_API_KEY or ""):
            raise RuntimeError("ANTHROPIC_API_KEY is not set (or still the placeholder) in config.py")
        return f"key starts with {ANTHROPIC_API_KEY[:10]}..."

    if not check("anthropic package installed + ANTHROPIC_API_KEY set in config.py", _check_key):
        print("\nStopping here - fix the above before continuing (this is almost always "
              "'pip install anthropic' or filling in config.py).")
        sys.exit(1)

    # ---- 2. Pipeline data files present + loadable ----
    def _check_data():
        import ai_assistant_engine as engine
        engine.reload()
        sprints = engine.list_sprints()
        if not sprints:
            raise RuntimeError("no sprints loaded - check structured_store.json exists and has data")
        return f"{len(sprints)} sprints loaded: {sprints}"

    if not check("structured_store.json loads + engines compute sprint data", _check_data):
        print("\nStopping here - run the pipeline first (python orchestrator.py --skip-fetch)"
              " or check structured_store.json isn't missing/corrupt.")
        sys.exit(1)

    import ai_assistant_engine as engine
    default_sprint = engine._CACHE["default_sprint"]

    # ---- 3. Real live Q&A call ----
    def _check_live_qa():
        answer, source, followups = engine.ask_question(
            "Give me a one-sentence health check of this sprint.", default_sprint)
        print()  # keep the answer readable on its own line
        print(f"      answer: {answer[:200]}")
        print(f"      followups: {followups}")
        if source != "ai":
            raise RuntimeError(
                f"got source='{source}' instead of 'ai' - the live API call failed and it "
                f"silently fell back to rule-based text (see the console NOTE printed above "
                f"this line for the real reason: bad key, no network, rate limit, etc.)")
        return "got a live AI-generated answer"

    check("Live Q&A call reaches Claude and returns an AI answer", _check_live_qa)

    # ---- 3b. Multi-turn conversation memory (real API) ----
    def _check_live_history():
        q1 = "How many stories are in this sprint?"
        a1, src1, _ = engine.ask_question(q1, default_sprint)
        history = [{"role": "user", "content": q1}, {"role": "assistant", "content": a1}]
        a2, src2, followups2 = engine.ask_question(
            "Summarize that in one word.", default_sprint, history=history)
        print()
        print(f"      follow-up answer: {a2[:200]}")
        print(f"      follow-up chips: {followups2}")
        if src1 != "ai" or src2 != "ai":
            raise RuntimeError(f"expected both turns to use the live API (got {src1}, {src2})")
        return "multi-turn history round-trip worked"

    check("Conversation memory (history) works across two live turns", _check_live_history)

    # ---- 4. Real live email draft call ----
    def _check_live_email():
        result, source = engine.draft_email(default_sprint)
        print()
        print(f"      subject: {result.get('subject')}")
        print(f"      body (first 150 chars): {(result.get('body') or '')[:150]}")
        if source != "ai":
            raise RuntimeError(f"got source='{source}' instead of 'ai' - see NOTE above.")
        if not result.get("subject") or not result.get("body"):
            raise RuntimeError("response was missing subject or body")
        return "got a live AI-drafted email"

    check("Live email-draft call reaches Claude and returns valid subject+body", _check_live_email)

    # ---- Summary ----
    print("\n" + "=" * 70)
    print(f"{len(CHECKS_PASSED)} passed, {len(CHECKS_FAILED)} failed")
    print("=" * 70)
    if CHECKS_FAILED:
        print("\nFailed checks:")
        for name, err in CHECKS_FAILED:
            print(f"  - {name}: {err}")
        print("\nFix these before demoing - the chat UI will otherwise silently show "
              "'Rule-based (no AI key/network)' answers instead of live AI ones.")
        sys.exit(1)
    else:
        print("\nEverything works end-to-end. Next step:")
        print("  pip install flask   (if not already installed)")
        print("  python assistant_server.py")
        print("  open http://127.0.0.1:5050")


if __name__ == "__main__":
    main()
