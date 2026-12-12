import asyncio
import json
import os
import re
from pathlib import Path
from typing import Awaitable, Callable

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import END, START, StateGraph

from src.git_ops import (
    EpicWorktreeContext,
    cleanup_epic_worktree,
    collect_full_diff,
    commit_epic_task,
    create_epic_worktree,
    get_repo_tree,
    push_and_create_epic_pr,
)
from src.graph import get_checkpointer
from src.nodes import _extract_text, _get_gemini
from src.notify import send_webhook
from src.prompts import (
    HQ_ARCHITECT_SYSTEM,
    HQ_PLANNER_SYSTEM,
    HQ_REVIEWER_SYSTEM,
    build_architect_prompt,
    build_coder_prompt,
    build_epic_task_planner_prompt,
    build_reviewer_prompt,
)
from src.state import EpicState, EpicTask


def _epic_max_revisions() -> int:
    return int(os.getenv("EPIC_MAX_REVISIONS", os.getenv("MAX_REVISIONS", "3")))


def _parse_tasks_json(raw_text: str) -> list[EpicTask]:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text.strip(), flags=re.MULTILINE).strip()
    start = cleaned.find("[")
    end = cleaned.rfind("]")
    if start == -1 or end == -1:
        raise ValueError(f"Architect output did not contain a JSON array:\n{raw_text[:600]}")
    data = json.loads(cleaned[start : end + 1])
    if not isinstance(data, list) or not data:
        raise ValueError("Architect returned an empty task list.")

    tasks: list[EpicTask] = []
    for idx, item in enumerate(data[:8], start=1):
        tasks.append(
            {
                "id": int(item.get("id", idx)),
                "title": str(item["title"]).strip(),
                "description": str(item["description"]).strip(),
            }
        )
    return tasks


async def setup_epic_worktree_node(state: EpicState) -> dict:
    epic_id = state["epic_id"]
    prd_path = state["prd_path"]
    ctx = create_epic_worktree(epic_id=epic_id, prd_path=prd_path, resume=False)
    prd_file = ctx.worktree_path / prd_path
    if not prd_file.exists():
        raise FileNotFoundError(f"PRD file not found in worktree: {prd_path}")

    prd_content = prd_file.read_text(encoding="utf-8")
    await send_webhook(f"🚀 [Epic `{epic_id}`] Created isolated worktree `{ctx.branch_name}`")
    return {
        "prd_content": prd_content,
        "branch_name": ctx.branch_name,
        "worktree_path": str(ctx.worktree_path),
        "current_task_index": 0,
        "completed_tasks": [],
        "revision_count": 0,
        "status": "running",
        "error": "",
    }


async def hq_architect_node(state: EpicState) -> dict:
    wt = Path(state["worktree_path"])
    repo_tree = get_repo_tree(wt)
    llm = _get_gemini()

    res = await llm.ainvoke(
        [
            SystemMessage(content=HQ_ARCHITECT_SYSTEM),
            HumanMessage(
                content=build_architect_prompt(
                    prd_path=state["prd_path"],
                    prd_content=state["prd_content"],
                    repo_tree=repo_tree,
                )
            ),
        ]
    )
    tasks = _parse_tasks_json(_extract_text(res.content))
    task_summary = "\n".join(f"  {t['id']}. {t['title']}" for t in tasks)
    await send_webhook(
        f"🧠 [Epic `{state['epic_id']}`] Architect decomposed PRD into {len(tasks)} tasks:\n{task_summary}"
    )
    return {
        "tasks": tasks,
        "current_task_index": 0,
    }


async def epic_planner_node(state: EpicState) -> dict:
    wt = Path(state["worktree_path"])
    repo_tree = get_repo_tree(wt)
    idx = state["current_task_index"]
    tasks = state["tasks"]
    current_task = tasks[idx]

    llm = _get_gemini()
    res = await llm.ainvoke(
        [
            SystemMessage(content=HQ_PLANNER_SYSTEM),
            HumanMessage(
                content=build_epic_task_planner_prompt(
                    epic_id=state["epic_id"],
                    task_index=idx,
                    total_tasks=len(tasks),
                    task=current_task,
                    completed_tasks=state.get("completed_tasks", []),
                    prd_content=state["prd_content"],
                    repo_tree=repo_tree,
                )
            ),
        ]
    )
    spec_md = _extract_text(res.content)
    (wt / "SPEC.md").write_text(spec_md, encoding="utf-8")
    return {
        "spec_md": spec_md,
        "ci_logs": "",
        "review_feedback": "",
    }


