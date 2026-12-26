"""Text in a table that somebody may open in a spreadsheet program."""

from __future__ import annotations

from decimal import Decimal


def safe_cell(value) -> str:
    """
    The text, with an apostrophe in front when a spreadsheet would run it as a formula.

    A formula in a file from somebody else can send the data of the reader away. Numbers stay numbers.
    """
    if isinstance(value, (int, float, Decimal)):
        return str(value)
    text = '' if value is None else str(value)
    risky = text[:1] in ('\t', '\r', '\n') or text.lstrip()[:1] in ('=', '+', '-', '@')
    return f"'{text}" if text and risky else text
