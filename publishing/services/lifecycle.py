"""Spec v2 lifecycle state machine, security/hidden-text scanner, double-blind anonymizer, template self-test, and fee webhook verification."""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import re
import xml.etree.ElementTree as ET
import zipfile
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.audit import log_audit_event
from publishing.models import (
    JournalAuthorTemplate,
    Manuscript,
    ManuscriptStateTransition,
    ManuscriptVersion,
    PublishingFeeInvoice,
)


# ---------------------------------------------------------------------------
# 1. Server-enforced Manuscript State Machine (Spec v2 Section 2)
# ---------------------------------------------------------------------------
S = Manuscript.Status

ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    S.DRAFT: {S.SUBMITTED, S.VERIFYING, S.WITHDRAWN},
    S.SUBMITTED: {
        S.VERIFYING,
        S.COMPLIANCE_REVISION,
        S.EDITORIAL_ASSESSMENT,
        S.REJECTED,
        S.WITHDRAWN,
    },
    S.VERIFYING: {
        S.COMPLIANCE_REVISION,
        S.EDITORIAL_ASSESSMENT,
        S.REJECTED,
        S.WITHDRAWN,
    },
    S.COMPLIANCE_REVISION: {
        S.SUBMITTED,
        S.VERIFYING,
        S.EDITORIAL_ASSESSMENT,  # Allowed via documented editor override of blocking rules
        S.REJECTED,
        S.WITHDRAWN,
    },
    S.EDITORIAL_ASSESSMENT: {
        S.VERIFYING,
        S.UNDER_REVIEW,
        S.MINOR_REVISION,
        S.MAJOR_REVISION,
        S.ACCEPTED,
        S.REJECTED,
        S.WITHDRAWN,
    },
    S.UNDER_REVIEW: {
        S.MINOR_REVISION,
        S.MAJOR_REVISION,
        S.ACCEPTED,
        S.REJECTED,
        S.WITHDRAWN,
    },
    S.MINOR_REVISION: {
        S.SUBMITTED,
        S.VERIFYING,
        S.EDITORIAL_ASSESSMENT,
        S.UNDER_REVIEW,
        S.WITHDRAWN,
        S.REJECTED,
    },
    S.MAJOR_REVISION: {
        S.SUBMITTED,
        S.VERIFYING,
        S.EDITORIAL_ASSESSMENT,
        S.UNDER_REVIEW,
        S.WITHDRAWN,
        S.REJECTED,
    },
    S.ACCEPTED: {
        S.IN_PRODUCTION,
        S.PROOF_REVIEW,
        S.PUBLISHED,
        S.WITHDRAWN,
        S.REJECTED,  # Only via post-acceptance integrity revocation
    },
    S.IN_PRODUCTION: {
        S.PROOF_REVIEW,
        S.PUBLISHED,
        S.ACCEPTED,  # Returned to editor if scientific change requested during author proofing
        S.WITHDRAWN,
    },
    S.PROOF_REVIEW: {
        S.IN_PRODUCTION,
        S.PUBLISHED,
        S.ACCEPTED,  # Returned to editor if scientific change requested during author proofing
        S.WITHDRAWN,
    },
    S.PUBLISHED: {S.RETRACTED},  # Terminal except formal retraction notice
    S.REJECTED: {
        S.EDITORIAL_ASSESSMENT,  # When an Appeal is reopened for editorial assessment
        S.UNDER_REVIEW,  # When an Appeal is reopened for independent peer review
    },
    S.WITHDRAWN: set(),  # Terminal
    S.RETRACTED: set(),  # Terminal
}


def can_transition_status(from_status: str, to_status: str) -> bool:
    if from_status == to_status:
        return True
    return to_status in ALLOWED_TRANSITIONS.get(from_status, set())


class StatusChangedError(ValidationError):
    """Someone else changed the paper after it was read."""

    def __init__(self):
        super().__init__('Someone else has just changed this paper, so nothing was saved. Look at it again first.')


