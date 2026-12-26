"""
Shared Paystack client and webhook dispatcher.

Every paid flow on the platform (research fees, publishing invoices, internship application
fees and hospital/OEM deployment invoices) goes through this module so that:

- Paystack only needs ONE webhook URL (Paystack allows a single webhook URL per account mode).
- Sandbox settlement is impossible outside local development: it requires DEBUG and the
  absence of a live secret key (see ``sandbox_enabled``).
- Every credit is checked against the expected amount and currency before anything is unlocked.
- Browser return callbacks never settle anything on their own: they trigger a server-to-server
  verification, and the verified data goes through the same handler as the webhook.
- Prices stay in the currency they are set in (USD). When ``PAYSTACK_CHARGE_CURRENCY`` differs
  (a KES-settling account), checkout charges the converted amount and records the rate used in the
  transaction metadata; ``amount_matches`` checks the payment against that conversion.
- ``PAYSTACK_SECRET_KEY`` may hold a secret key (sk_) or a restricted key (rk_) with the
  transactions:write and disputes_refunds:write scopes. Webhooks are verified with the
  ``Paystack-Signature`` header and a webhook signing secret (whsec_), or with the legacy
  ``x-paystack-signature`` header while the account still has a secret key.

Each flow owns a reference prefix and a handler ``handle_charge_event(event, request)`` that
returns ``(ok, message)``. Handlers must be idempotent.
"""

from __future__ import annotations

import hashlib
import hmac
import importlib
import json
import logging
import re
import secrets
from dataclasses import dataclass, field
import time
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal, InvalidOperation
from urllib import error as urllib_error
from urllib import parse as urllib_parse
from urllib import request as urllib_request

from django.conf import settings
from django.core.signing import BadSignature, Signer
from django.utils import timezone
from django.utils.text import slugify

logger = logging.getLogger(__name__)

# Reference prefix -> flow kind. The prefix is the routing fallback when Paystack metadata is absent.
REFERENCE_PREFIXES: dict[str, str] = {
    'MHT-INV-PAY-': 'deployments',
    'MLT-PAY-': 'research',
    'PUB-PAY-': 'publishing',
    'IMS-PAY-': 'internships',
    'SRV-PAY-': 'services',
}

# Flow kind -> dotted path of its idempotent charge handler (imported lazily to avoid app-loading cycles).
HANDLERS: dict[str, str] = {
    'research': 'research.paystack.handle_charge_event',
    'publishing': 'publishing.services.payments.handle_charge_event',
    'internships': 'internships.services.payments.handle_charge_event',
    'deployments': 'deployments.billing.handle_charge_event',
    'services': 'services.invoicing.handle_charge_event',
}

KIND_PREFIX: dict[str, str] = {kind: prefix for prefix, kind in REFERENCE_PREFIXES.items()}


@dataclass
class ChargeEvent:
    """Normalized Paystack event handed to flow handlers."""

    event: str  # 'charge.success' | 'charge.failed' | 'refund.processed' | other
    reference: str
    amount_minor: int | None = None
    currency: str = ''
    event_id: str = ''
    metadata: dict = field(default_factory=dict)
    verified_via_api: bool = False
    sandbox: bool = False


# ---------------------------------------------------------------------------
# Mode helpers
# ---------------------------------------------------------------------------


def secret_key() -> str:
    return (getattr(settings, 'PAYSTACK_SECRET_KEY', '') or '').strip()


def live_enabled() -> bool:
    """True when real Paystack checkout is configured."""
    return bool(secret_key())


def sandbox_enabled() -> bool:
    """
    True only for local development: DEBUG must be on, sandbox must be allowed, and no live key set.
    A production deployment without Paystack keys therefore has NO way to settle a payment
    without real money moving; pay buttons show an "online payment unavailable" notice instead.
    """
    if live_enabled():
        return False
    return bool(getattr(settings, 'DEBUG', False) and getattr(settings, 'PAYSTACK_SANDBOX_ENABLED', False))


def online_payments_available() -> bool:
    return live_enabled() or sandbox_enabled()


def payment_mode() -> str:
    if live_enabled():
        return 'live'
    if sandbox_enabled():
        return 'sandbox'
    return 'unavailable'


def to_minor(amount: Decimal) -> int:
    """Convert a major-unit Decimal amount (e.g. USD 150.00) to minor units (15000)."""
    return int((Decimal(amount) * Decimal('100')).quantize(Decimal('1'), rounding=ROUND_HALF_UP))


