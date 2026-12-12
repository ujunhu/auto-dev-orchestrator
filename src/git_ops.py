import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

# Matches Conventional Commits prefixes like `feat:`, `fix(scope):`, `CHORE!:`
_CONVENTIONAL_PREFIX = re.compile(
    r"^(feat|fix|chore|refactor|docs|test|build|ci|perf|style|revert)"
    r"(\([^)]+\))?!?:\s*",
    re.IGNORECASE,
)


def _strip_conventional_prefix(title: str) -> str:
    return _CONVENTIONAL_PREFIX.sub("", title).strip()


@dataclass
class WorktreeContext:
    issue_number: int
    branch_name: str
    worktree_path: Path


def _run(cmd: list[str], cwd: Path, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=check)


def get_repo_tree(repo_path: Path, max_lines: int = 200) -> str:
    res = _run(["git", "ls-files"], cwd=repo_path)
    lines = res.stdout.strip().splitlines()[:max_lines]
    return "\n".join(lines)


def create_isolated_worktree(issue_number: int) -> WorktreeContext:
    repo_path = Path(os.environ["TARGET_REPO_PATH"]).resolve()
    worktree_root = Path(os.environ["WORKTREE_ROOT"]).resolve()
    worktree_root.mkdir(parents=True, exist_ok=True)

    branch_name = f"agent/issue-{issue_number}"
    worktree_path = worktree_root / f"issue-{issue_number}"

    # Sync latest origin/main safely without touching local working tree
    _run(["git", "fetch", "origin", "main"], cwd=repo_path)

    # Clean up stale worktree/branch if re-running the same issue
    if worktree_path.exists():
        _run(["git", "worktree", "remove", "--force", str(worktree_path)], cwd=repo_path, check=False)
        shutil.rmtree(worktree_path, ignore_errors=True)
    _run(["git", "branch", "-D", branch_name], cwd=repo_path, check=False)

    # Create fresh isolated worktree from origin/main
    _run(
        ["git", "worktree", "add", "-b", branch_name, str(worktree_path), "origin/main"],
        cwd=repo_path,
    )

    # Copy gitignored env files so build/tests work inside the worktree
    for env_name in (".env", ".env.local", ".env.development.local"):
        src_env = repo_path / env_name
        if src_env.exists():
            shutil.copy2(src_env, worktree_path / env_name)

    # Link or install dependencies if package.json exists
    if (worktree_path / "package.json").exists() and not (worktree_path / "node_modules").exists():
        if (repo_path / "node_modules").exists():
            os.symlink(repo_path / "node_modules", worktree_path / "node_modules")
        else:
            _run(["npm", "ci"], cwd=worktree_path)

    return WorktreeContext(
        issue_number=issue_number,
        branch_name=branch_name,
        worktree_path=worktree_path,
    )


def collect_full_diff(worktree_path: Path) -> str:
    # Remove temporary agent instruction files before diffing
    for temp_file in ("SPEC.md", "FEEDBACK.md"):
        p = worktree_path / temp_file
        if p.exists():
            p.unlink()

    # Stage intent-to-add for untracked files so `git diff` includes new files
    _run(["git", "add", "-N", "."], cwd=worktree_path)
    diff = _run(["git", "diff", "HEAD"], cwd=worktree_path).stdout
    _run(["git", "reset"], cwd=worktree_path)
    return diff


def commit_push_and_create_pr(
    ctx: WorktreeContext,
    issue_title: str,
    review_summary: str,
) -> str:
    repo_slug = os.environ["TARGET_GITHUB_REPO"]

    for temp_file in ("SPEC.md", "FEEDBACK.md"):
        p = ctx.worktree_path / temp_file
        if p.exists():
            p.unlink()

    _run(["git", "add", "-A"], cwd=ctx.worktree_path)
    status = _run(["git", "status", "--porcelain"], cwd=ctx.worktree_path).stdout.strip()
    if not status:
        raise RuntimeError("No file changes detected to commit.")

    commit_msg = f"feat: {_strip_conventional_prefix(issue_title)} (#{ctx.issue_number})"
    _run(["git", "commit", "-m", commit_msg], cwd=ctx.worktree_path)
    _run(["git", "push", "-u", "origin", ctx.branch_name, "--force"], cwd=ctx.worktree_path)

    pr_body = (
        f"Closes #{ctx.issue_number}\n\n"
        f"## Automated Review Summary\n{review_summary}\n"
    )
    res = _run(
        [
            "gh", "pr", "create",
            "--repo", repo_slug,
            "--head", ctx.branch_name,
            "--base", "main",
            "--draft",
            "--title", commit_msg,
            "--body", pr_body,
        ],
        cwd=ctx.worktree_path,
    )
    return res.stdout.strip()


