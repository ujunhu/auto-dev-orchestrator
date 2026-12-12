import argparse
import asyncio
import json
import os
import subprocess

from dotenv import load_dotenv

from src.graph import build_graph, get_checkpointer


def fetch_issue(issue_number: int) -> dict:
    repo = os.environ["TARGET_GITHUB_REPO"]
    res = subprocess.run(
        ["gh", "issue", "view", str(issue_number), "--repo", repo, "--json", "number,title,body,state"],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(res.stdout)


def fetch_ready_issues(limit: int = 5) -> list[dict]:
    repo = os.environ["TARGET_GITHUB_REPO"]
    res = subprocess.run(
        [
            "gh", "issue", "list",
            "--repo", repo,
            "--label", "agent-ready",
            "--state", "open",
            "--limit", str(limit),
            "--json", "number,title,body",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(res.stdout)


async def run_issue(issue: dict, db_path: str = "checkpoints.db") -> dict:
    issue_num = issue["number"]
    config = {"configurable": {"thread_id": f"issue-{issue_num}"}}
    initial_state = {
        "issue_number": issue_num,
        "issue_title": issue["title"],
        "issue_body": issue.get("body", ""),
        "branch_name": "",
        "worktree_path": "",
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

    print(f"\n[runner] Processing Issue #{issue_num}: {issue['title']}")
    async with get_checkpointer(db_path) as cp:
        app = build_graph(checkpointer=cp)
        final_state = await app.ainvoke(initial_state, config=config)

    print(
        f"[runner] Finished Issue #{issue_num} | "
        f"status={final_state.get('status')} | "
        f"revisions={final_state.get('revision_count')} | "
        f"pr={final_state.get('pr_url') or 'N/A'}"
    )
    return final_state


async def show_status(issue_number: int, db_path: str = "checkpoints.db") -> None:
    config = {"configurable": {"thread_id": f"issue-{issue_number}"}}
    async with get_checkpointer(db_path) as cp:
        app = build_graph(checkpointer=cp)
        snap = await app.aget_state(config)
        if not snap.values:
            print(f"[status] No checkpoint found for issue-{issue_number}")
            return
        vals = snap.values
        print(json.dumps(
            {
                "issue_number": vals.get("issue_number"),
                "status": vals.get("status"),
                "branch_name": vals.get("branch_name"),
                "revision_count": vals.get("revision_count"),
                "ci_passed": vals.get("ci_passed"),
                "review_verdict": vals.get("review_verdict"),
                "pr_url": vals.get("pr_url"),
                "error": vals.get("error"),
            },
            indent=2,
            ensure_ascii=False,
        ))


async def poll_loop(interval: int, db_path: str = "checkpoints.db") -> None:
    print(f"[runner] Polling {os.environ['TARGET_GITHUB_REPO']} every {interval}s for 'agent-ready' issues...")
    while True:
        try:
            issues = fetch_ready_issues(limit=1)
            if issues:
                await run_issue(issues[0], db_path=db_path)
            else:
                print("[runner] No 'agent-ready' issues found.")
        except Exception as exc:
            print(f"[runner] Poll error: {exc}")
        await asyncio.sleep(interval)


def main() -> None:
    load_dotenv(".env")
    parser = argparse.ArgumentParser(description="Auto-Dev Orchestrator Runner")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--issue", type=int, help="Run pipeline once for a specific GitHub issue number")
    group.add_argument("--poll", action="store_true", help="Continuously poll for 'agent-ready' issues")
    group.add_argument("--status", type=int, help="Inspect saved SQLite checkpoint state for an issue")
    parser.add_argument("--interval", type=int, default=60, help="Polling interval in seconds (default: 60)")
    args = parser.parse_args()

    if args.issue is not None:
        issue = fetch_issue(args.issue)
        asyncio.run(run_issue(issue))
    elif args.status is not None:
        asyncio.run(show_status(args.status))
    elif args.poll:
        asyncio.run(poll_loop(args.interval))


if __name__ == "__main__":
    main()