def new_reference(kind: str, code: str = '') -> str:
    """``code`` is a short name the payer knows, such as the code of a journal. Paystack shows the reference."""
    known = re.sub(r'[^A-Z0-9]', '', code.upper())[:24]
    return f'{KIND_PREFIX[kind]}{known and known + "-"}{timezone.now():%Y%m%d}-{secrets.token_hex(5).upper()}'


def _signed_text(reference: str, metadata: dict) -> str:
    return json.dumps([reference, sorted((name, str(value)) for name, value in metadata.items())])


def sign_metadata(reference: str, metadata: dict) -> dict:
    """
    Anybody can start a payment with our public key and write what they like into its metadata. The signature
    shows that this server wrote these entries, for this reference.
    """
    signature = Signer(salt='payments.metadata').signature(_signed_text(reference, metadata))
    return {**metadata, 'signed_names': ','.join(sorted(metadata)), 'signature': signature}


def trusted_metadata(reference: str, metadata) -> dict:
    """The entries that this server wrote for this payment. Empty when the signature is missing or wrong."""
    if not isinstance(metadata, dict) or not metadata.get('signed_names'):
        return {}
    ours = {name: metadata.get(name) for name in str(metadata['signed_names']).split(',')}
    try:
        Signer(salt='payments.metadata').unsign(f'{_signed_text(reference, ours)}:{metadata.get("signature")}')
    except BadSignature:
        logger.warning('The metadata of payment %s was not written by this server.', reference)
        return {}
    return ours


def named_fields(details: dict[str, str]) -> list[dict[str, str]]:
    """Details in the form that Paystack lists by name on the payment in its dashboard."""
    return [
        {'display_name': label, 'variable_name': slugify(label).replace('-', '_'), 'value': str(value)[:200]}
        for label, value in details.items()
        if value
    ]


# A payment may use the exchange rate from its own checkout, but one at most this far below the rate of today.
FX_RATE_FLOOR = Decimal('0.90')


def charge_currency() -> str:
    """Currency Paystack is asked to charge in; empty means "the price's own currency"."""
    return (getattr(settings, 'PAYSTACK_CHARGE_CURRENCY', '') or '').strip().upper()


def fx_rate(from_currency: str, to_currency: str) -> Decimal | None:
    """Units of ``to_currency`` per unit of ``from_currency`` from settings, or None if unknown."""
    src, dst = (from_currency or '').upper(), (to_currency or '').upper()
    if src == dst:
        return Decimal('1')
    rates = getattr(settings, 'PAYSTACK_FX_RATES', {}) or {}
    try:
        if f'{src}:{dst}' in rates:
            return Decimal(str(rates[f'{src}:{dst}']))
        if f'{dst}:{src}' in rates:
            return Decimal('1') / Decimal(str(rates[f'{dst}:{src}']))
    except (InvalidOperation, ZeroDivisionError):
        return None
    return None


def convert_amount(amount: Decimal, rate: Decimal) -> Decimal:
    """Convert and round UP to a whole unit, so a converted charge never falls short of the price."""
    return (Decimal(amount) * rate).quantize(Decimal('1'), rounding=ROUND_CEILING)


def rate_used(event: ChargeEvent, expected_currency: str) -> Decimal | None:
    """
    Units of the paid currency for one unit of the price's currency: the rate stored with the transaction
    at checkout, or else the configured one. None when no rate is known.
    """
    paid, expected = (event.currency or '').upper(), (expected_currency or '').upper()
    rate = fx_rate(expected, paid)
    if rate is None or paid == expected:
        return rate
    meta = event.metadata or {}
    if str(meta.get('priced_currency', '')).upper() == expected and str(meta.get('charge_currency', '')).upper() == paid:
        try:
            return Decimal(str(meta.get('fx_rate')))
        except (InvalidOperation, TypeError):
            return rate
    return rate


def payment_record(event: ChargeEvent, expected_currency: str) -> dict:
    """What was really paid, to keep with the fee: ``paid_amount``, ``paid_currency`` and ``exchange_rate``."""
    rate = rate_used(event, expected_currency)
    return {
        'paid_amount': None if event.amount_minor is None else Decimal(event.amount_minor) / 100,
        'paid_currency': (event.currency or '').upper()[:8],
        'exchange_rate': None if rate is None else rate.quantize(Decimal('0.00000001')),
    }


