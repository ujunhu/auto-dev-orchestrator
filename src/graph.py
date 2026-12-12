import os

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph

from src.nodes import (
    ci_verifier_node,
    claude_coder_node,
    escalate_human_node,
    hq_planner_node,
    hq_reviewer_node,
    publish_pr_node,
    setup_worktree_node,
)
from src.state import AgentState


def _max_revisions() -> int:
    return int(os.getenv("MAX_REVISIONS", "2"))


def route_after_coder(state: AgentState) -> str:
    if state.get("status") == "rate_limited":
        return "escalate_human"
    return "ci_verifier"


def route_after_ci(state: AgentState) -> str:
    if state.get("ci_passed"):
        return "hq_reviewer"
    if state.get("revision_count", 0) >= _max_revisions():
        return "escalate_human"
    return "claude_coder"


def route_after_review(state: AgentState) -> str:
    if state.get("review_verdict") == "APPROVE":
        return "publish_pr"
    if state.get("revision_count", 0) >= _max_revisions():
        return "escalate_human"
    return "claude_coder"


def build_graph(checkpointer=None):
    builder = StateGraph(AgentState)

    builder.add_node("setup_worktree", setup_worktree_node)
    builder.add_node("hq_planner", hq_planner_node)
    builder.add_node("claude_coder", claude_coder_node)
    builder.add_node("ci_verifier", ci_verifier_node)
    builder.add_node("hq_reviewer", hq_reviewer_node)
    builder.add_node("publish_pr", publish_pr_node)
    builder.add_node("escalate_human", escalate_human_node)

    builder.add_edge(START, "setup_worktree")
    builder.add_edge("setup_worktree", "hq_planner")
    builder.add_edge("hq_planner", "claude_coder")

    builder.add_conditional_edges(
        "claude_coder",
        route_after_coder,
        {"ci_verifier": "ci_verifier", "escalate_human": "escalate_human"},
    )
    builder.add_conditional_edges(
        "ci_verifier",
        route_after_ci,
        {
            "hq_reviewer": "hq_reviewer",
            "claude_coder": "claude_coder",
            "escalate_human": "escalate_human",
        },
    )
    builder.add_conditional_edges(
        "hq_reviewer",
        route_after_review,
        {
            "publish_pr": "publish_pr",
            "claude_coder": "claude_coder",
            "escalate_human": "escalate_human",
        },
    )

    builder.add_edge("publish_pr", END)
    builder.add_edge("escalate_human", END)

    return builder.compile(checkpointer=checkpointer)


def get_checkpointer(db_path: str = "checkpoints.db"):
    return AsyncSqliteSaver.from_conn_string(db_path)
