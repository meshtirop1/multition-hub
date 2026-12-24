"""Shortcuts for tests of the monthly invoices."""

from __future__ import annotations

from datetime import timedelta

from deployments.billing import generate_deployment_invoice
from deployments.limits import current_billing_month_start
from deployments.models import ClientDeployment, InferenceJob

A_LONG_TIME_AGO = timedelta(days=100)


def move_calls_to_last_month(deployment: ClientDeployment) -> None:
    """Only a month that is over can be billed, and a test makes its calls today."""
    InferenceJob.objects.filter(deployment=deployment).update(created_at=current_billing_month_start() - timedelta(days=1))


def bill_last_month(deployment: ClientDeployment, **options):
    move_calls_to_last_month(deployment)
    return generate_deployment_invoice(deployment, **options)