def overpaid_by(event: ChargeEvent, expected_amount: Decimal, expected_currency: str) -> Decimal:
    """How much more than the price was paid, in the paid currency. Ask only after ``amount_matches``."""
    rate = rate_used(event, expected_currency)
    if rate is None or event.amount_minor is None:
        return Decimal('0')
    same = (event.currency or '').upper() == (expected_currency or '').upper()
    due = Decimal(expected_amount) if same else convert_amount(expected_amount, rate)
    return max(Decimal(event.amount_minor) / 100 - due, Decimal('0'))


def amount_matches(event: ChargeEvent, expected_amount: Decimal, expected_currency: str) -> tuple[bool, str]:
    """
    Reject credits whose currency differs or whose amount is below what is owed.

    A payment in the configured charge currency for a price in another currency is accepted when it
    covers the converted price, using the rate stored with the transaction at checkout.
    """
    paid_currency = (event.currency or '').upper()
    expected_currency = (expected_currency or '').upper()
    if not paid_currency:
        return False, 'Paystack event is missing the currency.'
    if event.amount_minor is None:
        return False, 'Paystack event is missing the amount.'

    if paid_currency == expected_currency:
        expected_minor = to_minor(expected_amount)
    else:
        configured = fx_rate(expected_currency, paid_currency)
        if configured is None or paid_currency != charge_currency():
            return False, f'Currency mismatch: expected {expected_currency}, got {paid_currency}.'
        rate = rate_used(event, expected_currency)
        if rate < configured * FX_RATE_FLOOR:
            return False, f'Exchange rate {rate} on this payment is below the accepted floor for {expected_currency} to {paid_currency}.'
        expected_minor = to_minor(convert_amount(expected_amount, rate))

    if int(event.amount_minor) < expected_minor:
        return False, f'Amount mismatch: expected {expected_minor} {paid_currency} minor units, got {event.amount_minor}.'
    return True, ''


# ---------------------------------------------------------------------------
# Paystack HTTP client
# ---------------------------------------------------------------------------


USER_AGENT = 'Multition/1.0 (+https://multition.com)'


def _api_base() -> str:
    return (getattr(settings, 'PAYSTACK_API_BASE', '') or 'https://api.paystack.co').rstrip('/')


def _call(method: str, path: str, payload: dict | None = None) -> dict:
    req = urllib_request.Request(
        f'{_api_base()}{path}',
        data=json.dumps(payload).encode('utf-8') if payload is not None else None,
        headers={
            'Authorization': f'Bearer {secret_key()}',
            'Content-Type': 'application/json',
            'Accept': 'application/json',
            # Paystack's edge (Cloudflare) refuses Python's default urllib User-Agent with error 1010.
            'User-Agent': USER_AGENT,
        },
        method=method,
    )
    with urllib_request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode('utf-8'))


