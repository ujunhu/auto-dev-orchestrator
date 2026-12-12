import asyncio
import json
import os
from pathlib import Path

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_google_genai import ChatGoogleGenerativeAI

from src.git_ops import (
    WorktreeContext,
    cleanup_worktree,
    collect_full_diff,
    commit_push_and_create_pr,
    create_isolated_worktree,
    get_repo_tree,
)
from src.notify import send_webhook, swap_issue_label
from src.prompts import (
    HQ_PLANNER_SYSTEM,
    HQ_REVIEWER_SYSTEM,
    build_coder_prompt,
    build_planner_prompt,
    build_reviewer_prompt,
)
from src.state import AgentState


def _extract_text(content) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [
            item.get("text", "")
            for item in content
            if isinstance(item, dict) and item.get("type") == "text"
        ]
        return "\n".join(parts).strip()
    return str(content).strip()


def _get_gemini():
    primary_model = os.getenv("GEMINI_MODEL", "gemini-4-hydrogen")
    fallback_model = os.getenv("GEMINI_FALLBACK_MODEL", "gemini-3.5-flash-lite")

    primary = ChatGoogleGenerativeAI(model=primary_model, max_retries=2)
    if not fallback_model or fallback_model == primary_model:
        return primary

    fallback = ChatGoogleGenerativeAI(model=fallback_model, max_retries=2)
    return primary.with_fallbacks([fallback])


async def setup_worktree_node(state: AgentState) -> dict:
    issue_num = state["issue_number"]
    swap_issue_label(issue_num, "agent-ready", "agent-in-progress")
    ctx = create_isolated_worktree(issue_num)
    await send_webhook(
        f"🚀 [Issue #{issue_num}] Started isolated worktree `{ctx.branch_name}`"
    )
    return {
        "branch_name": ctx.branch_name,
        "worktree_path": str(ctx.worktree_path),
        "revision_count": 0,
        "status": "running",
        "error": "",
    }


async def hq_planner_node(state: AgentState) -> dict:
    wt = Path(state["worktree_path"])
    repo_tree = get_repo_tree(wt)
    llm = _get_gemini()

    res = await llm.ainvoke(
        [
            SystemMessage(content=HQ_PLANNER_SYSTEM),
            HumanMessage(
                content=build_planner_prompt(
                    state["issue_number"],
                    state["issue_title"],
                    state["issue_body"],
                    repo_tree,
                )
            ),
        ]
    )
    spec_md = _extract_text(res.content)
    (wt / "SPEC.md").write_text(spec_md, encoding="utf-8")
    return {"spec_md": spec_md}


async def claude_coder_node(state: AgentState) -> dict:
    wt = Path(state["worktree_path"])
    # Ensure SPEC.md exists before each iteration
    (wt / "SPEC.md").write_text(state["spec_md"], encoding="utf-8")

    prompt = build_coder_prompt(
        ci_logs=state.get("ci_logs", ""),
        review_feedback=state.get("review_feedback", ""),
    )

    # Strip ANTHROPIC_API_KEY so Claude Code uses Claude Pro OAuth login
    clean_env = os.environ.copy()
    clean_env.pop("ANTHROPIC_API_KEY", None)

    cmd = [
        "claude",
        "-p", prompt,
        "--model", os.getenv("CLAUDE_MODEL", "sonnet"),
        "--allowedTools", "Read,Edit,Write,Glob,Grep,Bash",
        "--max-turns", os.getenv("CLAUDE_MAX_TURNS", "15"),
        "--output-format", "json",
    ]

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=str(wt),
        env=clean_env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout_b, stderr_b = await proc.communicate()
    stdout = stdout_b.decode(errors="replace")
    stderr = stderr_b.decode(errors="replace")
    combined = f"{stdout}\n{stderr}".lower()

    if "limit reached" in combined or "rate limit" in combined:
        return {
            "revision_count": state["revision_count"] + 1,
            "status": "rate_limited",
            "error": f"Claude Pro usage limit reached: {stderr or stdout[:500]}",
        }

    error_msg = ""
    if proc.returncode != 0:
        try:
            parsed = json.loads(stdout)
            error_msg = parsed.get("result", stderr) or stderr
        except Exception:
            error_msg = stderr or stdout[:1000]

    return {
        "revision_count": state["revision_count"] + 1,
        "error": error_msg,
    }


