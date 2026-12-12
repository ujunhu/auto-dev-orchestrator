import os
import subprocess

import httpx


async def send_webhook(message: str) -> None:
    url = os.getenv("NOTIFY_WEBHOOK_URL", "").strip()
    if not url or "여기에" in url:
        return
    payload = {"content": message} if "discord.com" in url else {"text": message}
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            await client.post(url, json=payload)
    except Exception as exc:
        print(f"[notify] Webhook failed: {exc}")


def swap_issue_label(issue_number: int, remove_label: str, add_label: str) -> None:
    repo = os.environ["TARGET_GITHUB_REPO"]
    subprocess.run(
        [
            "gh", "issue", "edit", str(issue_number),
            "--repo", repo,
            "--remove-label", remove_label,
            "--add-label", add_label,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