def initialize_checkout(
    *,
    kind: str,
    reference: str,
    email: str,
    amount: Decimal,
    currency: str,
    callback_url: str = '',
    metadata: dict | None = None,
    details: dict[str, str] | None = None,
) -> dict:
    """
    Start a checkout. ``details`` says in words what is paid for, for whoever reads the payment at Paystack.
    Never put a paper's title or anything else confidential in it. Returns a dict with ``mode``:
    - 'live': redirect the payer to ``authorization_url``.
    - 'sandbox': local development only; settle with ``simulate_sandbox_success``.
    - 'unavailable': no live key and not in local development. Nothing was created at Paystack.
    - 'error': Paystack rejected or could not be reached; ``error`` explains.
    """
    if Decimal(amount) <= 0:
        return {'mode': 'error', 'error': 'Amount must be greater than zero.'}
    priced_currency = (currency or 'USD').upper()
    meta = {'kind': kind, **(metadata or {})}
    charge_amount, charge_cur = Decimal(amount), priced_currency
    target = charge_currency()
    if live_enabled() and target and target != priced_currency:
        rate = fx_rate(priced_currency, target)
        if rate is None:
            return {'mode': 'error', 'error': f'No exchange rate is configured from {priced_currency} to {target}.'}
        charge_amount, charge_cur = convert_amount(amount, rate), target
        meta.update({
            'priced_amount': str(Decimal(amount)),
            'priced_currency': priced_currency,
            'charge_currency': target,
            'fx_rate': str(rate),
        })
    amount_minor = to_minor(charge_amount)

    if not live_enabled():
        if sandbox_enabled():
            return {
                'mode': 'sandbox',
                'reference': reference,
                'access_code': f'sandbox_{secrets.token_hex(6)}',
                'authorization_url': '',
                'amount_minor': amount_minor,
                'currency': currency,
            }
        return {'mode': 'unavailable', 'error': 'Online payment is not configured on this server yet.'}

    meta = sign_metadata(reference, meta)
    if details:
        meta['custom_fields'] = named_fields(details)
    payload = {
        'email': email,
        'amount': amount_minor,
        'currency': charge_cur,
        'reference': reference,
        'metadata': meta,
    }
    if callback_url:
        payload['callback_url'] = callback_url
    try:
        body = _call('POST', '/transaction/initialize', payload)
    except urllib_error.HTTPError as exc:
        detail = ''
        try:
            detail = json.loads(exc.read().decode('utf-8')).get('message', '')
        except Exception:  # noqa: BLE001
            pass
        logger.warning('Paystack initialize failed for %s: %s %s', reference, exc, detail)
        return {'mode': 'error', 'error': detail or str(exc)}
    except (urllib_error.URLError, TimeoutError, ValueError) as exc:
        logger.warning('Paystack initialize failed for %s: %s', reference, exc)
        return {'mode': 'error', 'error': str(exc)}

    if not body.get('status'):
        return {'mode': 'error', 'error': body.get('message') or 'Paystack declined the request.'}
    data = body.get('data') or {}
    return {
        'mode': 'live',
        'reference': data.get('reference') or reference,
        'access_code': data.get('access_code') or '',
        'authorization_url': data.get('authorization_url') or '',
        'amount_minor': amount_minor,
        'currency': charge_cur,
        'priced_amount': Decimal(amount),
        'priced_currency': priced_currency,
    }


def verify_transaction(reference: str) -> dict:
    """
    Server-to-server verification via ``GET /transaction/verify/<reference>``.
    Returns ``{'verified': bool, 'status', 'amount_minor', 'currency', 'metadata', 'id'}``.
    Never reports success without a live key: sandbox settlement goes through
    ``simulate_sandbox_success`` instead, which is gated on ``sandbox_enabled``.
    """
    if not live_enabled():
        return {'verified': False, 'mode': payment_mode(), 'error': 'Paystack verification requires a live secret key.'}
    try:
        body = _call('GET', f'/transaction/verify/{urllib_parse.quote(reference, safe="")}')
    except (urllib_error.URLError, TimeoutError, ValueError) as exc:
        return {'verified': False, 'mode': 'live', 'error': str(exc)}
    data = body.get('data') or {}
    metadata = data.get('metadata') if isinstance(data.get('metadata'), dict) else {}
    return {
        'verified': data.get('status') == 'success',
        'mode': 'live',
        'status': data.get('status', ''),
        'amount_minor': data.get('amount'),
        'currency': (data.get('currency') or '').upper(),
        'metadata': metadata,
        'id': data.get('id'),
    }


def refund_transaction(reference: str, reason: str = '') -> dict:
    """Request a full refund at Paystack. Returns ``{'ok', 'refund_reference'|'error', 'mode'}``."""
    if not live_enabled():
        if sandbox_enabled():
            return {'ok': True, 'mode': 'sandbox', 'refund_reference': f'RFD-{reference}'}
        return {'ok': False, 'mode': 'unavailable', 'error': 'Paystack refunds require a live secret key.'}
    try:
        body = _call('POST', '/refund', {'transaction': reference, 'merchant_note': reason[:200]})
    except (urllib_error.URLError, TimeoutError, ValueError) as exc:
        return {'ok': False, 'mode': 'live', 'error': f'Paystack refund API error: {exc}'}
    if not body.get('status'):
        return {'ok': False, 'mode': 'live', 'error': body.get('message') or 'Paystack declined the refund.'}
    data = body.get('data') or {}
    return {'ok': True, 'mode': 'live', 'refund_reference': str(data.get('id') or f'RFD-{reference}')}


# ---------------------------------------------------------------------------
# Signature, routing and dispatch
# ---------------------------------------------------------------------------


SIGNATURE_TOLERANCE_SECONDS = 300


def _setting_list(name: str) -> list[str]:
    raw = getattr(settings, name, '') or ''
    values = raw if isinstance(raw, (list, tuple)) else str(raw).split(',')
    return [v.strip() for v in values if v and v.strip()]


