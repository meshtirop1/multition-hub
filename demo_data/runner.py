"""
Scenario runner for demo data.

Every workflow is driven through the same views and services a real person uses, with Django's
test client standing in for the browser. That keeps seeded records consistent with what the
application itself produces (state transitions, audit trail, notifications, generated PDFs) instead
of hand-built rows that a page might not expect.

Safety rails, applied for the whole run:
  * outgoing mail is captured in memory, so no demo address is ever emailed;
  * payments run in the local sandbox with any live Paystack key blanked, so no money can move;
  * per-client rate limits are switched off so a burst of seeded requests is not throttled.
"""

from __future__ import annotations

import io
from contextlib import ExitStack
from dataclasses import dataclass, field

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.test.utils import override_settings

DEMO_DOMAIN = "demo.multition.test"


class StepFailed(Exception):
    """A seeded step did not reach the state it was meant to reach."""


class ScenarioClient(Client):
    """Test client that fails loudly on any error response instead of letting a scenario drift."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.last_messages: list[str] = []

    def _set_login_cookies(self, request):
        # Each portal has its own session cookie; the scenarios act in several portals at once.
        from multition.test_runner import set_login_cookies_for_every_portal

        set_login_cookies_for_every_portal(self, request)

    def request(self, **request):
        response = super().request(**request)
        if response.status_code >= 400:
            raise StepFailed(
                f"{request.get('REQUEST_METHOD')} {request.get('PATH_INFO')} returned HTTP {response.status_code}"
            )
        self.last_messages = self._flash_messages(response) or self.last_messages
        return response

    def _flash_messages(self, response) -> list[str]:
        """Messages a view queued for the next page (they explain why an action was refused)."""
        from django.contrib.messages.storage.cookie import CookieStorage

        morsel = response.cookies.get(CookieStorage.cookie_name)
        if not morsel or not morsel.value:
            return []
        try:
            decoded = CookieStorage(request=None)._decode(morsel.value) or []
        except Exception:  # noqa: BLE001 - diagnostics only
            return []
        return [
            f"{m.level_tag}: {m.message}" for m in decoded if hasattr(m, "level_tag")
        ]


@dataclass
class DemoContext:
    """Shared state handed to every scenario."""

    password: str
    stdout: object
    style: object
    users: dict = field(default_factory=dict)
    summary: list = field(default_factory=list)

    def __post_init__(self):
        self.client = ScenarioClient()

    def as_user(self, key: str):
        """Act as the demo account registered under ``key``."""
        self.client.force_login(self.users[key])
        return self.client

    def user(self, key: str):
        return self.users[key]

    def expect(self, condition: bool, message: str):
        if not condition:
            hint = "; ".join(self.client.last_messages[-3:])
            raise StepFailed(
                f"{message}" + (f" (last page said: {hint})" if hint else "")
            )

    def log(self, message: str):
        self.stdout.write(f"  {message}")

    def record(self, area: str, text: str):
        self.summary.append((area, text))


def demo_settings():
    """Settings overrides that make a seed run safe and repeatable."""
    hosts = list(settings.ALLOWED_HOSTS)
    if "testserver" not in hosts and "*" not in hosts:
        hosts.append("testserver")
    stack = ExitStack()
    stack.enter_context(
        override_settings(
            EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
            PUBLISHING_RATE_LIMITS_DISABLED=True,
            PAYSTACK_SECRET_KEY="",
            PAYSTACK_PUBLIC_KEY="",
            PAYSTACK_SANDBOX_ENABLED=True,
            ALLOWED_HOSTS=hosts,
            CELERY_TASK_ALWAYS_EAGER=True,
        )
    )
    return stack


# ---------------------------------------------------------------------------- sample files


def pdf_file(name: str, *lines: str) -> SimpleUploadedFile:
    """A small but genuine PDF (upload validators inspect the file signature)."""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    y = 780
    for line in lines or (name,):
        pdf.drawString(72, y, line)
        y -= 18
    pdf.showPage()
    pdf.save()
    return SimpleUploadedFile(name, buffer.getvalue(), content_type="application/pdf")


DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def docx_file(name: str, content: bytes) -> SimpleUploadedFile:
    return SimpleUploadedFile(name, content, content_type=DOCX_TYPE)


def plain_docx(title: str, paragraphs: list[str]) -> bytes:
    """A Word file that ignores the journal template: used to show a compliance failure."""
    import docx

    document = docx.Document()
    document.add_heading(title, level=1)
    for text in paragraphs:
        document.add_paragraph(text)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()
