# Compliance Note

## Data handling

All data used in this project — including `sample_jira_test_data.csv` and
`raw_issues.json` — is **100% synthetic**. It was generated solely for
development and demonstration purposes. No real client data, no personally
identifiable information (PII), and no protected health information (PHI) of
any kind was used, stored, or transmitted at any point in building or running
this project.

`config.py` (which holds real Jira API credentials) is excluded from this
repository via `.gitignore` and must never be committed or shared. Only
`config.py.example` — a credential-free placeholder template — is tracked in
version control. If you are preparing a ZIP archive for submission, confirm
that `config.py` and `__pycache__/` are absent from the archive before
uploading. See the Security note in `README.md` for details on why
`__pycache__` matters here specifically.

## Human oversight

DeliverAI 360 is a **decision-support tool**, not an autonomous release gate.

The Deployment Readiness Score, Must-Fix list, and AI-generated
recommendations it produces are inputs to a human decision — not a substitute
for one. A Scrum Master or Release Manager reviews the output and makes the
final call on whether a release proceeds. The system has no ability to trigger,
block, or approve a deployment on its own.

The Claude API is used solely to generate the narrative Sprint Summary / Risk
Summary / Recommendations text layer. Every number the narrative refers to —
risk scores, blocker counts, cascading dependency chains, the Deployment
Readiness Score itself — is pre-computed by deterministic algorithms before the
LLM is called. If the LLM call fails or is skipped, a rule-based fallback
generates equivalent text from the same numbers, so the tool never silently
fabricates a score or a verdict.

## Safety

- No real credentials appear anywhere in this repository.
- The AI assistant chat server (Sam) runs locally on `127.0.0.1:5050` only and
  is not exposed to any external network.
- The tool does not write back to Jira automatically during normal pipeline
  operation. The `upload_to_jira.py` utility script (used only to seed the
  sample synthetic project) requires an explicit manual invocation and is not
  called by `orchestrator.py`.
- No user input, sprint data, or generated output is sent to any third party
  other than the optional Claude API call (which receives only structured sprint
  metadata, never raw credentials or PII).
