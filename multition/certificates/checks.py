"""The public pages where anybody can check a certificate number, for interns and for reviewers."""

from __future__ import annotations

from django.http import HttpResponse
from django.urls import reverse

from multition.certificates.numbers import INTERN_PREFIX, REVIEWER_PREFIX
from publishing.services.rate_limit import check_rate_limit, rate_limit_exceeded_response


def refuse_too_many(request) -> HttpResponse | None:
    """One limit for both pages and for all accounts at one address, so nobody gets more guesses."""
    allowed, retry_after = check_rate_limit(
        request, scope='ims_cert_verify', limit=60, window_seconds=300, by_address=True
    )
    if allowed:
        return None
    return rate_limit_exceeded_response('Too many certificate verification requests. Please wait shortly.', retry_after)


def check_page(number: str, otherwise: str) -> str:
    """The address of the page that knows this number. ``otherwise`` is the page for any other number."""
    if number.startswith(REVIEWER_PREFIX):
        otherwise = 'publishing:verify_certificate_detail'
    elif number.startswith(INTERN_PREFIX):
        otherwise = 'internships:verify_certificate_detail'
    return reverse(otherwise, kwargs={'certificate_number': number})