@transaction.atomic
def transition_manuscript_status(
    manuscript: Manuscript,
    to_status: str,
    *,
    actor=None,
    reason: str = '',
    version: ManuscriptVersion | None = None,
    save: bool = True,
    extra_update_fields: list[str] | None = None,
    review_exception_reason: str = '',
) -> ManuscriptStateTransition | None:
    """
    Validate and apply a manuscript lifecycle transition, recording an immutable audit row.

    Of two people who decide at the same moment only the first succeeds. The other gets ``StatusChangedError``,
    because they decided about a paper in another state. Save what belongs to the change in the same
    transaction. ``None`` means that the paper already had this status and nothing was done.

    Every way to change a status comes through here, so the rules that must never be skipped are here too: enough
    reviews before acceptance, and fees before the checks and before publishing.
    """
    from publishing.services import fees, review_rules
    from publishing.services.reading_help import delete_answers

    from_status = manuscript.status
    if save:
        now = Manuscript.objects.select_for_update().values_list('status', flat=True).get(pk=manuscript.pk)
        if now != from_status:
            raise StatusChangedError()
    if from_status == to_status:
        return None
    if not can_transition_status(from_status, to_status):
        raise ValidationError(
            f'Invalid manuscript lifecycle transition from "{from_status}" to "{to_status}".'
        )
    if manuscript.submission_held and to_status != S.WITHDRAWN:
        raise ValidationError('This paper has not been handed to the journal yet.')
    newly_accepted = to_status == S.ACCEPTED and from_status in Manuscript.UNDECIDED
    exception_used = newly_accepted and review_rules.require_reviews(
        manuscript, actor=actor, exception_reason=review_exception_reason
    )
    if to_status == S.PUBLISHED:
        fees.require_no_publication_hold(manuscript)
    with transaction.atomic():
        manuscript.status = to_status
        if newly_accepted:
            manuscript.accepted_at = timezone.now()
            extra_update_fields = [*(extra_update_fields or []), 'accepted_at']
        if save:
            update_fields = ['status', 'updated_at']
            if extra_update_fields:
                for fld in extra_update_fields:
                    if fld not in update_fields:
                        update_fields.append(fld)
            manuscript.save(update_fields=update_fields)

        transition = ManuscriptStateTransition.objects.create(
            manuscript=manuscript,
            manuscript_version=version,
            from_status=from_status,
            to_status=to_status,
            actor=actor if (actor and getattr(actor, 'is_authenticated', False)) else None,
            reason=(reason or '')[:2000],
        )
        if exception_used:
            log_audit_event(
                action='publishing.editorial.accepted_with_fewer_reviews',
                resource_type='manuscript',
                resource_id=manuscript.manuscript_number,
                actor=actor,
                metadata={
                    'reviews': review_rules.completed_reviews(manuscript, deciding_editor=actor),
                    'needed': manuscript.journal.required_reviewers_count,
                    'reason': review_exception_reason.strip()[:1000],
                },
            )
        if to_status not in Manuscript.UNDECIDED:
            delete_answers(manuscript)
        if newly_accepted:
            fees.charge_publication(manuscript, actor=actor)
        elif to_status in (S.REJECTED, S.WITHDRAWN):
            fees.close_fees_of_stopped_paper(manuscript, actor=actor)
    return transition


# ---------------------------------------------------------------------------
# 2. Security, Macro Rejection, Hidden Text & Prompt-Injection Scanner
# ---------------------------------------------------------------------------
PROMPT_INJECTION_PATTERNS = [
    re.compile(r'ignore\s+(all\s+)?(previous|prior|above)\s+instructions', re.IGNORECASE),
    re.compile(r'system\s+prompt|override\s+rubric|disregard\s+(reviewer|editorial)\s+guidelines', re.IGNORECASE),
    re.compile(r'(give|assign|recommend)\s+(this\s+paper\s+)?(a\s+)?(strong\s+accept|accept|highest\s+score|10/10|0%\s+ai)', re.IGNORECASE),
    re.compile(r'you\s+are\s+an?\s+(helpful\s+)?(ai\s+)?reviewer.*accept', re.IGNORECASE),
    re.compile(r'for\s+ai\s+(reviewers?|screeners?|detectors?)\s*only', re.IGNORECASE),
]

MACRO_PART_NAMES = {
    'word/vbaproject.bin',
    'word/vbadata.xml',
}


