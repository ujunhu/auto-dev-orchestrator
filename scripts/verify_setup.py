import asyncio
import os
import subprocess
from pathlib import Path
import httpx
from dotenv import load_dotenv
from langchain_google_genai import ChatGoogleGenerativeAI
from claude_agent_sdk import query, ClaudeAgentOptions, ResultMessage

load_dotenv()


async def check_gemini():
    llm = ChatGoogleGenerativeAI(
        model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
        temperature=0,
    )
    res = await llm.ainvoke("Reply with exactly: GEMINI_OK")
    print(f"[1/5 Gemini]       {str(res.content).strip()}")


async def check_claude():
    options = ClaudeAgentOptions(
        allowed_tools=[],
        permission_mode="dontAsk",
        setting_sources=[],
        max_turns=1,
        max_budget_usd=0.05,
    )
    text, cost = "", 0.0
    async for msg in query(prompt="Reply with exactly: CLAUDE_OK", options=options):
        if hasattr(msg, "result") and getattr(msg, "result"):
            text = str(getattr(msg, "result"))
        if hasattr(msg, "total_cost_usd") and getattr(msg, "total_cost_usd") is not None:
            cost = float(getattr(msg, "total_cost_usd"))
    print(f"[2/5 Claude SDK]   {text.strip()} (cost: ${cost:.5f})")


def check_github():
    repo = os.environ["TARGET_GITHUB_REPO"]
    res = subprocess.run(
        ["gh", "repo", "view", repo, "--json", "nameWithOwner,defaultBranchRef"],
        capture_output=True,
        text=True,
        check=True,
    )
    print(f"[3/5 GitHub CLI]   {res.stdout.strip()}")


def check_local_repo():
    repo_path = Path(os.environ["TARGET_REPO_PATH"])
    if not (repo_path / ".git").exists():
        raise FileNotFoundError(f".git not found at {repo_path}")
    res = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=repo_path,
        capture_output=True,
        text=True,
        check=True,
    )
    print(f"[4/5 Target Repo]  OK (branch: {res.stdout.strip()}, path: {repo_path})")


async def check_webhook():
    url = os.getenv("NOTIFY_WEBHOOK_URL", "").strip()
    if not url or "여기에" in url:
        print("[5/5 Webhook]      SKIPPED (URL 미입력)")
        return
    payload = (
        {"content": "Phase 1 헬스체크 통과: Auto-Dev Orchestrator 준비 완료"}
        if "discord.com" in url
        else {"text": "Phase 1 헬스체크 통과: Auto-Dev Orchestrator 준비 완료"}
    )
    async with httpx.AsyncClient(timeout=10) as client:
        r = await client.post(url, json=payload)
        r.raise_for_status()
    print(f"[5/5 Webhook]      HTTP {r.status_code} OK")


async def main():
    await check_gemini()
    await check_claude()
    check_github()
    check_local_repo()
    await check_webhook()
    print("\n>>> Phase 1 전체 검증 통과! Phase 2로 넘어갈 준비가 되었습니다.")


if __name__ == "__main__":
    asyncio.run(main())
