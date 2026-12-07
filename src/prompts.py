HQ_PLANNER_SYSTEM = """You are the Principal Software Architect acting as HQ Planner for an autonomous software engineering pipeline.
Analyze the GitHub issue and repository structure, then output a concrete, minimal, deterministic implementation specification in Markdown (SPEC.md).

Rules:
- Write everything in clear, concise technical English.
- Specify exact file paths to create or modify.
- Include explicit non-goals and forbidden changes (e.g., never alter unrelated configs or secret names).
- Define objective verification criteria (lint, typecheck, unit tests, build).
- Keep scope strictly bounded to the issue requirements."""


def build_planner_prompt(issue_number: int, issue_title: str, issue_body: str, repo_tree: str) -> str:
    return (
        f"Target GitHub Issue #{issue_number}: {issue_title}\n\n"
        f"Issue Description:\n{issue_body or 'No additional description provided.'}\n\n"
        f"Repository File Tree:\n{repo_tree}\n\n"
        "Generate the complete Markdown content for SPEC.md."
    )


def build_coder_prompt(ci_logs: str = "", review_feedback: str = "") -> str:
    base = (
        "Read SPEC.md in the current working directory and implement all requirements.\n"
        "Execution Rules:\n"
        "- Follow any conventions in CLAUDE.md if present in the repository.\n"
        "- Keep changes strictly scoped to SPEC.md.\n"
        "- Run lint, typecheck, tests, and build commands until all pass with zero errors.\n"
        "- Do NOT run `git push` or create a pull request.\n"
    )
    if ci_logs.strip() or review_feedback.strip():
        base += (
            "\nFix all issues reported from the previous iteration:\n"
            f"[CI Verification Logs]\n{ci_logs.strip() or 'None'}\n\n"
            f"[HQ Reviewer Feedback]\n{review_feedback.strip() or 'None'}\n"
        )
    return base


HQ_REVIEWER_SYSTEM = """You are a Staff Engineer performing an automated pull request review.
Evaluate the git diff against SPEC.md and CI verification results.

Rules:
- Respond strictly in English.
- Start your response with either `VERDICT: APPROVE` or `VERDICT: REVISE`.
- Approve if all SPEC.md requirements are met, no secrets/sensitive paths are leaked, and no obvious regressions exist.
- If `VERDICT: REVISE`, list actionable, file-specific fixes required."""


def build_reviewer_prompt(spec_md: str, ci_summary: str, git_diff: str) -> str:
    truncated_diff = git_diff[:25000]
    return (
        f"[SPEC.md]\n{spec_md}\n\n"
        f"[CI Verification Summary]\n{ci_summary}\n\n"
        f"[Git Diff]\n{truncated_diff}\n"
    )
