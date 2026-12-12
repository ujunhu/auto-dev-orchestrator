from typing import TypedDict


class AgentState(TypedDict):
    issue_number: int
    issue_title: str
    issue_body: str
    branch_name: str
    worktree_path: str
    spec_md: str
    ci_passed: bool
    ci_logs: str
    git_diff: str
    review_verdict: str       # "APPROVE" | "REVISE"
    review_feedback: str
    revision_count: int
    pr_url: str
    status: str               # "running" | "pr_ready" | "needs_human" | "rate_limited"
    error: str


class EpicTask(TypedDict):
    id: int
    title: str
    description: str


class EpicState(TypedDict):
    epic_id: str
    prd_path: str
    prd_content: str
    branch_name: str
    worktree_path: str
    tasks: list[EpicTask]
    current_task_index: int
    completed_tasks: list[dict]
    spec_md: str
    ci_passed: bool
    ci_logs: str
    git_diff: str
    review_verdict: str
    review_feedback: str
    revision_count: int
    pr_url: str
    status: str               # "running" | "pr_ready" | "needs_human" | "rate_limited"
    error: str
