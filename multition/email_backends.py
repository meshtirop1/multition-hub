"""
Branded email delivery.

Every email the platform sends (receipts, reminders, verification links, notifications, admin alerts)
is written as plain text by the code that sends it. These backends add a branded HTML version on the
way out, so all mail looks consistent without touching each call site:

- the plain-text part is kept exactly as written (screen readers, text-only clients, spam filters);
- an HTML alternative is rendered from templates/emails/branded.html with the Multition header,
  readable paragraphs, clickable links, "Label : value" runs as tables, and a standard footer;
- messages that already carry their own HTML are left alone.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from django.conf import settings
from django.core.mail.backends.console import EmailBackend as ConsoleBackend
from django.core.mail.backends.locmem import EmailBackend as LocmemBackend
from django.core.mail.backends.smtp import EmailBackend as SMTPBackend
from django.template.loader import render_to_string
from django.utils.html import escape, urlize
from django.utils.safestring import mark_safe

URL_RE = re.compile(r'https?://\S+')
LABEL_LINE = re.compile(r'^\s*([A-Za-z][\w /&().-]{0,28}?)\s+:\s(.*)$')
LINK_STYLE = 'style="color:#0B6668;text-decoration:underline;word-break:break-all;" '


def _own_host(host: str) -> bool:
    main = urlsplit(settings.SITE_BASE_URL).hostname or settings.MULTITION_SITE.get('DOMAIN', '')
    journals = settings.JOURNAL_SITES_DOMAIN.partition(':')[0]
    return bool(re.fullmatch(r'[a-z0-9.-]+', host)) and (host == main or bool(journals) and host.endswith(f'.{journals}'))


def _button_address(text: str) -> str:
    """The first address of our own site. An email can quote names and titles, and those must not choose the button."""
    for found in URL_RE.findall(text):
        address = found.rstrip('.,)')
        try:
            if _own_host(urlsplit(address).hostname or ''):
                return address
        except ValueError:  # Not an address at all, such as http://[
            continue
    return ''


def _paragraph(lines: list[str]) -> str:
    linked = urlize(escape('\n'.join(lines)), nofollow=True).replace('<a ', '<a ' + LINK_STYLE)
    return (
        '<p style="margin:0 0 16px;font-size:16px;line-height:1.6;color:#2A3B47;">'
        + linked.replace('\n', '<br>')
        + '</p>'
    )


def _table(rows: list[tuple[str, str]]) -> str:
    cells = ''.join(
        '<tr><td style="padding:7px 14px 7px 0;color:#4E5F6B;white-space:nowrap;vertical-align:top;font-size:14px;">'
        f'{escape(label)}</td><td style="padding:7px 0;color:#12222E;font-weight:bold;font-size:14px;">'
        f'{urlize(escape(value), nofollow=True).replace("<a ", "<a " + LINK_STYLE)}</td></tr>'
        for label, value in rows
    )
    return (
        '<table role="presentation" cellpadding="0" cellspacing="0" style="margin:0 0 18px;width:100%;'
        'border-top:1px solid #D9DDE0;border-bottom:1px solid #D9DDE0;">' + cells + '</table>'
    )


def body_to_html(text: str) -> str:
    """Plain text to safe HTML. All text is escaped before any markup is added."""
    out: list[str] = []
    for block in re.split(r'\n\s*\n', (text or '').strip()):
        pending_text: list[str] = []
        pending_rows: list[tuple[str, str]] = []
        for line in block.split('\n'):
            match = LABEL_LINE.match(line)
            if match:
                if pending_text:
                    out.append(_paragraph(pending_text))
                    pending_text = []
                pending_rows.append((match.group(1).strip(), match.group(2).strip()))
                continue
            if pending_rows:
                out.append(_table(pending_rows))
                pending_rows = []
            if line.strip():
                pending_text.append(line)
        if pending_text:
            out.append(_paragraph(pending_text))
        if pending_rows:
            out.append(_table(pending_rows))
    return ''.join(out)


def render_branded_html(subject: str, body: str) -> str:
    prefix = getattr(settings, 'EMAIL_SUBJECT_PREFIX', '') or ''
    clean_subject = subject[len(prefix):] if prefix and subject.startswith(prefix) else subject
    site = getattr(settings, 'MULTITION_SITE', {})
    return render_to_string(
        'emails/branded.html',
        {
            'subject': clean_subject.strip(),
            'body_html': mark_safe(body_to_html(body or '')),
            'site': site,
            'site_url': (getattr(settings, 'SITE_BASE_URL', '') or f'https://{site.get("DOMAIN", "")}').rstrip('/'),
            'primary_url': _button_address(body or ''),
        },
    )


class BrandedEmailMixin:
    def send_messages(self, email_messages):
        for message in email_messages or []:
            try:
                self._brand(message)
            except Exception:  # noqa: BLE001 - branding must never stop an email from being sent
                pass
        return super().send_messages(email_messages)

    @staticmethod
    def _brand(message):
        if getattr(message, 'content_subtype', 'plain') == 'html' or not hasattr(message, 'attach_alternative'):
            return
        if any(mimetype == 'text/html' for _content, mimetype in getattr(message, 'alternatives', [])):
            return
        message.attach_alternative(render_branded_html(message.subject, message.body), 'text/html')


class BrandedSMTPEmailBackend(BrandedEmailMixin, SMTPBackend):
    pass


class BrandedConsoleEmailBackend(BrandedEmailMixin, ConsoleBackend):
    pass


class BrandedLocmemEmailBackend(BrandedEmailMixin, LocmemBackend):
    pass
