"""
Apply a discount code to one fee.

Every paid flow calls ``redeem`` with the fee's scope, a stable key for the fee and its current
amount. The code is checked and its use recorded in one locked transaction, so ``max_uses`` cannot
be overrun by simultaneous checkouts. The flow then lowers the amount it charges (or marks the fee
waived when the code is 100%). A fee can carry only one code (``DiscountRedemption.target_key`` is
unique). Failed attempts are rate-limited per account or IP so codes cannot be guessed.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.utils import timezone

from payments.models import DiscountCode, DiscountRedemption, normalize_code

MAX_FAILED_ATTEMPTS = 10
ATTEMPT_WINDOW_SECONDS = 3600
NOT_VALID = 'That code is not valid for this fee.'


class DiscountError(Exception):
    """A code could not be applied; the message is safe to show the payer."""


@dataclass
class Restriction:
    """What the fee belongs to, matched against a code's optional restriction."""

    internship_opportunity_id: int | None = None
    research_call_id: int | None = None
    journal_id: int | None = None
    client_deployment_id: int | None = None


def money(value) -> Decimal:
    return Decimal(value).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def discounted(amount: Decimal, percent_off: int) -> Decimal:
    """Amount still owed after ``percent_off``; exactly zero for a 100% code."""
    if percent_off >= 100:
        return Decimal('0.00')
    return money(Decimal(amount) * (Decimal(100) - Decimal(percent_off)) / Decimal(100))


def redemption_for(target_key: str) -> DiscountRedemption | None:
    return DiscountRedemption.objects.select_related('code').filter(target_key=target_key).first()


def _attempt_key(request) -> str:
    from accounts.audit import get_client_ip

    user = getattr(request, 'user', None)
    if user is not None and user.is_authenticated:
        return f'discount-attempts:user:{user.pk}'
    return f'discount-attempts:ip:{get_client_ip(request) or "unknown"}'


def _too_many_attempts(request) -> bool:
    return request is not None and (cache.get(_attempt_key(request)) or 0) >= MAX_FAILED_ATTEMPTS


def _count_failure(request) -> None:
    if request is None:
        return
    key = _attempt_key(request)
    if cache.add(key, 1, timeout=ATTEMPT_WINDOW_SECONDS):
        return
    try:
        cache.incr(key)
    except ValueError:
        cache.set(key, 1, timeout=ATTEMPT_WINDOW_SECONDS)


def _check(code: DiscountCode, scope: str, restriction: Restriction, payer_user, payer_email: str) -> None:
    now = timezone.now()
    if not code.is_active:
        raise DiscountError(NOT_VALID)
    if code.valid_from and now < code.valid_from:
        raise DiscountError('That code is not active yet.')
    if code.valid_until and now >= code.valid_until:
        raise DiscountError('That code has expired.')
    if code.max_uses is not None and code.times_used >= code.max_uses:
        raise DiscountError('That code has been used the maximum number of times.')
    if code.applies_to not in {DiscountCode.AppliesTo.ANY, scope}:
        raise DiscountError(NOT_VALID)
    for name, required_id in code.restrictions().items():
        if getattr(restriction, f'{name}_id') != required_id:
            raise DiscountError(NOT_VALID)
    if code.one_use_per_person:
        who = Q()
        if payer_email:
            who |= Q(payer_email__iexact=payer_email)
        if payer_user is not None and getattr(payer_user, 'pk', None):
            who |= Q(payer_user=payer_user)
        if who and code.redemptions.filter(who).exists():
            raise DiscountError('You have already used this code.')


def redeem(
    *,
    raw_code: str,
    scope: str,
    target_key: str,
    target_label: str,
    amount: Decimal,
    currency: str,
    payer_email: str = '',
    payer_user=None,
    restriction: Restriction | None = None,
    request=None,
) -> DiscountRedemption:
    """Validate ``raw_code`` for this fee and record its use. Raises ``DiscountError`` with a payer-facing message."""
    code_text = normalize_code(raw_code)
    if not code_text:
        raise DiscountError('Enter a discount code.')
    if _too_many_attempts(request):
        raise DiscountError('Too many incorrect codes. Please try again in an hour.')
    if Decimal(amount) <= 0:
        raise DiscountError('There is nothing to pay on this fee.')
    if redemption_for(target_key):
        raise DiscountError('A discount code has already been applied to this fee.')
    if payer_user is not None and not getattr(payer_user, 'is_authenticated', True):
        payer_user = None

    try:
        with transaction.atomic():
            code = DiscountCode.objects.select_for_update().filter(code=code_text).first()
            if code is None:
                raise DiscountError(NOT_VALID)
            _check(code, scope, restriction or Restriction(), payer_user, payer_email)
            final = discounted(amount, code.percent_off)
            redemption = DiscountRedemption.objects.create(
                code=code,
                applies_to=scope,
                target_key=target_key[:140],
                target_label=target_label[:240],
                payer_user=payer_user,
                payer_email=payer_email or '',
                percent_off=code.percent_off,
                original_amount=money(amount),
                discount_amount=money(amount) - final,
                final_amount=final,
                currency=(currency or 'USD').upper(),
            )
            DiscountCode.objects.filter(pk=code.pk).update(times_used=F('times_used') + 1)
    except DiscountError:
        _count_failure(request)
        raise
    except IntegrityError as exc:  # another request applied a code to this fee at the same moment
        raise DiscountError('A discount code has already been applied to this fee.') from exc

    from accounts.audit import log_audit_event

    log_audit_event(
        action='payments.discount_code.redeemed',
        resource_type='discount_redemption',
        resource_id=str(redemption.pk),
        actor=payer_user,
        request=request,
        metadata={
            'code': code.code,
            'target': target_key,
            'percent_off': code.percent_off,
            'original_amount': str(redemption.original_amount),
            'final_amount': str(redemption.final_amount),
            'currency': redemption.currency,
        },
    )
    return redemption


def release(target_key: str, *, actor=None, request=None) -> bool:
    """Give back a discount code applied to an unpaid fee that was cancelled. Returns whether one was released."""
    key = target_key[:140]
    if actor is not None and not getattr(actor, 'is_authenticated', True):
        actor = None

    with transaction.atomic():
        code_id = (
            DiscountRedemption.objects.filter(target_key=key)
            .values_list('code_id', flat=True)
            .first()
        )
        if code_id is None:
            return False
        # Lock the code before the redemption, matching redeem(), so concurrent requests cannot deadlock.
        code = DiscountCode.objects.select_for_update().get(pk=code_id)
        redemption = (
            DiscountRedemption.objects.select_for_update()
            .filter(target_key=key, code=code)
            .first()
        )
        if redemption is None:
            return False
        redemption_id = str(redemption.pk)
        redemption.delete()
        DiscountCode.objects.filter(pk=code.pk, times_used__gt=0).update(times_used=F('times_used') - 1)

    from accounts.audit import log_audit_event

    log_audit_event(
        action='payments.discount_code.released',
        resource_type='discount_redemption',
        resource_id=redemption_id,
        actor=actor,
        request=request,
        metadata={
            'code': code.code,
            'target': key,
        },
    )
    return True


def describe(redemption: DiscountRedemption) -> str:
    """Short note for waiver reasons, receipts and messages."""
    if redemption.percent_off >= 100:
        return f'Discount code {redemption.code.code} (100% off, fee waived)'
    return (
        f'Discount code {redemption.code.code}: {redemption.percent_off}% off '
        f'({redemption.currency} {redemption.original_amount} reduced to {redemption.final_amount})'
    )
