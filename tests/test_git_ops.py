from src.git_ops import _strip_conventional_prefix


def test_strip_plain_feat():
    assert _strip_conventional_prefix("feat: add login") == "add login"


def test_strip_is_case_insensitive():
    assert _strip_conventional_prefix("FIX: bad regex") == "bad regex"


def test_strip_with_scope():
    assert _strip_conventional_prefix("feat(auth): add oauth") == "add oauth"


def test_strip_breaking_change_marker():
    assert _strip_conventional_prefix("feat!: breaking api change") == "breaking api change"


def test_strip_scope_with_breaking():
    assert _strip_conventional_prefix("refactor(core)!: drop python 3.10") == "drop python 3.10"


def test_strip_all_known_types():
    for prefix in ["feat", "fix", "chore", "refactor", "docs", "test", "build", "ci", "perf", "style", "revert"]:
        assert _strip_conventional_prefix(f"{prefix}: body") == "body"


def test_no_prefix_is_passthrough():
    assert _strip_conventional_prefix("add feature") == "add feature"


def test_unknown_prefix_is_passthrough():
    # `release:` is not in the conventional commits spec; leave it intact.
    assert _strip_conventional_prefix("release: v1.0.0") == "release: v1.0.0"


def test_strip_handles_surrounding_whitespace():
    assert _strip_conventional_prefix("  feat:   trimmed  ") == "feat:   trimmed"
    assert _strip_conventional_prefix("feat:   trimmed  ") == "trimmed"
