import asyncio
import os
import re
import subprocess

from dotenv import load_dotenv
from slack_bolt.adapter.socket_mode.async_handler import AsyncSocketModeHandler
from slack_bolt.async_app import AsyncApp

from src.graph import build_graph, get_checkpointer
from src.runner import fetch_issue, run_issue

load_dotenv(".env")

app = AsyncApp(token=os.environ["SLACK_BOT_TOKEN"])
ALLOWED_USER_ID = os.getenv("SLACK_ALLOWED_USER_ID", "").strip()
DB_PATH = "checkpoints.db"

_pipeline_lock = asyncio.Lock()
_active_tasks: set[asyncio.Task] = set()

HELP_TEXT = (
    "*Auto-Dev Orchestrator 명령어*\n"
    "• `run <이슈번호>` — 기존 GitHub 이슈 즉시 실행 (예: `/agent run 1`)\n"
    "• `new <제목> | <상세내용(선택)>` — GitHub 이슈 생성 후 즉시 실행\n"
    "• `status <이슈번호>` — SQLite 체크포인트 상태 조회\n"
    "• `help` — 도움말 표시"
)


def _is_authorized(user_id: str | None) -> bool:
    if not ALLOWED_USER_ID:
        return True
    return user_id == ALLOWED_USER_ID