async def epic_coder_node(state: EpicState) -> dict:
    wt = Path(state["worktree_path"])
    (wt / "SPEC.md").write_text(state["spec_md"], encoding="utf-8")

    prompt = build_coder_prompt(
        ci_logs=state.get("ci_logs", ""),
        review_feedback=state.get("review_feedback", ""),
    )

    clean_env = os.environ.copy()
    clean_env.pop("ANTHROPIC_API_KEY", None)

    cmd = [
        "claude",
        "-p", prompt,
        "--model", os.getenv("CLAUDE_MODEL", "sonnet"),
        "--allowedTools", "Read,Edit,Write,Glob,Grep,Bash",
        "--max-turns", os.getenv("EPIC_CLAUDE_MAX_TURNS", "25"),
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


async def epic_ci_verifier_node(state: EpicState) -> dict:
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
        logs.append("[SKIP] No package.json found.")

    diff = collect_full_diff(wt)
    if not diff.strip():
        all_passed = False
        logs.append("[FAIL] No code changes detected in git diff.")

    return {
        "ci_passed": all_passed,
        "ci_logs": "\n\n".join(logs),
        "git_diff": diff,
    }


async def epic_reviewer_node(state: EpicState) -> dict:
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


async def commit_task_node(state: EpicState) -> dict:
    wt = Path(state["worktree_path"])
    idx = state["current_task_index"]
    tasks = state["tasks"]
    current_task = tasks[idx]

    commit_msg = commit_epic_task(
        worktree_path=wt,
        task_index=idx,
        total_tasks=len(tasks),
        task_title=current_task["title"],
    )

    completed = list(state.get("completed_tasks", []))
    completed.append(
        {
            "id": current_task["id"],
            "title": current_task["title"],
            "commit": commit_msg,
        }
    )

    await send_webhook(
        f"✔️ [Epic `{state['epic_id']}`] Completed Task {idx + 1}/{len(tasks)}: `{current_task['title']}`"
    )

    return {
        "completed_tasks": completed,
        "current_task_index": idx + 1,
        "revision_count": 0,
        "ci_passed": False,
        "ci_logs": "",
        "git_diff": "",
        "review_verdict": "",
        "review_feedback": "",
        "error": "",
    }


async def publish_epic_pr_node(state: EpicState) -> dict:
    ctx = EpicWorktreeContext(
        epic_id=state["epic_id"],
        branch_name=state["branch_name"],
        worktree_path=Path(state["worktree_path"]),
    )
    pr_url = push_and_create_epic_pr(
        ctx=ctx,
        prd_path=state["prd_path"],
        completed_tasks=state["completed_tasks"],
    )
    cleanup_epic_worktree(ctx)
    await send_webhook(
        f"✅ [Epic `{state['epic_id']}`] All {len(state['tasks'])} tasks completed! Draft PR:\n{pr_url}"
    )
    return {
        "pr_url": pr_url,
        "status": "pr_ready",
    }


async def epic_escalate_node(state: EpicState) -> dict:
    idx = state.get("current_task_index", 0)
    tasks = state.get("tasks", [])
    task_label = f"Task {idx + 1}/{len(tasks)}: {tasks[idx]['title']}" if idx < len(tasks) else "Architect/Setup"
    reason = state.get("error") or state.get("review_feedback") or state.get("ci_logs")
    await send_webhook(
        f"⚠️ [Epic `{state['epic_id']}`] Stopped at {task_label} (status: {state.get('status')})\n"
        f"Worktree preserved at: `{state.get('worktree_path')}`\n"
        f"Resume via `/agent epic-resume {state['epic_id']}`\n"
        f"Reason:\n```{str(reason)[:1000]}```"
    )
    return {"status": "needs_human"}


def _route_after_coder(state: EpicState) -> str:
    if state.get("status") == "rate_limited":
        return "epic_escalate"
    return "epic_ci_verifier"


def _route_after_ci(state: EpicState) -> str:
    if state.get("ci_passed"):
        return "epic_reviewer"
    if state.get("revision_count", 0) >= _epic_max_revisions():
        return "epic_escalate"
    return "epic_coder"


def _route_after_review(state: EpicState) -> str:
    if state.get("review_verdict") == "APPROVE":
        return "commit_task"
    if state.get("revision_count", 0) >= _epic_max_revisions():
        return "epic_escalate"
    return "epic_coder"


def _route_after_commit(state: EpicState) -> str:
    if state["current_task_index"] < len(state["tasks"]):
        return "epic_planner"
    return "publish_epic_pr"


def build_epic_graph(checkpointer=None):
    builder = StateGraph(EpicState)

    builder.add_node("setup_epic_worktree", setup_epic_worktree_node)
    builder.add_node("hq_architect", hq_architect_node)
    builder.add_node("epic_planner", epic_planner_node)
    builder.add_node("epic_coder", epic_coder_node)
    builder.add_node("epic_ci_verifier", epic_ci_verifier_node)
    builder.add_node("epic_reviewer", epic_reviewer_node)
    builder.add_node("commit_task", commit_task_node)
    builder.add_node("publish_epic_pr", publish_epic_pr_node)
    builder.add_node("epic_escalate", epic_escalate_node)

    builder.add_edge(START, "setup_epic_worktree")
    builder.add_edge("setup_epic_worktree", "hq_architect")
    builder.add_edge("hq_architect", "epic_planner")
    builder.add_edge("epic_planner", "epic_coder")

    builder.add_conditional_edges(
        "epic_coder",
        _route_after_coder,
        {"epic_ci_verifier": "epic_ci_verifier", "epic_escalate": "epic_escalate"},
    )
    builder.add_conditional_edges(
        "epic_ci_verifier",
        _route_after_ci,
        {
            "epic_reviewer": "epic_reviewer",
            "epic_coder": "epic_coder",
            "epic_escalate": "epic_escalate",
        },
    )
    builder.add_conditional_edges(
        "epic_reviewer",
        _route_after_review,
        {
            "commit_task": "commit_task",
            "epic_coder": "epic_coder",
            "epic_escalate": "epic_escalate",
        },
    )
    builder.add_conditional_edges(
        "commit_task",
        _route_after_commit,
        {
            "epic_planner": "epic_planner",
            "publish_epic_pr": "publish_epic_pr",
        },
    )

    builder.add_edge("publish_epic_pr", END)
    builder.add_edge("epic_escalate", END)

    return builder.compile(checkpointer=checkpointer)


async def run_epic(
    epic_id: str,
    prd_path: str,
    db_path: str = "checkpoints.db",
    on_progress: Callable[[str], Awaitable[None]] | None = None,
) -> EpicState:
    config = {"configurable": {"thread_id": f"epic-{epic_id}"}, "recursion_limit": 150}
    initial_state: EpicState = {
        "epic_id": epic_id,
        "prd_path": prd_path,
        "prd_content": "",
        "branch_name": "",
        "worktree_path": "",
        "tasks": [],
        "current_task_index": 0,
        "completed_tasks": [],
        "spec_md": "",
        "ci_passed": False,
        "ci_logs": "",
        "git_diff": "",
        "review_verdict": "",
        "review_feedback": "",
        "revision_count": 0,
        "pr_url": "",
        "status": "running",
        "error": "",
    }
    async with get_checkpointer(db_path) as cp:
        graph = build_epic_graph(checkpointer=cp)
        async for event in graph.astream(initial_state, config=config):
            if on_progress:
                if "hq_architect" in event:
                    tasks = event["hq_architect"].get("tasks", [])
                    listing = "\n".join(f"• `{t['id']}. {t['title']}`" for t in tasks)
                    await on_progress(f"🧠 *Architect 설계 완료* ({len(tasks)}개 태스크):\n{listing}")
                elif "commit_task" in event:
                    done = event["commit_task"].get("completed_tasks", [])
                    if done:
                        last = done[-1]
                        await on_progress(f"✔️ *Task {last['id']} 커밋 완료*: `{last['commit']}`")
        snap = await graph.aget_state(config)
        return snap.values  # type: ignore[return-value]


async def resume_epic(
    epic_id: str,
    db_path: str = "checkpoints.db",
    on_progress: Callable[[str], Awaitable[None]] | None = None,
) -> EpicState:
    config = {"configurable": {"thread_id": f"epic-{epic_id}"}, "recursion_limit": 150}
    async with get_checkpointer(db_path) as cp:
        graph = build_epic_graph(checkpointer=cp)
        snap = await graph.aget_state(config)
        if not snap.values:
            raise ValueError(f"No saved checkpoint found for epic `{epic_id}`.")
        await graph.aupdate_state(
            config,
            {"revision_count": 0, "status": "running", "error": ""},
            as_node="epic_planner",
        )
        async for event in graph.astream(None, config=config):
            if on_progress and "commit_task" in event:
                done = event["commit_task"].get("completed_tasks", [])
                if done:
                    last = done[-1]
                    await on_progress(f"✔️ *Task {last['id']} 커밋 완료*: `{last['commit']}`")
        final_snap = await graph.aget_state(config)
        return final_snap.values  # type: ignore[return-value]