async def ci_verifier_node(state: AgentState) -> dict:
    wt = Path(state["worktree_path"])
    pkg_json = wt / "package.json"
    logs: list[str] = []
    all_passed = True

    if pkg_json.exists():
        pkg = json.loads(pkg_json.read_text(encoding="utf-8"))
        scripts = pkg.get("scripts", {})
        checks: list[list[str]] = []
        if "lint" in scripts:
            checks.append(["npm", "run", "lint"])
        checks.append(["npx", "tsc", "--noEmit"])
        if "test" in scripts:
            checks.append(["npm", "test", "--", "--watchAll=false"])
        if "build" in scripts:
            checks.append(["npm", "run", "build"])

        for cmd in checks:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=str(wt),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            out, err = await proc.communicate()
            cmd_str = " ".join(cmd)
            if proc.returncode == 0:
                logs.append(f"[PASS] {cmd_str}")
            else:
                all_passed = False
                tail = (out.decode(errors="replace") + "\n" + err.decode(errors="replace"))[-3000:]
                logs.append(f"[FAIL] {cmd_str}\n{tail}")
                break
    else:
        logs.append("[SKIP] No package.json found; skipping Node CI checks.")

    diff = collect_full_diff(wt)
    if not diff.strip():
        all_passed = False
        logs.append("[FAIL] No code changes detected in git diff.")

    return {
        "ci_passed": all_passed,
        "ci_logs": "\n\n".join(logs),
        "git_diff": diff,
    }


async def hq_reviewer_node(state: AgentState) -> dict:
    llm = _get_gemini()
    res = await llm.ainvoke(
        [
            SystemMessage(content=HQ_REVIEWER_SYSTEM),
            HumanMessage(
                content=build_reviewer_prompt(
                    spec_md=state["spec_md"],
                    ci_summary=state["ci_logs"],
                    git_diff=state["git_diff"],
                )
            ),
        ]
    )
    text = _extract_text(res.content)
    verdict = "APPROVE" if text.upper().startswith("VERDICT: APPROVE") else "REVISE"
    return {
        "review_verdict": verdict,
        "review_feedback": text,
    }


async def publish_pr_node(state: AgentState) -> dict:
    ctx = WorktreeContext(
        issue_number=state["issue_number"],
        branch_name=state["branch_name"],
        worktree_path=Path(state["worktree_path"]),
    )
    pr_url = commit_push_and_create_pr(
        ctx=ctx,
        issue_title=state["issue_title"],
        review_summary=state["review_feedback"],
    )
    swap_issue_label(state["issue_number"], "agent-in-progress", "agent-pr-ready")
    cleanup_worktree(ctx)
    await send_webhook(
        f"✅ [Issue #{state['issue_number']}] Draft PR created (revisions: {state['revision_count']})\n{pr_url}"
    )
    return {
        "pr_url": pr_url,
        "status": "pr_ready",
    }


async def escalate_human_node(state: AgentState) -> dict:
    issue_num = state["issue_number"]
    swap_issue_label(issue_num, "agent-in-progress", "agent-needs-human")
    reason = state.get("error") or state.get("review_feedback") or state.get("ci_logs")
    await send_webhook(
        f"⚠️ [Issue #{issue_num}] Needs human intervention (status: {state.get('status')}, "
        f"revisions: {state.get('revision_count')})\n"
        f"Worktree preserved at: `{state.get('worktree_path')}`\n"
        f"Reason:\n```{str(reason)[:1200]}```"
    )
    return {"status": "needs_human"}
