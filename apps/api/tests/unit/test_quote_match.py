"""A real quote must match despite PDF layout; a changed one must not."""

import pytest

from leasora_api.services.rag.safety import quote_is_in_text

LEASE = (
    "The secu-\nrity deposit shall be re-\nturned within twenty-\none (21) days after the "
    "\ufb01nal move\u00adout, or sooner. Pets are not\nallowed. Late fee\u2014$75. "
    "Notice is 5-10 days. O\ufb03ce hours are posted."
)


@pytest.mark.parametrize(
    "quote",
    [
        "The security deposit shall be returned",
        "returned within twenty-one (21) days after the final moveout.",
        "Pets are not allowed",
        "Late fee - $75",
        "Late fee \u2013 $75",
        "Notice is 5\u201310 days",
        "Office hours",
        "The security deposit ... office hours are posted.",
    ],
)
def test_layout_differences_are_accepted(quote: str) -> None:
    assert quote_is_in_text(quote, LEASE)


@pytest.mark.parametrize(
    "quote",
    [
        "Pets are allowed",
        "Late fee - $750",
        "Notice is 510 days",
        "returned within thirty (30) days",
        "office hours ... security deposit",
        "...",
        "\u2014",
        "",
    ],
)
def test_changed_or_empty_quotes_are_rejected(quote: str) -> None:
    assert not quote_is_in_text(quote, LEASE)
