from unittest.mock import MagicMock, patch

from src.nodes import _extract_text, _get_gemini


def test_extract_text_from_plain_string():
    assert _extract_text("hello") == "hello"


def test_extract_text_strips_whitespace():
    assert _extract_text("  hi\n") == "hi"


def test_extract_text_joins_text_blocks():
    content = [
        {"type": "text", "text": "line 1"},
        {"type": "text", "text": "line 2"},
    ]
    assert _extract_text(content) == "line 1\nline 2"


def test_extract_text_ignores_non_text_blocks():
    content = [
        {"type": "image", "url": "http://example.com/a.png"},
        {"type": "text", "text": "visible"},
    ]
    assert _extract_text(content) == "visible"


def test_extract_text_fallback_for_other_types():
    assert _extract_text(42) == "42"


@patch("src.nodes.ChatGoogleGenerativeAI")
def test_get_gemini_wraps_fallback_when_distinct(mock_chat, monkeypatch):
    monkeypatch.setenv("GEMINI_MODEL", "primary-model")
    monkeypatch.setenv("GEMINI_FALLBACK_MODEL", "fallback-model")

    primary = MagicMock(name="primary")
    primary.with_fallbacks.return_value = "wrapped"
    fallback = MagicMock(name="fallback")
    mock_chat.side_effect = [primary, fallback]

    result = _get_gemini()

    assert mock_chat.call_count == 2
    mock_chat.assert_any_call(model="primary-model", max_retries=2)
    mock_chat.assert_any_call(model="fallback-model", max_retries=2)
    primary.with_fallbacks.assert_called_once_with([fallback])
    assert result == "wrapped"


@patch("src.nodes.ChatGoogleGenerativeAI")
def test_get_gemini_returns_primary_when_fallback_matches(mock_chat, monkeypatch):
    monkeypatch.setenv("GEMINI_MODEL", "same-model")
    monkeypatch.setenv("GEMINI_FALLBACK_MODEL", "same-model")

    primary = MagicMock(name="primary")
    mock_chat.return_value = primary

    result = _get_gemini()

    assert mock_chat.call_count == 1
    assert result is primary
    primary.with_fallbacks.assert_not_called()


@patch("src.nodes.ChatGoogleGenerativeAI")
def test_get_gemini_returns_primary_when_fallback_empty(mock_chat, monkeypatch):
    monkeypatch.setenv("GEMINI_MODEL", "primary-model")
    monkeypatch.setenv("GEMINI_FALLBACK_MODEL", "")

    primary = MagicMock(name="primary")
    mock_chat.return_value = primary

    result = _get_gemini()

    assert mock_chat.call_count == 1
    assert result is primary
