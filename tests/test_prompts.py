from src.prompts import (
    HQ_ARCHITECT_SYSTEM,
    HQ_PLANNER_SYSTEM,
    HQ_REVIEWER_SYSTEM,
    build_architect_prompt,
    build_coder_prompt,
    build_epic_task_planner_prompt,
    build_planner_prompt,
    build_reviewer_prompt,
)


def test_planner_prompt_includes_all_inputs():
    out = build_planner_prompt(42, "Fix login bug", "Users cannot log in", "src/auth.ts\nsrc/api.ts")
    assert "#42" in out
    assert "Fix login bug" in out
    assert "Users cannot log in" in out
    assert "src/auth.ts" in out
    assert "SPEC.md" in out


def test_planner_prompt_handles_empty_body():
    out = build_planner_prompt(1, "title", "", "tree")
    assert "No additional description" in out


def test_coder_prompt_base_has_rules_and_no_push():
    out = build_coder_prompt()
    assert "SPEC.md" in out
    assert "git push" in out
    assert "lint" in out


def test_coder_prompt_appends_feedback():
    out = build_coder_prompt(ci_logs="[FAIL] npm run lint", review_feedback="Add missing null check")
    assert "[FAIL] npm run lint" in out
    assert "Add missing null check" in out


def test_coder_prompt_omits_feedback_section_when_empty():
    out = build_coder_prompt()
    assert "previous iteration" not in out


def test_reviewer_prompt_includes_spec_ci_diff():
    out = build_reviewer_prompt("spec body", "ci summary", "diff body")
    assert "spec body" in out
    assert "ci summary" in out
    assert "diff body" in out


def test_reviewer_prompt_truncates_large_diffs():
    huge_diff = "X" * 50_000
    out = build_reviewer_prompt("spec", "ci", huge_diff)
    # The truncation happens at 25000 chars of the diff section
    assert out.count("X") == 25_000


def test_architect_prompt_includes_prd_and_tree():
    out = build_architect_prompt("PRD.md", "Build an app", "src/\ntests/")
    assert "PRD.md" in out
    assert "Build an app" in out
    assert "src/" in out
    assert "JSON array" in out


def test_epic_task_planner_prompt_lists_completed_tasks():
    task = {"id": 2, "title": "Add API endpoint", "description": "POST /users"}
    completed = [{"id": 1, "title": "Set up schema"}]
    out = build_epic_task_planner_prompt(
        epic_id="E1",
        task_index=1,
        total_tasks=3,
        task=task,
        completed_tasks=completed,
        prd_content="PRD body",
        repo_tree="tree",
    )
    assert "Epic ID: E1" in out
    assert "Task 2 of 3" in out
    assert "Add API endpoint" in out
    assert "POST /users" in out
    assert "Task 1: Set up schema" in out


def test_epic_task_planner_prompt_handles_no_completed_tasks():
    out = build_epic_task_planner_prompt(
        epic_id="E1",
        task_index=0,
        total_tasks=4,
        task={"id": 1, "title": "t", "description": "d"},
        completed_tasks=[],
        prd_content="PRD",
        repo_tree="tree",
    )
    assert "first task" in out


def test_system_prompts_are_english_and_nonempty():
    for sys_prompt in (HQ_PLANNER_SYSTEM, HQ_REVIEWER_SYSTEM, HQ_ARCHITECT_SYSTEM):
        assert isinstance(sys_prompt, str)
        assert len(sys_prompt) > 50
