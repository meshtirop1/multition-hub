"""Safe semantic CMS text renderer (zero <div> tags, zero raw HTML injection)."""

import re

from django import template
from django.utils.html import escape
from django.utils.safestring import mark_safe

register = template.Library()

_BOLD_RE = re.compile(r'\*\*(.+?)\*\*')
_CODE_RE = re.compile(r'`([^`]+)`')
_EMAIL_RE = re.compile(r'(?<!mailto:)([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})')
_URL_RE = re.compile(r'(https?://[^\s<)]+)')
_ORDERED_LINE_RE = re.compile(r'^\d+\.\s+(.*)$')


def _substitute_site_tokens(text: str, site_dict: dict | None = None) -> str:
    if not text or not site_dict:
        return text
    replacements = {
        '{{COMPANY_NAME}}': site_dict.get('COMPANY_NAME', 'Multition Health Tech'),
        '{{MASTHEAD_SUBTITLE}}': site_dict.get('MASTHEAD_SUBTITLE', ''),
        '{{TAGLINE}}': site_dict.get('TAGLINE', ''),
        '{{DOMAIN}}': site_dict.get('DOMAIN', 'multition.com'),
        '{{LOCATION}}': site_dict.get('LOCATION', 'Nairobi, Kenya'),
        '{{CONTACT_EMAIL}}': site_dict.get('CONTACT_EMAIL', 'contact@multition.com'),
        '{{PRIVACY_EMAIL}}': site_dict.get('PRIVACY_EMAIL', 'privacy@multition.com'),
    }
    for token, val in replacements.items():
        if token in text:
            text = text.replace(token, str(val))
    return text


def _format_inline(raw_line: str, site_dict: dict | None = None) -> str:
    substituted = _substitute_site_tokens(raw_line, site_dict)
    escaped = escape(substituted)
    escaped = _CODE_RE.sub(r'<code>\1</code>', escaped)
    escaped = _BOLD_RE.sub(r'<strong>\1</strong>', escaped)
    escaped = _URL_RE.sub(r'<a href="\1" rel="noopener noreferrer" target="_blank">\1</a>', escaped)
    escaped = _EMAIL_RE.sub(r'<a href="mailto:\1">\1</a>', escaped)
    return escaped


def _render_table(lines: list[str], site_dict: dict | None = None) -> str:
    rows = []
    for line in lines:
        stripped = line.strip()
        if not stripped.startswith('|'):
            continue
        cells = [c.strip() for c in stripped.strip('|').split('|')]
        # Skip markdown separator rows like | --- | --- |
        if all(re.match(r'^:?-{2,}:?$', c.replace(' ', '')) for c in cells if c != ''):
            continue
        rows.append(cells)

    if not rows:
        return ''

    header = rows[0]
    body_rows = rows[1:]
    thead_html = ''.join(f'<th>{_format_inline(c, site_dict)}</th>' for c in header)
    tbody_parts = []
    for row in body_rows:
        tds = ''.join(f'<td>{_format_inline(c, site_dict)}</td>' for c in row)
        tbody_parts.append(f'<tr>{tds}</tr>')
    tbody_html = ''.join(tbody_parts)
    label = escape(f"Table: {', '.join(header)}")
    return (
        # Wide tables scroll inside this box, so it has a name and can be reached with the keyboard.
        f'<figure class="table-wrap" role="region" tabindex="0" aria-label="{label}">'
        '<table class="data-table">'
        f'<thead><tr>{thead_html}</tr></thead>'
        f'<tbody>{tbody_html}</tbody>'
        '</table>'
        '</figure>'
    )


@register.filter(name='render_cms_inline')
def render_cms_inline(value, site_dict=None):
    """Render single-line or short text with safe bold/code/token support."""
    if not value:
        return ''
    return mark_safe(_format_inline(str(value), site_dict))


@register.filter(name='render_cms_body')
def render_cms_body(value, site_dict=None):
    """Render structured plain text from Django Admin into clean semantic HTML (no <div> tags)."""
    if not value:
        return ''

    normalized = str(value).replace('\r\n', '\n').replace('\r', '\n').strip()
    if not normalized:
        return ''

    blocks = re.split(r'\n{2,}', normalized)
    html_parts = []

    for block in blocks:
        lines = [line.rstrip() for line in block.split('\n') if line.strip()]
        if not lines:
            continue

        # Pipe table block
        if all(line.lstrip().startswith('|') for line in lines) and len(lines) >= 2:
            table_html = _render_table(lines, site_dict)
            if table_html:
                html_parts.append(table_html)
            continue

        # Unordered bullet list
        if all(line.lstrip().startswith('- ') for line in lines):
            items = ''.join(
                f'<li>{_format_inline(line.lstrip()[2:].strip(), site_dict)}</li>'
                for line in lines
            )
            html_parts.append(f'<ul class="trad-bullets">{items}</ul>')
            continue

        # Ordered numbered list
        if all(_ORDERED_LINE_RE.match(line.lstrip()) for line in lines):
            items = ''.join(
                f'<li>{_format_inline(_ORDERED_LINE_RE.match(line.lstrip()).group(1).strip(), site_dict)}</li>'
                for line in lines
            )
            html_parts.append(f'<ol class="trad-ordered-list">{items}</ol>')
            continue

        # Standard paragraph (preserve intentional single line breaks with <br>)
        para_html = '<br>'.join(_format_inline(line.strip(), site_dict) for line in lines)
        html_parts.append(f'<p>{para_html}</p>')

    return mark_safe('\n'.join(html_parts))
