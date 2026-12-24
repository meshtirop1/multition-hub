"""
Atomic per-minute rate limits and monthly quota reservations backed by Django's cache.

Both limits reserve through cache.add() + cache.incr(), which maps to atomic SET NX + INCRBY on
Redis and stays thread-safe under LocMemCache in tests. The database remains the source of truth
for billing: quota keys are scoped to the local billing month, seed from InferenceJob totals on a
cache miss (start of a month or Redis restart), and clear when current-month billable jobs are
deleted.

When the cache backend is unreachable, both checks fail closed (LimitBackendUnavailable -> HTTP 503):
failing open would expose PostgreSQL to unthrottled bursts and let callers run past contracted
spending caps, whereas a 503 with Retry-After is safe to retry and creates no unbilled jobs.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from django.core.cache import cache
from django.db import transaction
from django.utils import timezone

try:
    from django_redis.exceptions import ConnectionInterrupted
except ImportError:  # pragma: no cover
    ConnectionInterrupted = ()  # type: ignore[assignment]

try:
    from redis.exceptions import RedisError
except ImportError:  # pragma: no cover
    RedisError = ()  # type: ignore[assignment]

logger = logging.getLogger(__name__)

RATE_LIMIT_TTL_SECONDS = 65
QUOTA_MONTH_END_MARGIN_SECONDS = 3600
DEFAULT_SANDBOX_RATE_LIMIT_PER_MINUTE = 60

CACHE_ERRORS: tuple[type[BaseException], ...] = tuple(
    err
    for err in (ConnectionInterrupted, RedisError, OSError)
    if isinstance(err, type) and issubclass(err, BaseException)
)


class LimitBackendUnavailable(RuntimeError):
    """The cache backend could not be reached to check or reserve a rate limit or quota."""


@dataclass(frozen=True)
class QuotaReservation:
    allowed: bool
    deployment_id: object
    units: int
    month_start: object
    current_usage: int
    reserved: bool = False


def current_billing_month_start(now=None):
    """Start of the current local calendar month, in the time zone that deployments.billing also uses."""
    current = now or timezone.now()
    if timezone.is_aware(current):
        current = timezone.localtime(current)
    return current.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _next_month_start(month_start):
    if month_start.month == 12:
        return month_start.replace(year=month_start.year + 1, month=1, day=1)
    return month_start.replace(month=month_start.month + 1, day=1)


def _quota_ttl_seconds(month_start, now=None) -> int:
    current = now or timezone.now()
    if timezone.is_aware(current):
        current = timezone.localtime(current)
    remaining = int((_next_month_start(month_start) - current).total_seconds())
    return max(60, remaining + QUOTA_MONTH_END_MARGIN_SECONDS)


def rate_limit_key(bucket: str, now=None) -> str:
    current = now or timezone.now()
    return f'deploy:rate:{bucket}:{current:%Y%m%d%H%M}'


def monthly_quota_key(deployment_id, month_start) -> str:
    return f'deploy:quota:{deployment_id}:{month_start:%Y%m}'


def _atomic_incr_with_seed(key: str, delta: int, *, seed, timeout: int) -> int:
    """
    Atomically increment an integer cache counter, seeding it via cache.add() on a miss.

    ``seed`` may be an int or a zero-argument callable invoked only on a cache miss.
    """
    try:
        value = cache.incr(key, delta)
    except ValueError:
        initial = int(seed() if callable(seed) else seed)
        cache.add(key, initial, timeout=timeout)
        try:
            value = cache.incr(key, delta)
        except ValueError:
            # Key expired or was evicted right between add() and incr(); retry once.
            initial = int(seed() if callable(seed) else seed)
            cache.add(key, initial, timeout=timeout)
            value = cache.incr(key, delta)
    if value is None:
        raise LimitBackendUnavailable('Cache backend returned no value for counter increment.')
    return int(value)


def _safe_decr(key: str, units: int) -> None:
    try:
        remaining = cache.decr(key, units)
    except ValueError:
        # Missing key (expired, invalidated or Redis restarted): DB holds the truth.
        return
    except CACHE_ERRORS as exc:
        logger.warning('Could not release quota reservation for %s: %s', key, type(exc).__name__)
        return
    if remaining is not None and int(remaining) < 0:
        try:
            cache.delete(key)
        except CACHE_ERRORS:
            pass


def reserve_rate_limit(bucket: str, limit: int, *, now=None) -> bool:
    """Atomically claim one request slot in the current minute window. Fails closed if the cache is down."""
    if limit <= 0:
        return False
    key = rate_limit_key(bucket, now=now)
    try:
        hits = _atomic_incr_with_seed(key, 1, seed=0, timeout=RATE_LIMIT_TTL_SECONDS)
    except CACHE_ERRORS as exc:
        logger.error('Rate limit cache unavailable for %s: %s', bucket, type(exc).__name__)
        raise LimitBackendUnavailable('Rate limit check is temporarily unavailable.') from exc
    return hits <= limit


def reserve_monthly_quota(deployment, units: int = 1, *, now=None) -> QuotaReservation:
    """
    Atomically reserve paid monthly quota units before a model runs.

    Test calls (units == 0) and unlimited contracts (monthly_call_quota == 0) skip the quota cache.
    On a cache miss (new month, Redis restart or eviction), the counter is seeded from the database
    via cache.add() so concurrent workers cannot overwrite one another.
    """
    month_start = current_billing_month_start(now)
    quota = deployment.monthly_call_quota
    if units <= 0 or quota == 0:
        return QuotaReservation(
            allowed=True,
            deployment_id=deployment.pk,
            units=0,
            month_start=month_start,
            current_usage=0,
            reserved=False,
        )

    key = monthly_quota_key(deployment.pk, month_start)
    ttl = _quota_ttl_seconds(month_start, now=now)
    try:
        new_total = _atomic_incr_with_seed(
            key,
            units,
            seed=lambda: deployment.current_month_usage(now=now),
            timeout=ttl,
        )
    except CACHE_ERRORS as exc:
        logger.error('Monthly quota cache unavailable for %s: %s', deployment.client_code, type(exc).__name__)
        raise LimitBackendUnavailable('Monthly quota check is temporarily unavailable.') from exc

    if new_total > quota:
        _safe_decr(key, units)
        return QuotaReservation(
            allowed=False,
            deployment_id=deployment.pk,
            units=0,
            month_start=month_start,
            current_usage=max(0, new_total - units),
            reserved=False,
        )

    return QuotaReservation(
        allowed=True,
        deployment_id=deployment.pk,
        units=units,
        month_start=month_start,
        current_usage=new_total,
        reserved=True,
    )


def release_monthly_quota(deployment_id, units: int = 1, *, at=None) -> None:
    """Give a previously reserved quota slot back when a call fails before the model answers."""
    if units <= 0:
        return
    key = monthly_quota_key(deployment_id, current_billing_month_start(at))
    _safe_decr(key, units)


def invalidate_monthly_quota(deployment_id, *, at=None) -> None:
    """Drop the cached monthly quota counter so the next call re-reads the database."""
    key = monthly_quota_key(deployment_id, current_billing_month_start(at))
    try:
        cache.delete(key)
    except CACHE_ERRORS as exc:
        logger.warning('Could not clear quota cache for %s: %s', key, type(exc).__name__)


def _on_inference_job_deleted(sender, instance, **kwargs) -> None:
    if not instance.billable_units or not instance.deployment_id or instance.created_at is None:
        return
    if instance.created_at < current_billing_month_start():
        return
    deployment_id = instance.deployment_id
    created_at = instance.created_at
    # Clear now (so tests inside a transaction see it immediately) and again after commit.
    invalidate_monthly_quota(deployment_id, at=created_at)
    transaction.on_commit(lambda: invalidate_monthly_quota(deployment_id, at=created_at))


def register_quota_signals() -> None:
    from django.db.models.signals import post_delete

    from deployments.models import InferenceJob

    post_delete.connect(
        _on_inference_job_deleted,
        sender=InferenceJob,
        dispatch_uid='deployments.invalidate_monthly_quota_on_job_delete',
    )