def webhook_signing_secrets() -> list[str]:
    """Webhook signing secrets (whsec_). Several may be listed while a secret is being rotated."""
    found = _setting_list('PAYSTACK_WEBHOOK_SIGNING_SECRET')
    found += [v for v in _setting_list('PAYSTACK_WEBHOOK_SECRET') if v.startswith('whsec_')]
    return list(dict.fromkeys(found))


def legacy_signature_secret() -> str:
    """Key for the deprecated x-paystack-signature header: an explicit override, else an sk_ secret key."""
    explicit = [v for v in _setting_list('PAYSTACK_WEBHOOK_SECRET') if not v.startswith('whsec_')]
    if explicit:
        return explicit[0]
    key = secret_key()
    return key if key.startswith('sk_') else ''


def verify_paystack_signature(raw_body: bytes, header: str, secrets_: list[str], now: int | None = None) -> bool:
    """
    Verify the ``Paystack-Signature`` header: ``t=<unix>,v1=<key id>:<hex hmac>[,v1=...]``.
    The signature is HMAC-SHA512 over ``f"{t}."`` followed by the raw body, keyed with the whole
    signing secret, and ``t`` must be within five minutes of now.
    """
    if not header or not secrets_:
        return False
    timestamp, signatures = None, []
    for part in header.split(','):
        key, sep, value = part.partition('=')
        if not sep:
            continue
        key, value = key.strip(), value.strip()
        if key == 't':
            if timestamp is not None or not value.isdigit():
                return False
            timestamp = int(value)
        elif key == 'v1':
            _kid, colon, digest = value.partition(':')
            if colon:
                signatures.append(digest.strip().lower())
    if timestamp is None or not signatures:
        return False
    now = int(time.time()) if now is None else now
    if abs(now - timestamp) > SIGNATURE_TOLERANCE_SECONDS:
        return False
    for secret in secrets_:
        expected = hmac.new(secret.encode('utf-8'), f'{timestamp}.'.encode() + raw_body, hashlib.sha512).hexdigest()
        if any(len(sig) == 128 and hmac.compare_digest(expected, sig) for sig in signatures):
            return True
    return False


def verify_signature(raw_body: bytes, signature_header: str, paystack_signature: str = '') -> bool:
    """
    Accept a webhook signed either way Paystack signs them:
    ``Paystack-Signature`` with a webhook signing secret (current), or the deprecated
    ``X-Paystack-Signature`` (HMAC-SHA512 of the raw body with the sk_ secret key).
    """
    if paystack_signature and verify_paystack_signature(raw_body, paystack_signature, webhook_signing_secrets()):
        return True
    secret = legacy_signature_secret()
    if not secret or not signature_header:
        return False
    expected = hmac.new(secret.encode('utf-8'), raw_body, hashlib.sha512).hexdigest()
    return hmac.compare_digest(expected, signature_header.strip())


def metadata_text(event: ChargeEvent, key: str) -> str:
    value = (event.metadata or {}).get(key)
    return value.strip()[:140] if isinstance(value, str) else ''


def resolve_kind(reference: str, metadata: dict | None = None) -> str:
    kind = str((metadata or {}).get('kind') or '').strip()
    if kind in HANDLERS:
        return kind
    for prefix, prefix_kind in REFERENCE_PREFIXES.items():
        if reference.startswith(prefix):
            return prefix_kind
    return ''


def _handler_for(kind: str):
    module_path, func_name = HANDLERS[kind].rsplit('.', 1)
    return getattr(importlib.import_module(module_path), func_name)


def dispatch(event: ChargeEvent, request=None) -> tuple[bool, str, bool]:
    """Route an event to its flow handler. Returns ``(ok, message, routed)``."""
    from payments.reconciliation import note_answer
    from payments.refunds import total_refunded, was_refunded

    kind = resolve_kind(event.reference, event.metadata)
    if not kind:
        return True, f'Reference {event.reference} does not belong to any Multition payment flow; ignored.', False
    if event.event == 'refund.processed':
        total_refunded(event)
    elif event.event == 'charge.success' and was_refunded(event):
        note_answer(event.reference)
        return True, f'Payment {event.reference} was already refunded, so it was not counted.', True
    ok, message = _handler_for(kind)(event, request)
    if event.event == 'charge.success':
        note_answer(event.reference)  # Settled, or written down for finance.
    return ok, message, True


