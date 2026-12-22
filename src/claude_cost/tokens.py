"""Token estimator (ADR-0016): characters to tokens at a fixed rate per tokenizer and kind of text.
The only place that knows the rates and the tokenizer cutover. Every figure built on it is an
Estimated figure."""
import re
from functools import lru_cache
from typing import Literal

Kind = Literal["startup", "result", "name"]

# characters per token; "name" is the name of a deferred tool, which breaks into shorter tokens
NEWER_RATES = {"startup": 2.8, "result": 2.5, "name": 1.7}  # Claude 4.7 and later
OLDER_RATES = {"startup": 3.6, "result": 3.6, "name": 2.55}  # model versions below 4.7

_VERSION_AFTER_FAMILY = re.compile(r"claude-(?:opus|sonnet|haiku)-(\d+)(?:-(\d{1,2})(?!\d))?")
_VERSION_BEFORE_FAMILY = re.compile(r"claude-(\d+)(?:-(\d{1,2}))?-(?:opus|sonnet|haiku)")
NEWER_FROM = (4, 7)


def fingerprint() -> str:
    """Identifies the rates in effect: stored figures built on them (ADR-0019) are stale when it changes."""
    return repr((sorted(NEWER_RATES.items()), sorted(OLDER_RATES.items()), NEWER_FROM))


def _version(model: str) -> tuple[int, int] | None:
    m = _VERSION_AFTER_FAMILY.match(model) or _VERSION_BEFORE_FAMILY.match(model)
    return (int(m.group(1)), int(m.group(2) or 0)) if m else None


@lru_cache(maxsize=256)  # asked once per item, for a handful of models
def is_older(model: str) -> bool:
    v = _version(model)
    return v is not None and v < NEWER_FROM


def chars_per_token(model: str, kind: Kind) -> float:
    return (OLDER_RATES if is_older(model) else NEWER_RATES)[kind]


def estimate_tokens(chars: int, model: str, kind: Kind) -> int:
    return round(chars / chars_per_token(model, kind))
