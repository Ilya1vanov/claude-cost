"""Direct tests of the token estimator (ADR-0016): rates per tokenizer and kind of text."""
import pytest

from claude_cost.tokens import estimate_tokens


@pytest.mark.parametrize("model, kind, expected", [
    ("claude-opus-5-5", "startup", 10_000),    # newer tokenizer: 2.8 characters per token
    ("claude-opus-5-5", "result", 11_200),     # newer tokenizer: 2.5
    ("claude-opus-4-7", "startup", 10_000),    # 4.7 is the first newer version
    ("claude-sonnet-5-5-20260101", "result", 11_200),
    ("claude-opus-4-6", "startup", 7_778),     # older: 3.6 for both
    ("claude-opus-4-6", "result", 7_778),
    ("claude-sonnet-4-5-20250929", "result", 7_778),
    ("claude-3-5-haiku-20241022", "startup", 7_778),
    ("claude-opus-4-1", "result", 7_778),
    ("some-future-model", "startup", 10_000),  # unknown: newer rates
    ("some-future-model", "result", 11_200),
    ("claude-opus-5-5", "name", 16_471),       # a deferred tool's name: 1.7, older 2.55
    ("claude-opus-4-6", "name", 10_980),
    ("<synthetic>", "result", 11_200),
])
def test_rate_follows_model_and_kind(model, kind, expected):
    assert estimate_tokens(28_000, model, kind) == expected


def test_zero_characters_is_zero_tokens():
    assert estimate_tokens(0, "claude-opus-5-5", "result") == 0