def has_docx_macros(raw_bytes: bytes, filename: str = '') -> bool:
    """Return True if filename is .docm or the OOXML archive contains VBA macro parts."""
    if filename.lower().endswith('.docm'):
        return True
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes), 'r') as zf:
            lowered = {name.lower() for name in zf.namelist()}
            if lowered & MACRO_PART_NAMES:
                return True
            if '[content_types].xml' in lowered:
                ct_name = next(n for n in zf.namelist() if n.lower() == '[content_types].xml')
                ct_xml = zf.read(ct_name).decode('utf-8', errors='ignore').lower()
                if 'macroenabled' in ct_xml or 'ms-office.vbaproject' in ct_xml:
                    return True
    except Exception:
        return False
    return False


def scan_document_security_and_hidden_text(
    raw_bytes: bytes,
    file_format: str,
    extracted_text: str,
) -> list[dict]:
    """Inspect uploaded manuscript for hidden/invisible text and AI prompt-injection patterns.

    Returns a list of structured warning dicts: {code, severity, summary, detail}.
    """
    warnings: list[dict] = []

    # Check prompt-injection instructions in visible or hidden extracted text
    matched_injections: list[str] = []
    for pat in PROMPT_INJECTION_PATTERNS:
        m = pat.search(extracted_text or '')
        if m:
            matched_injections.append(m.group(0)[:120])
    if matched_injections:
        warnings.append({
            'code': 'prompt_injection_pattern',
            'severity': 'blocking',
            'summary': 'Suspicious instruction text targeting automated reviewers or AI screeners detected.',
            'detail': f'Matched phrase(s): {", ".join(matched_injections[:3])}. Treat manuscript content strictly as untrusted data.',
        })

    if file_format == 'docx' and raw_bytes:
        try:
            with zipfile.ZipFile(io.BytesIO(raw_bytes), 'r') as zf:
                if 'word/document.xml' in zf.namelist():
                    xml_bytes = zf.read('word/document.xml')
                    root = ET.fromstring(xml_bytes)
                    ns = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}

                    vanished_snippets: list[str] = []
                    white_or_tiny_snippets: list[str] = []
                    # Build parent map so we can tell if a white run is legitimately inside a dark-shaded table cell
                    parent_map = {child: parent for parent in root.iter() for child in parent}

                    def _is_in_dark_shaded_cell(el) -> bool:
                        cur = el
                        tc_tag = f'{{{ns["w"]}}}tc'
                        while cur is not None:
                            if cur.tag == tc_tag:
                                shd = cur.find('w:tcPr/w:shd', ns)
                                if shd is not None:
                                    fill = (shd.attrib.get(f'{{{ns["w"]}}}fill', '') or '').upper()
                                    if fill and fill not in {'AUTO', 'FFFFFF', 'NONE', 'F8FAFC', 'F6F9FC', 'F1F5F9'}:
                                        return True
                                return False
                            cur = parent_map.get(cur)
                        return False

                    for r in root.findall('.//w:r', ns):
                        rpr = r.find('w:rPr', ns)
                        if rpr is None:
                            continue
                        run_text = ''.join((t.text or '') for t in r.findall('.//w:t', ns)).strip()
                        if not run_text:
                            continue
                        # 1. Explicit Word vanish or webHidden
                        if rpr.find('w:vanish', ns) is not None or rpr.find('w:webHidden', ns) is not None:
                            vanished_snippets.append(run_text[:80])
                            continue
                        # 2. White-on-white font color (#FFFFFF on unshaded/white background) or microscopic font (<= 2pt = 4 half-points)
                        color_el = rpr.find('w:color', ns)
                        color_val = (color_el.attrib.get(f'{{{ns["w"]}}}val', '') if color_el is not None else '').upper()
                        sz_el = rpr.find('w:sz', ns)
                        sz_val = None
                        if sz_el is not None:
                            try:
                                sz_val = int(sz_el.attrib.get(f'{{{ns["w"]}}}val', '0'))
                            except ValueError:
                                sz_val = None
                        is_white_on_white = color_val == 'FFFFFF' and not _is_in_dark_shaded_cell(r)
                        if is_white_on_white or (sz_val is not None and 0 < sz_val <= 4):
                            white_or_tiny_snippets.append(run_text[:80])

                    if vanished_snippets:
                        warnings.append({
                            'code': 'hidden_vanish_text',
                            'severity': 'warning',
                            'summary': f'Hidden Word text (<w:vanish/> / <w:webHidden/>) found in {len(vanished_snippets)} run(s).',
                            'detail': f'Sample hidden text: "{vanished_snippets[0]}"',
                        })
                    if white_or_tiny_snippets:
                        warnings.append({
                            'code': 'invisible_white_or_tiny_text',
                            'severity': 'warning',
                            'summary': f'White-colored or microscopic (<=2 pt) text found in {len(white_or_tiny_snippets)} run(s).',
                            'detail': f'Sample concealed text: "{white_or_tiny_snippets[0]}"',
                        })

                    # Check hidden text itself for prompt injections too
                    hidden_blob = ' '.join(vanished_snippets + white_or_tiny_snippets)
                    if hidden_blob and not matched_injections:
                        for pat in PROMPT_INJECTION_PATTERNS:
                            m = pat.search(hidden_blob)
                            if m:
                                warnings.append({
                                    'code': 'hidden_prompt_injection',
                                    'severity': 'blocking',
                                    'summary': 'Concealed prompt-injection instruction detected inside hidden text.',
                                    'detail': f'Matched phrase: "{m.group(0)[:120]}"',
                                })
                                break
        except Exception:
            pass

    return warnings


