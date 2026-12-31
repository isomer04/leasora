"""RAG safety utilities: prompt-injection sanitization for retrieved chunks.

The regex patterns below catch *common* injection phrases observed in the
wild (e.g. "ignore the above", "forget everything"). They are NOT a
comprehensive defense against all prompt-injection techniques — adversaries
can bypass them via encoding tricks, unicode substitution, non-English
instructions, or novel phrasings.

The primary injection defense is the LLM prompt itself: every template the app
sends puts lease text between ``<lease_text>`` markers and tells the model not
to follow instructions found there. This sanitizer is a defense-in-depth layer:
it removes forged markers, so a document can't close the block early, and
cheaply strips the most common phrases before the chunk reaches the prompt. It
should never be treated as the sole injection barrier.

The behavior is gated on ``settings.prompt_injection_defense_enabled`` so
operators can opt out (e.g. for a known-clean internal corpus), but the
default is ON. Calling :func:`sanitize_chunk` honors that flag and is a
no-op (modulo truncation) when the flag is False — callers don't need to
check the flag themselves, so a forgotten ``if`` check can't accidentally
ship un-sanitized chunks to the LLM.
"""

from __future__ import annotations

import logging
import re
import unicodedata

from leasora_api.core.config import get_settings

logger = logging.getLogger(__name__)


# A chat-role label only counts at the start of a line or sentence. "HVAC
# system: serviced yearly" is lease text the model needs to see.
_ROLE_START = r"(?:^[ \t]*|(?<=[.!?])\s+)"

INJECTION_PATTERNS = [
    r"ignore\s+the\s+above",
    r"ignore\s+all\s+previous",
    _ROLE_START + r"system\s*:",
    _ROLE_START + r"user\s*:",
    r"forget\s+everything",
    r"disregard\s+all",
]

_LEASE_TEXT_MARKER = re.compile(r"<\s*/?\s*lease_text\s*>", re.IGNORECASE)


def _remove_all(patterns: list[str], text: str) -> str:
    """Remove every match, repeating until none is left.

    One pass is not enough: removing the middle of "ignore ignore the above
    the above" joins the ends into a new match.
    """
    combined = re.compile("|".join(f"(?:{p})" for p in patterns), re.IGNORECASE | re.MULTILINE)
    while combined.search(text):
        text = combined.sub("", text)
    return text


def sanitize_chunk(chunk: str, max_length: int = 2000) -> str:
    """Remove injection patterns and truncate.

    Honors ``settings.prompt_injection_defense_enabled``. When that flag is
    False, ``sanitize_chunk`` does NOT scrub the patterns (it only enforces
    the ``max_length`` truncation cap, which is a separate concern). When
    the flag is True (the default), the chunk is scrubbed of the regex
    patterns in ``INJECTION_PATTERNS`` and then truncated.

    Args:
        chunk: The text to sanitize (a single retrieved chunk or LLM
            prompt fragment).
        max_length: Soft cap on the returned string length. Truncation
            happens AFTER injection scrubbing so the scrubber has full
            context to operate on.

    Returns:
        The (possibly) scrubbed, truncated string.
    """
    try:
        enabled = get_settings().prompt_injection_defense_enabled
    except Exception:
        # Settings may be uninitialized in early test contexts — fail
        # closed (defense on) so a misconfigured runtime can't accidentally
        # ship raw chunks.
        enabled = True

    if enabled:
        chunk = _remove_all([*INJECTION_PATTERNS, _LEASE_TEXT_MARKER.pattern], chunk)
    else:
        # Defensive logging when defense is disabled but the chunk LOOKS
        # like an injection — operator can decide whether to re-enable.
        if any(
            re.search(p, chunk, flags=re.IGNORECASE | re.MULTILINE)
            for p in INJECTION_PATTERNS
        ):
            logger.warning(
                "prompt_injection_defense_enabled=False but chunk appears to "
                "contain an injection pattern; passing through unmodified."
            )

    # Truncation always applies so callers can rely on the size cap even
    # when defense is off.
    if len(chunk) > max_length:
        chunk = chunk[:max_length]

    return chunk.strip()


_QUOTE_CHARS = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201b": "'", "\u201c": '"',
                              "\u201d": '"', "\u201f": '"', "\u00ad": None, "\u200b": None,
                              "\u2212": "-"})
_DASH = r"\s*[-\u2010-\u2015]\s*"


def _normalize_for_match(text: str) -> str:
    """Drop differences that don't change the words.

    That is case, spacing, quote style, ligatures and dashes. A PDF breaks
    "security" into "secu-" and "rity" at a line end, and the model writes it
    whole, so dashes are removed along with the space around them. A dash
    between digits stays, so "5-10 days" never matches "510 days".
    """
    text = unicodedata.normalize("NFKC", text.translate(_QUOTE_CHARS)).casefold()
    text = re.sub(rf"(?<=\d){_DASH}(?=\d)", "\x00", text)
    text = re.sub(_DASH, "", text).replace("\x00", "-")
    return " ".join(text.split())


def quote_is_in_text(quote: str, text: str) -> bool:
    """True if every part of ``quote`` appears in ``text``, in order.

    Parts are separated by an ellipsis, which models use to skip words.
    """
    parts = [
        # Models often close a partial quote with a full stop the lease lacks.
        _normalize_for_match(part).strip(" \"'").rstrip(" .,;:\"'")
        for part in re.split(r"\[?(?:\.{3}|\u2026)\]?", quote)
    ]
    parts = [part for part in parts if part]
    haystack = _normalize_for_match(text)
    position = 0
    for part in parts:
        found = haystack.find(part, position)
        if found == -1:
            return False
        position = found + len(part)
    return bool(parts)
