"""Division colours: the contrast rule and the CSS variables templates use."""

from __future__ import annotations

import re
from dataclasses import dataclass

from django.core.exceptions import ValidationError

HEX_COLOR = re.compile(r'#[0-9A-Fa-f]{6}')
MIN_CONTRAST = 4.5
WHITE = '#FFFFFF'
# The text colours of public.css that pages put on a tint, next to the division's main colour.
TEXT_ON_TINT = {'--mt-heading': '#12222E', '--mt-text': '#2A3B47', '--mt-muted': '#4E5F6B'}
# Dark panels in the design are the main colour with about 40% of its light removed.
DEEP_FACTOR = 0.6


def validate_hex_color(value: str) -> None:
    if not HEX_COLOR.fullmatch(value or ''):
        raise ValidationError('Enter a colour as # and six digits or letters A to F, for example #0B6668.')


def _channels(color: str) -> list[int]:
    return [int(color[i:i + 2], 16) for i in (1, 3, 5)]


def _luminance(color: str) -> float:
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in (v / 255 for v in _channels(color))]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast_ratio(first: str, second: str) -> float:
    """WCAG 2 contrast ratio, from 1 (identical) to 21 (black on white)."""
    lighter, darker = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def tint_is_readable(color_main: str, color_tint: str) -> bool:
    """Whether every text colour used on the tint can be read there."""
    return all(contrast_ratio(text, color_tint) >= MIN_CONTRAST for text in (color_main, *TEXT_ON_TINT.values()))


def validate_white_text_contrast(value: str) -> None:
    if HEX_COLOR.fullmatch(value or '') and contrast_ratio(value, WHITE) < MIN_CONTRAST:
        raise ValidationError(
            'White text on this colour is too hard to read (contrast %(ratio)s to 1, at least 4.5 to 1 is '
            'needed). Choose a darker colour.',
            # Rounded down, so a refused colour never shows as 4.5.
            params={'ratio': int(contrast_ratio(value, WHITE) * 100) / 100},
        )


@dataclass(frozen=True)
class DivisionTheme:
    """How a division looks. Built from the colours stored on ``Division``; it has no table of its own."""

    color_main: str
    color_tint: str
    motif: str

    @property
    def color_deep(self) -> str:
        return '#' + ''.join(f'{int(c * DEEP_FACTOR):02X}' for c in _channels(self.color_main))

    @property
    def css_variables(self) -> str:
        """
        Declarations for a ``:root`` rule.

        The colours are checked again here because this text goes inside a style element, and a row can be
        written without passing the admin form. A bad colour gives no variables, so the page keeps the
        group colours from ``multition.css``.
        """
        if not (HEX_COLOR.fullmatch(self.color_main) and HEX_COLOR.fullmatch(self.color_tint)):
            return ''
        return (
            f'--division: {self.color_main}; --division-tint: {self.color_tint}; '
            f'--division-deep: {self.color_deep}; --division-on: {WHITE};'
        )