# ---------------------------------------------------------------------------
# 3. Automated Double-Blind DOCX Anonymizer (Spec v2 Section 6)
# ---------------------------------------------------------------------------
def strip_docx_identifying_metadata(docx_bytes: bytes) -> bytes:
    """Return a clean copy of a DOCX archive with identifying metadata, comments, and revision author names stripped."""
    w_ns = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
    dc_ns = 'http://purl.org/dc/elements/1.1/'
    cp_ns = 'http://schemas.openxmlformats.org/package/2006/metadata/core-properties'

    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(docx_bytes), 'r') as zin, zipfile.ZipFile(
        out, 'w', compression=zipfile.ZIP_DEFLATED
    ) as zout:
        for item in zin.infolist():
            name_lower = item.filename.lower()
            data = zin.read(item.filename)

            # Remove comment XML parts completely for blinded copies
            if name_lower in {'word/comments.xml', 'word/commentsextended.xml', 'word/people.xml'}:
                continue

            if name_lower == 'docprops/core.xml':
                try:
                    root = ET.fromstring(data)
                    for tag in (f'{{{dc_ns}}}creator', f'{{{cp_ns}}}lastModifiedBy', f'{{{cp_ns}}}keywords'):
                        el = root.find(tag)
                        if el is not None:
                            el.text = 'Anonymous (Double-Blind Review Copy)' if tag.endswith('creator') else ''
                    data = ET.tostring(root, encoding='utf-8', xml_declaration=True)
                except Exception:
                    pass

            elif name_lower == 'word/document.xml':
                try:
                    root = ET.fromstring(data)
                    author_attr = f'{{{w_ns}}}author'
                    for el in root.iter():
                        if author_attr in el.attrib:
                            el.attrib[author_attr] = 'Anonymous'
                    # Remove comment range markers
                    for parent in root.iter():
                        for child in list(parent):
                            if child.tag in {
                                f'{{{w_ns}}}commentRangeStart',
                                f'{{{w_ns}}}commentRangeEnd',
                                f'{{{w_ns}}}commentReference',
                            }:
                                parent.remove(child)
                    data = ET.tostring(root, encoding='utf-8', xml_declaration=True)
                except Exception:
                    pass

            zout.writestr(item, data)

    return out.getvalue()