def event_from_webhook(payload: dict) -> ChargeEvent:
    """Normalize a Paystack webhook payload (charge.* or refund.*) into a ChargeEvent."""
    event_type = str(payload.get('event') or '')
    data = payload.get('data') or {}
    if event_type.startswith('refund.'):
        # Refund payloads carry the original charge under transaction_reference / transaction.reference.
        txn = data.get('transaction') if isinstance(data.get('transaction'), dict) else {}
        reference = str(data.get('transaction_reference') or txn.get('reference') or data.get('reference') or '')
        event_id = f'refund:{data.get("id") or data.get("refund_reference") or reference}:{data.get("status") or event_type}'
    else:
        reference = str(data.get('reference') or '')
        event_id = str(payload.get('id') or (f'{event_type}:{data.get("id")}' if data.get('id') else f'{event_type}:{reference}'))
    amount = data.get('amount')
    return ChargeEvent(
        event=event_type,
        reference=reference.strip(),
        amount_minor=int(amount) if amount is not None else None,
        currency=str(data.get('currency') or '').upper(),
        event_id=event_id[:100],
        metadata=trusted_metadata(reference.strip(), data.get('metadata')),
    )


def process_webhook(raw_body: bytes, signature_header: str, request=None, paystack_signature: str = '') -> tuple[int, dict]:
    """Full webhook pipeline: signature, parse, normalize, dispatch. Returns ``(http_status, body)``."""
    if not verify_signature(raw_body, signature_header, paystack_signature):
        return 403, {'detail': 'Invalid Paystack webhook signature.'}
    try:
        payload = json.loads(raw_body.decode('utf-8'))
    except (ValueError, UnicodeDecodeError):
        return 400, {'detail': 'Invalid JSON body.'}
    event = event_from_webhook(payload)
    if not event.reference:
        return 400, {'status': 'rejected', 'detail': 'Missing transaction reference in webhook payload.'}

    if event.event == 'charge.success' and live_enabled():
        # Defence in depth: confirm the charge server-to-server before crediting anything.
        verified = verify_transaction(event.reference)
        if not verified.get('verified'):
            return 400, {'status': 'rejected', 'detail': f'Paystack API verification failed for {event.reference}.'}
        event.amount_minor = verified.get('amount_minor', event.amount_minor)
        event.currency = verified.get('currency') or event.currency
        event.metadata = trusted_metadata(event.reference, verified.get('metadata')) or event.metadata
        event.verified_via_api = True

    ok, message, _routed = dispatch(event, request=request)
    if not ok:
        return 400, {'status': 'rejected', 'detail': message}
    return 200, {'status': 'ok', 'detail': message}


def confirm_reference(reference: str, request=None) -> tuple[bool, str]:
    """
    Handle the payer returning from Paystack checkout (``?reference=...`` on the callback URL).
    Settles only after a successful server-to-server verification; safe to call repeatedly.
    """
    reference = (reference or '').strip()
    if not reference:
        return False, 'Missing payment reference.'
    verified = verify_transaction(reference)
    if not verified.get('verified'):
        status_val = verified.get('status') or verified.get('error') or 'not successful'
        return False, f'Payment {reference} is not confirmed yet ({status_val}). It will update automatically once Paystack confirms it.'
    event = ChargeEvent(
        event='charge.success',
        reference=reference,
        amount_minor=verified.get('amount_minor'),
        currency=verified.get('currency', ''),
        event_id=f'charge.success:{verified.get("id") or reference}',
        metadata=trusted_metadata(reference, verified.get('metadata')),
        verified_via_api=True,
    )
    ok, message, routed = dispatch(event, request=request)
    if not routed:
        return False, f'Payment {reference} is not linked to this account.'
    return ok, message


def simulate_sandbox_success(reference: str, amount: Decimal, currency: str, request=None) -> tuple[bool, str]:
    """Local development only: settle a sandbox checkout as if Paystack had sent charge.success."""
    if not sandbox_enabled():
        return False, 'Sandbox payments are disabled on this server.'
    event = ChargeEvent(
        event='charge.success',
        reference=reference,
        amount_minor=to_minor(amount),
        currency=(currency or '').upper(),
        event_id=f'evt_sandbox_{reference}',
        sandbox=True,
    )
    ok, message, routed = dispatch(event, request=request)
    if not routed:
        return False, f'Reference {reference} does not belong to any payment flow.'
    return ok, message
