# Auto-Dev Orchestrator

A local autonomous software development pipeline controlled remotely via Slack. It pairs **Gemini API** (`gemini-4-hydrogen` with automatic fallback to `gemini-3.5-flash-lite`) for architectural planning and code review with **Claude Pro CLI (`claude -p`)** for implementation inside isolated `git worktree` environments.

## Architecture

```mermaid
flowchart TD
    User["User (Slack / CLI)"] -->|"/agent new, run, status"| SlackBot["src/slack_bot.py\n(Slack Bolt + Socket Mode)"]
    SlackBot -->|"gh issue create / fetch"| GH_Issue["GitHub Issues\n(agent-ready)"]
    SlackBot -->|"run_issue()"| Graph["LangGraph Orchestrator\n(src/graph.py + src/nodes.py)"]
    Graph <-->|"thread_id: issue-N"| SQLite[("checkpoints.db\nSQLite Checkpointer")]

    subgraph Pipeline["Isolated Execution Pipeline"]
        direction TB
        N1["1. setup_worktree\n(branch: agent/issue-N)"]
        N2["2. hq_planner (Gemini API)\nRepo analysis -> SPEC.md"]
        N3["3. claude_coder (Claude Pro CLI)\nImplements changes from SPEC.md"]
        N4["4. ci_verifier (Deterministic)\nlint / tsc / build + git diff"]
        N5["5. hq_reviewer (Gemini API)\nReviews diff & CI (APPROVE / REVISE)"]
        N6["6. publish_pr\nClean commit, Draft PR, cleanup worktree"]

        N1 --> N2 --> N3 --> N4 --> N5
        N5 -->|"REVISE (FEEDBACK.md)"| N3
        N5 -->|"APPROVE"| N6
    end

    Graph --> N1
    N6 -->|"gh pr create --draft"| GH_PR["GitHub Draft PR"]
    N6 -->|"Completion / Error Alert"| SlackBot

Key Features
Hybrid Cost Optimization: Uses gemini-4-hydrogen (with automatic fallback to gemini-3.5-flash-lite on 503/429) for planning and review, and local Claude Pro OAuth (claude -p) for code generation.

Isolated Workspaces: Runs each issue in a dedicated git worktree (agent/issue-N) without touching the main repository working tree, cleaning up automatically after PR creation.

Deterministic Quality Gate: Runs lint, tsc, and build checks before LLM review, supporting automated FEEDBACK.md revision loops and human escalation (agent-needs-human) when retries are exhausted.

Zero-Exposure Remote Control: Connects via outbound Slack Socket Mode (slack-bolt) with user-ID allowlisting (SLACK_ALLOWED_USER_ID) and asyncio.Lock queue serialization.

Persistent State: Stores graph execution state in SQLite (checkpoints.db) for status inspection and resumability.

Slack Commands
/agent new <title> | <description> — Create a GitHub issue (agent-ready) and start the pipeline

/agent run <issue_number> — Run the pipeline for an existing GitHub issue

/agent status <issue_number> — Inspect SQLite checkpoint state and Draft PR URL

/agent help — Show available commands

Setup
Configure .env:

GOOGLE_API_KEY=...
GEMINI_MODEL=gemini-4-hydrogen
GEMINI_FALLBACK_MODEL=gemini-3.5-flash-lite
TARGET_GITHUB_REPO=owner/repo
SLACK_BOT_TOKEN=xoxb-...
SLACK_APP_TOKEN=xapp-...
SLACK_ALLOWED_USER_ID=U...

Install dependencies:

Bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
Run locally (or via launchd on macOS):

Bash
python -u -m src.slack_bot