def cleanup_worktree(ctx: WorktreeContext) -> None:
    repo_path = Path(os.environ["TARGET_REPO_PATH"]).resolve()
    _run(["git", "worktree", "remove", "--force", str(ctx.worktree_path)], cwd=repo_path, check=False)
    shutil.rmtree(ctx.worktree_path, ignore_errors=True)


@dataclass
class EpicWorktreeContext:
    epic_id: str
    branch_name: str
    worktree_path: Path


def create_epic_worktree(epic_id: str, prd_path: str, resume: bool = False) -> EpicWorktreeContext:
    repo_path = Path(os.environ["TARGET_REPO_PATH"]).resolve()
    worktree_root = Path(os.environ["WORKTREE_ROOT"]).resolve()
    worktree_root.mkdir(parents=True, exist_ok=True)

    branch_name = f"epic/{epic_id}"
    worktree_path = worktree_root / f"epic-{epic_id}"

    if resume and worktree_path.exists():
        return EpicWorktreeContext(
            epic_id=epic_id,
            branch_name=branch_name,
            worktree_path=worktree_path,
        )

    _run(["git", "fetch", "origin", "main"], cwd=repo_path)

    if worktree_path.exists():
        _run(["git", "worktree", "remove", "--force", str(worktree_path)], cwd=repo_path, check=False)
        shutil.rmtree(worktree_path, ignore_errors=True)
    _run(["git", "branch", "-D", branch_name], cwd=repo_path, check=False)

    _run(
        ["git", "worktree", "add", "-b", branch_name, str(worktree_path), "origin/main"],
        cwd=repo_path,
    )

    for env_name in (".env", ".env.local", ".env.development.local"):
        src_env = repo_path / env_name
        if src_env.exists():
            shutil.copy2(src_env, worktree_path / env_name)

    # Ensure PRD file is available even if created locally before pushing main
    target_prd = worktree_path / prd_path
    local_prd = repo_path / prd_path
    if not target_prd.exists() and local_prd.exists():
        target_prd.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(local_prd, target_prd)

    if (worktree_path / "package.json").exists() and not (worktree_path / "node_modules").exists():
        if (repo_path / "node_modules").exists():
            os.symlink(repo_path / "node_modules", worktree_path / "node_modules")
        else:
            _run(["npm", "ci"], cwd=worktree_path)

    return EpicWorktreeContext(
        epic_id=epic_id,
        branch_name=branch_name,
        worktree_path=worktree_path,
    )


def commit_epic_task(worktree_path: Path, task_index: int, total_tasks: int, task_title: str) -> str:
    for temp_file in ("SPEC.md", "FEEDBACK.md"):
        p = worktree_path / temp_file
        if p.exists():
            p.unlink()

    _run(["git", "add", "-A"], cwd=worktree_path)
    status = _run(["git", "status", "--porcelain"], cwd=worktree_path).stdout.strip()
    if not status:
        raise RuntimeError(f"No file changes detected to commit for task {task_index + 1}.")

    clean_title = _strip_conventional_prefix(task_title)
    commit_msg = f"feat(epic): [{task_index + 1}/{total_tasks}] {clean_title}"
    _run(["git", "commit", "-m", commit_msg], cwd=worktree_path)
    return commit_msg


def push_and_create_epic_pr(
    ctx: EpicWorktreeContext,
    prd_path: str,
    completed_tasks: list[dict],
) -> str:
    repo_slug = os.environ["TARGET_GITHUB_REPO"]

    for temp_file in ("SPEC.md", "FEEDBACK.md"):
        p = ctx.worktree_path / temp_file
        if p.exists():
            p.unlink()

    _run(["git", "push", "-u", "origin", ctx.branch_name, "--force"], cwd=ctx.worktree_path)

    task_lines = "\n".join(
        f"- [x] **Task {t['id']}**: {t['title']}" for t in completed_tasks
    )
    pr_title = f"feat: implement {ctx.epic_id} ({len(completed_tasks)} autonomous tasks)"
    pr_body = (
        f"Autonomous multi-task implementation generated from `{prd_path}`.\n\n"
        f"## Completed Tasks\n{task_lines}\n"
    )
    res = _run(
        [
            "gh", "pr", "create",
            "--repo", repo_slug,
            "--head", ctx.branch_name,
            "--base", "main",
            "--draft",
            "--title", pr_title,
            "--body", pr_body,
        ],
        cwd=ctx.worktree_path,
    )
    return res.stdout.strip()


def cleanup_epic_worktree(ctx: EpicWorktreeContext) -> None:
    repo_path = Path(os.environ["TARGET_REPO_PATH"]).resolve()
    _run(["git", "worktree", "remove", "--force", str(ctx.worktree_path)], cwd=repo_path, check=False)
    shutil.rmtree(ctx.worktree_path, ignore_errors=True)