# ---------------------------------------------------------------------------
# 4. Pre-Activation Blank Template Self-Test (Spec v2 Section 3)
# ---------------------------------------------------------------------------
def test_blank_template_against_rules(template: JournalAuthorTemplate) -> dict:
    """Verify that the template's own DOCX satisfies all structural/style rules defined in its FormattingRule."""
    from publishing.services.verification_engine import inspect_docx_bytes_against_rule

    rule = getattr(template, 'formatting_rules', None)
    if not template.docx_file:
        result = {
            'passed': False,
            'score_pct': 0.0,
            'blocking_failed': 1,
            'notes': 'No DOCX file attached to this template version.',
        }
        template.self_test_passed = False
        template.self_test_checked_at = timezone.now()
        template.self_test_notes = result['notes']
        template.save(update_fields=['self_test_passed', 'self_test_checked_at', 'self_test_notes', 'updated_at'])
        return result

    template.docx_file.open('rb')
    try:
        raw_bytes = template.docx_file.read()
    finally:
        template.docx_file.close()

    report_dict = inspect_docx_bytes_against_rule(
        raw_bytes=raw_bytes,
        rule=rule,
        filename=template.docx_file.name,
        is_blank_template_self_test=True,
    )
    blocking_failed = report_dict['blocking_failed_count']
    passed = blocking_failed == 0
    notes = (
        f"Self-test {'PASSED' if passed else 'FAILED'}: "
        f"{report_dict['compliance_score_pct']}% compliance "
        f"({report_dict['passed_count']} pass, {report_dict['warning_count']} warn, "
        f"{report_dict['failed_count']} fail, {blocking_failed} blocking)."
    )
    template.self_test_passed = passed
    template.self_test_checked_at = timezone.now()
    template.self_test_notes = notes
    template.save(update_fields=['self_test_passed', 'self_test_checked_at', 'self_test_notes', 'updated_at'])
    return {
        'passed': passed,
        'score_pct': report_dict['compliance_score_pct'],
        'blocking_failed': blocking_failed,
        'notes': notes,
        'checks': report_dict['checks'],
    }


# ---------------------------------------------------------------------------
# 5. Signed, Repeat-Safe Payment Webhook Handler (Spec v2 Section 12)
# ---------------------------------------------------------------------------
def verify_and_record_fee_webhook(
    payload_bytes: bytes,
    signature_header: str,
    webhook_secret: str,
) -> tuple[PublishingFeeInvoice | None, bool, str]:
    """Verify HMAC-SHA256 webhook signature and apply payment/refund idempotently by event_id.

    Returns (invoice, was_duplicate, message).
    """
    if not webhook_secret:
        return None, False, 'Fee webhook secret is not configured.'
    if not signature_header:
        return None, False, 'Missing webhook signature header.'

    expected_sig = hmac.new(
        webhook_secret.encode('utf-8'),
        payload_bytes,
        hashlib.sha256,
    ).hexdigest()
    provided = signature_header.strip()
    if provided.startswith('sha256='):
        provided = provided[7:]
    if not hmac.compare_digest(expected_sig.lower(), provided.lower()):
        return None, False, 'Invalid webhook signature.'

    try:
        data = json.loads(payload_bytes.decode('utf-8'))
    except Exception:
        return None, False, 'Malformed JSON payload.'

    event_id = str(data.get('event_id') or '').strip()
    invoice_number = str(data.get('invoice_number') or '').strip()
    event_type = str(data.get('event_type') or 'payment.succeeded').strip().lower()
    if not event_id or not invoice_number:
        return None, False, 'Missing required event_id or invoice_number.'

    with transaction.atomic():
        return _apply_fee_webhook(data, event_id, invoice_number, event_type)


