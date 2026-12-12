# Auto-Dev Orchestrator

A local, Slack-driven autonomous software engineering pipeline. It pairs
**Gemini API** (planner / architect / reviewer) with the **Claude Pro CLI**
(`claude -p`, running as the coder) inside isolated `git worktree`
environments, gated by a deterministic CI check before any LLM is asked to
approve a change.

![CI](https://github.com/ujunhu/auto-dev-orchestrator/actions/workflows/ci.yml/badge.svg)
![License](https://img.shields.io/badge/license-MIT-blue.svg)
![Python](https://img.shields.io/badge/python-3.12-blue.svg)

---

## The problem

Modern coding agents are capable but expensive, non-deterministic, and
unsafe to let loose on a working tree. Two real constraints drove this design:

1. **Cost asymmetry.** Claude is strong at implementation; Gemini is strong at
   planning and review and much cheaper per token. Using one model for the
   whole loop either overpays or underperforms.
2. **Safety.** An agent that runs `npm install`, edits files, and pushes
   branches has a large blast radius. It must not touch the developer's
   current working tree or pollute `main`.

Auto-Dev Orchestrator addresses both: a single GitHub issue becomes a draft
PR, autonomously, with a human-in-the-loop escalation when the agent can't
converge. Everything happens inside a disposable `git worktree`, scoped to a
dedicated branch.

---

## Architecture

```mermaid
flowchart TD
    User["User (Slack)"] -->|"/agent new, run, status"| SlackBot["src/slack_bot.py<br/>(Slack Bolt + Socket Mode)"]
    SlackBot -->|"gh issue create / fetch"| GH_Issue["GitHub Issue<br/>(label: agent-ready)"]
    SlackBot -->|"run_issue()"| Graph["LangGraph Orchestrator<br/>(src/graph.py + src/nodes.py)"]
    Graph <-->|"thread_id: issue-N"| SQLite[("checkpoints.db<br/>AsyncSqliteSaver")]

    subgraph Pipeline["Isolated per-issue pipeline"]
        direction TB
        N1["1. setup_worktree<br/>branch: agent/issue-N"]
        N2["2. hq_planner (Gemini)<br/>Issue + repo tree → SPEC.md"]
        N3["3. claude_coder (claude -p)<br/>Implements SPEC.md"]
        N4["4. ci_verifier (deterministic)<br/>lint / tsc / test / build + diff"]
        N5["5. hq_reviewer (Gemini)<br/>APPROVE | REVISE"]
        N6["6. publish_pr<br/>commit, push, gh pr create --draft"]
        N7["escalate_human<br/>label: agent-needs-human"]

        N1 --> N2 --> N3 --> N4 --> N5
        N5 -->|"REVISE"| N3
        N5 -->|"APPROVE"| N6
        N4 -->|"CI fail, retries exhausted"| N7
        N5 -->|"REVISE, retries exhausted"| N7
    end

    Graph --> N1
    N6 -->|"gh pr create --draft"| GH_PR["GitHub Draft PR"]
```

The orchestrator also ships an **epic mode** (`src/epic.py`) that decomposes a
PRD into 4–7 atomic tasks, runs the same plan → code → CI → review loop per
task, commits each one, and finally opens one draft PR for the whole epic.
See [`src/epic.py`](src/epic.py) for the graph; it reuses `claude_coder` and
the Gemini-backed planner/reviewer.

---

## Demo: Slack to Draft PR

| Remote trigger & live status (Slack Socket Mode) | Autonomous Draft PR (isolated `agent/issue-1` worktree, `VERDICT: APPROVE`) |
| :---: | :---: |
| ![Slack workflow](docs/images/slack-workflow.png) | ![Draft PR output](docs/images/draft-pr-output.png) |

<details>
<summary>SQLite checkpoint status via <code>/agent status</code></summary>

![Revision loop and checkpoint status](docs/images/revision-loop.png)

</details>

---

## Engineering trade-offs

- **Hybrid Gemini API + Claude Pro CLI.** The planner, architect and reviewer
  call Gemini via `langchain-google-genai`; the coder shells out to the
  `claude` CLI so it rides the user's Claude Pro OAuth session instead of
  billing against the API. `ANTHROPIC_API_KEY` is explicitly stripped from
  the subprocess env (`src/nodes.py:102`) to guarantee OAuth is used.
- **Automatic fallback on Gemini rate limits.** `_get_gemini()` wraps the
  primary model (`GEMINI_MODEL`) with `.with_fallbacks([fallback])` so a
  503/429 from the primary transparently fails over to `GEMINI_FALLBACK_MODEL`
  without unwinding the LangGraph node.
- **`git worktree` isolation.** Each issue runs inside
  `${WORKTREE_ROOT}/issue-N` on a dedicated `agent/issue-N` branch. The
  developer's main working tree is never touched; stale worktrees from
  previous runs of the same issue are force-removed before a new run starts.
- **Deterministic CI gate before any LLM review.** `ci_verifier_node` runs
  `lint → tsc --noEmit → test → build` (whichever scripts exist in the
  target's `package.json`) plus a `git diff HEAD` presence check. Only if
  this passes does the Gemini reviewer get called. This keeps review tokens
  cheap and prevents the reviewer from rubber-stamping code that doesn't
  even compile.
- **Revision loops with a hard ceiling.** `MAX_REVISIONS` (default 2 for
  single-issue, 3 for epic tasks) caps retries. Beyond that the graph routes
  to `escalate_human_node`, which flips the GitHub issue to
  `agent-needs-human` and preserves the worktree for inspection.
- **Socket Mode security model.** The bot connects outbound only — no
  public URL, no inbound webhook. `SLACK_ALLOWED_USER_ID` acts as a single-
  user allowlist, and an `asyncio.Lock` serializes pipeline execution so two
  concurrent `/agent run` commands can't collide on the same worktree root.
- **Persistent checkpoints.** `AsyncSqliteSaver` writes every graph
  transition to `checkpoints.db` keyed by `thread_id="issue-N"`, so
  `/agent status N` can read the last known state after a crash or restart.

---

## Quick start

### 1. Prerequisites

- macOS or Linux, Python 3.12
- [`gh` CLI](https://cli.github.com/) authenticated to the target repo
- [`claude` CLI](https://docs.anthropic.com/en/docs/claude-code) logged in via
  `claude login` (Claude Pro OAuth; **no `ANTHROPIC_API_KEY` needed**)
- A Slack app with Socket Mode enabled and both `bot` and `app` tokens

### 2. Install

```bash
git clone https://github.com/ujunhu/auto-dev-orchestrator
cd auto-dev-orchestrator
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 3. Configure

```bash
cp .env.example .env
# Fill in GOOGLE_API_KEY, SLACK_BOT_TOKEN, SLACK_APP_TOKEN,
# SLACK_ALLOWED_USER_ID, TARGET_REPO_PATH, WORKTREE_ROOT, TARGET_GITHUB_REPO
```

See `.env.example` for the full list of variables with inline comments.

### 4. Verify your setup

```bash
python -m scripts.verify_setup
```

This runs a 5-step health check (Gemini, Claude SDK, GitHub CLI, target repo,
optional webhook).

### 5. Run

```bash
# Slack bot (recommended)
python -u -m src.slack_bot

# Or one-off CLI
python -m src.runner --issue 42
python -m src.runner --poll --interval 60
python -m src.runner --status 42
```

---

## Slack commands

All commands require the user id to match `SLACK_ALLOWED_USER_ID`. Both
`/agent` slash command and `@bot` mentions work.

| Command | Example | Effect |
|---|---|---|
| `new <title> \| <body>` | `/agent new Add dark mode \| Toggle in settings` | Creates a GitHub issue with label `agent-ready`, then runs the pipeline. |
| `run <issue>` | `/agent run 42` | Fetches issue #42 and runs the pipeline. |
| `status <issue>` | `/agent status 42` | Prints the last checkpointed state (branch, revisions, CI, verdict, PR URL). |
| `help` | `/agent help` | Prints the command reference. |

### Example output

```
> /agent new Add dark mode toggle | Toggle should live in settings and persist.
🆕 Issue #42 created and queued: https://github.com/you/repo/issues/42
🚀 Issue #42 pipeline started: _Add dark mode toggle_
🧠 [#42] Planner wrote SPEC.md (1.2 KB)
🔨 [#42] Coder iteration 1/2 — [PASS] npm run lint, [PASS] tsc, [PASS] build
✅ Issue #42 complete (revisions: 1)
Draft PR: https://github.com/you/repo/pull/58
```

---

## Deploy as a background service (macOS)

A sample `launchd` agent is provided at
[`deploy/com.example.auto-dev-orchestrator.plist.example`](deploy/com.example.auto-dev-orchestrator.plist.example).

```bash
cp deploy/com.example.auto-dev-orchestrator.plist.example \
   ~/Library/LaunchAgents/com.example.auto-dev-orchestrator.plist
# Edit the file and replace every /path/to/... placeholder.
launchctl load ~/Library/LaunchAgents/com.example.auto-dev-orchestrator.plist
# To stop:
launchctl unload ~/Library/LaunchAgents/com.example.auto-dev-orchestrator.plist
```

Logs stream to `logs/slack_bot.out.log` and `logs/slack_bot.err.log` (both
gitignored). On Linux the same shape works with a systemd `user` unit — the
`python -u -m src.slack_bot` entrypoint is unchanged.

---

## Project layout

```
src/
  slack_bot.py         Slack Bolt (Socket Mode) front door
  runner.py            CLI entrypoint; fetches issues, runs the graph
  graph.py             LangGraph wiring + AsyncSqliteSaver checkpointing
  nodes.py             Per-issue nodes: planner / coder / CI / reviewer / PR
  epic.py              Per-PRD multi-task graph (optional; CLI only)
  prompts.py           System + builder prompts for Gemini
  git_ops.py           Worktree lifecycle + conventional-commit sanitization
  state.py             TypedDict state schemas
  notify.py            Webhook + GitHub label helpers
scripts/
  verify_setup.py      Pre-flight health check
tests/                 Unit tests (mocked; no network)
deploy/                launchd template
.github/workflows/     CI (py_compile + ruff + pytest)
```

---

## Testing

```bash
pytest -q            # 28 tests, all mocked, zero API calls
ruff check src tests scripts
python -m compileall -q src scripts tests
```

CI runs the same three commands on every push and pull request against
`main` ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)).

---

## Limitations & roadmap

Known limitations today:

- **CI verifier is Node-specific.** It inspects `package.json` scripts. A
  Python/Go/Rust target would need language-aware checks.
- **Review loop uses only the diff.** Large refactors spanning many files
  can exhaust the 25 KB diff slice passed to the Gemini reviewer.
- **Single-user allowlist.** `SLACK_ALLOWED_USER_ID` is one id. A real team
  deployment would want a set or a Slack user group.
- **Epic mode is CLI-only.** `/agent epic …` isn't wired into the Slack bot
  yet; `src/epic.py` is invokable via a short Python shim.
- **No cost ledger.** `CLAUDE_MAX_BUDGET_USD` is only applied by the health
  check, not the coder loop.

Roadmap:

- [ ] Language-agnostic CI gate (configurable `check` commands per repo)
- [ ] `/agent epic <prd_path>` Slack command wiring the epic graph
- [ ] Multi-user allowlist + per-user rate limiting
- [ ] Cost + token accounting surfaced in `/agent status`
- [ ] Optional artifact upload of `SPEC.md` / `FEEDBACK.md` to the PR

---

## License

MIT — see [LICENSE](LICENSE).