def _create_github_issue(title: str, body: str) -> dict:
    repo = os.environ["TARGET_GITHUB_REPO"]
    res = subprocess.run(
        [
            "gh", "issue", "create",
            "--repo", repo,
            "--title", title,
            "--body", body or title,
            "--label", "agent-ready",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    url = res.stdout.strip().splitlines()[-1]
    match = re.search(r"/issues/(\d+)$", url)
    if not match:
        raise RuntimeError(f"Could not parse issue number from: {url}")
    issue_number = int(match.group(1))
    return {"number": issue_number, "title": title, "body": body or title, "url": url}


async def _get_status_text(issue_number: int) -> str:
    config = {"configurable": {"thread_id": f"issue-{issue_number}"}}
    async with get_checkpointer(DB_PATH) as cp:
        graph = build_graph(checkpointer=cp)
        snap = await graph.aget_state(config)
        if not snap.values:
            return f"ℹ️ Issue #{issue_number}에 대한 체크포인트 기록이 없습니다."
        v = snap.values
        return (
            f"*Issue #{v.get('issue_number')} 상태*\n"
            f"• Status: `{v.get('status')}`\n"
            f"• Branch: `{v.get('branch_name') or 'N/A'}`\n"
            f"• Revisions: `{v.get('revision_count', 0)}`\n"
            f"• CI Passed: `{v.get('ci_passed')}`\n"
            f"• Review Verdict: `{v.get('review_verdict') or 'N/A'}`\n"
            f"• PR: {v.get('pr_url') or 'N/A'}\n"
            f"• Error: `{v.get('error') or 'None'}`"
        )


async def _execute_issue_bg(issue: dict, client, channel: str, thread_ts: str | None = None) -> None:
    issue_num = issue["number"]
    if _pipeline_lock.locked():
        await client.chat_postMessage(
            channel=channel,
            thread_ts=thread_ts,
            text=f"⏳ 다른 이슈가 실행 중입니다. Issue #{issue_num}을 대기열에 올렸습니다.",
        )

    async with _pipeline_lock:
        await client.chat_postMessage(
            channel=channel,
            thread_ts=thread_ts,
            text=f"🚀 *Issue #{issue_num}* 파이프라인 시작: _{issue['title']}_",
        )
        try:
            final_state = await run_issue(issue, db_path=DB_PATH)
            status = final_state.get("status")
            pr_url = final_state.get("pr_url")
            revs = final_state.get("revision_count", 0)
            if status == "pr_ready" and pr_url:
                msg = f"✅ *Issue #{issue_num} 완료* (revisions: `{revs}`)\nDraft PR: {pr_url}"
            else:
                err = str(final_state.get("error") or final_state.get("review_feedback") or "")[:600]
                msg = (
                    f"⚠️ *Issue #{issue_num} 수동 확인 필요* (`status={status}`, revisions: `{revs}`)\n"
                    f"```{err or 'No details'}```"
                )
        except Exception as exc:
            msg = f"❌ *Issue #{issue_num} 실행 중 오류 발생*\n```{exc}```"

        await client.chat_postMessage(channel=channel, thread_ts=thread_ts, text=msg)


async def _handle_command_text(raw_text: str, user_id: str | None, client, channel: str, thread_ts: str | None = None) -> str:
    if not _is_authorized(user_id):
        return "⛔ 권한이 없는 사용자입니다. (`SLACK_ALLOWED_USER_ID` 확인)"

    cleaned = re.sub(r"^<@[^>]+>\s*", "", (raw_text or "").strip())
    if not cleaned or cleaned.lower() == "help":
        return HELP_TEXT

    parts = cleaned.split(maxsplit=1)
    action = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""

    if action == "run":
        if not arg.isdigit():
            return "사용법: `run <이슈번호>` (예: `run 1`)"
        issue_num = int(arg)
        try:
            issue = await asyncio.to_thread(fetch_issue, issue_num)
        except Exception as exc:
            return f"❌ Issue #{issue_num} 조회 실패: `{exc}`"

        task = asyncio.create_task(_execute_issue_bg(issue, client, channel, thread_ts))
        _active_tasks.add(task)
        task.add_done_callback(_active_tasks.discard)
        return f"📥 Issue #{issue_num} (`{issue['title']}`) 접수 완료."

    if action == "new":
        if not arg:
            return "사용법: `new <이슈 제목> | <상세 설명(선택)>`"
        title, _, body = arg.partition("|")
        title, body = title.strip(), body.strip()
        try:
            issue = await asyncio.to_thread(_create_github_issue, title, body)
        except Exception as exc:
            return f"❌ GitHub 이슈 생성 실패: `{exc}`"

        task = asyncio.create_task(_execute_issue_bg(issue, client, channel, thread_ts))
        _active_tasks.add(task)
        task.add_done_callback(_active_tasks.discard)
        return f"🆕 Issue #{issue['number']} 생성 및 접수 완료: {issue['url']}"

    if action == "status":
        if not arg.isdigit():
            return "사용법: `status <이슈번호>` (예: `status 1`)"
        return await _get_status_text(int(arg))

    return f"알 수 없는 명령어입니다: `{action}`\n\n{HELP_TEXT}"


@app.command("/agent")
async def on_slash_agent(ack, body, client, respond):
    await ack()
    reply = await _handle_command_text(
        raw_text=body.get("text", ""),
        user_id=body.get("user_id"),
        client=client,
        channel=body["channel_id"],
    )
    await respond(reply)


@app.event("app_mention")
async def on_mention(event, client, say):
    reply = await _handle_command_text(
        raw_text=event.get("text", ""),
        user_id=event.get("user"),
        client=client,
        channel=event["channel"],
        thread_ts=event.get("ts"),
    )
    await say(text=reply, thread_ts=event.get("ts"))


@app.event("message")
async def on_dm(event, client, say):
    if event.get("channel_type") != "im" or event.get("bot_id") or event.get("subtype"):
        return
    reply = await _handle_command_text(
        raw_text=event.get("text", ""),
        user_id=event.get("user"),
        client=client,
        channel=event["channel"],
    )
    await say(text=reply)


async def main() -> None:
    print("[slack_bot] Starting Socket Mode listener for Auto-Dev Orchestrator...", flush=True)
    handler = AsyncSocketModeHandler(app, os.environ["SLACK_APP_TOKEN"])
    await handler.start_async()


if __name__ == "__main__":
    asyncio.run(main())