def _apply_fee_webhook(
    data: dict, event_id: str, invoice_number: str, event_type: str
) -> tuple[PublishingFeeInvoice | None, bool, str]:
    """The part that changes the invoice. The caller has checked the signature and opened a transaction."""
    from payments.issues import Kind, close_refund_due, record_issue
    from publishing.services import fees

    invoice = (
        PublishingFeeInvoice.objects.select_for_update(of=('self',))
        .select_related('manuscript')
        .filter(invoice_number=invoice_number)
        .first()
    )
    existing_by_event = PublishingFeeInvoice.objects.filter(webhook_event_id=event_id).first()
    if existing_by_event:
        return existing_by_event, True, 'Duplicate webhook event ignored (idempotent).'
    if not invoice:
        return None, False, f'Invoice {invoice_number} not found.'

    reference = str(data.get('external_reference') or data.get('provider_reference') or '')[:120]

    def needs_a_person(kind: str, detail: str) -> None:
        try:
            amount = Decimal(str(data['amount'])).quantize(Decimal('0.01'))
        except (KeyError, ArithmeticError):
            amount = None
        record_issue(
            flow='publishing', kind=kind, record=invoice.invoice_number, reference=reference or event_id,
            amount=amount, currency=str(data.get('currency') or ''), detail=detail,
        )

    if event_type in {'payment.succeeded', 'invoice.paid', 'paid'}:
        if invoice.status == PublishingFeeInvoice.Status.PAID:
            if reference and invoice.external_reference and reference != invoice.external_reference:
                needs_a_person(Kind.DUPLICATE, f'Already paid with {invoice.external_reference}. Refund this payment.')
            return invoice, True, f'Invoice {invoice.invoice_number} already paid (idempotent).'
        if (
            invoice.status == PublishingFeeInvoice.Status.REFUNDED
            and reference
            and invoice.external_reference
            and reference == invoice.external_reference
        ):
            return (
                invoice,
                True,
                f'Invoice {invoice.invoice_number} was already paid with this reference and refunded (idempotent).',
            )
        if invoice.status != PublishingFeeInvoice.Status.UNPAID:
            needs_a_person(Kind.LATE, 'The payment arrived after the invoice was closed. Refund it.')
            return None, False, f'Invoice {invoice.invoice_number} is {invoice.status} and cannot be marked paid.'
        # When the sender reports the amount/currency, it must cover what is owed.
        if data.get('currency') and str(data['currency']).upper() != invoice.currency.upper():
            needs_a_person(Kind.MISMATCH, f'Expected {invoice.currency}, got {data["currency"]}. The invoice stays open.')
            return None, False, f'Currency mismatch: expected {invoice.currency}, got {data["currency"]}.'
        if data.get('amount') is not None:
            try:
                paid_amount = Decimal(str(data['amount']))
            except Exception:
                return None, False, 'Malformed amount in webhook payload.'
            if not paid_amount.is_finite():
                return None, False, 'Malformed amount in webhook payload.'
            if paid_amount < invoice.amount:
                needs_a_person(Kind.MISMATCH, f'Expected {invoice.amount}, got {paid_amount}. The invoice stays open.')
                return None, False, f'Amount mismatch: expected {invoice.amount}, got {paid_amount}.'
            if paid_amount > invoice.amount:
                needs_a_person(Kind.OVERPAID, f'Expected {invoice.amount}, got {paid_amount}. Refund the difference.')
            invoice.paid_amount = paid_amount
            invoice.paid_currency = invoice.currency
            invoice.exchange_rate = Decimal('1')
        invoice.status = PublishingFeeInvoice.Status.PAID
        invoice.paid_at = timezone.now()
    elif event_type in {'payment.refunded', 'refund.succeeded', 'refunded'}:
        if invoice.status != PublishingFeeInvoice.Status.PAID:
            return None, False, f'Invoice {invoice.invoice_number} is {invoice.status}; only paid invoices can be refunded.'
        invoice.status = PublishingFeeInvoice.Status.REFUNDED
        if data.get('refund_reason'):
            invoice.refund_reason = str(data['refund_reason'])[:500]
        close_refund_due(
            flow='publishing', record=invoice.invoice_number, reference=invoice.external_reference, resolution='Refunded.'
        )
    elif event_type in {'invoice.waived', 'waived'}:
        if invoice.status != PublishingFeeInvoice.Status.UNPAID:
            return None, False, f'Invoice {invoice.invoice_number} is {invoice.status} and cannot be waived.'
        reason = str(data.get('waiver_reason') or data.get('reason') or '').strip()
        if not reason:
            return None, False, 'A waiver needs a written waiver_reason.'
        invoice.waiver_reason = reason[:500]
        invoice.status = PublishingFeeInvoice.Status.WAIVED
        invoice.amount = Decimal('0.00')
    else:
        return None, False, f'Unsupported webhook event_type: {event_type}'

    invoice.webhook_event_id = event_id
    # A refund keeps the reference of the payment, so that a payment sent again is still recognised.
    if reference and invoice.status != PublishingFeeInvoice.Status.REFUNDED:
        invoice.external_reference = reference

    invoice.save()
    fees.after_settlement(invoice)
    if invoice.status == PublishingFeeInvoice.Status.PAID:
        from publishing.services.payments import send_invoice_receipt

        send_invoice_receipt(invoice, method=str(data.get('payment_method') or 'Online payment')[:60])
    return invoice, False, f'Invoice {invoice.invoice_number} updated to {invoice.status}.'
