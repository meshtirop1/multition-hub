"""
Paid work for clients: sample services of the Health division and requests at every step.

Every name, price and text is made up and says "Sample". The scenario calls the same step functions as the
pages, so the records look exactly like real ones.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

from demo_data.accounts import DemoAccount

SERVICES_ACCOUNTS = [
    DemoAccount("service_manager", "service.manager", "Lydia Maina", "Services", "Division manager"),
    DemoAccount("service_coordinator", "service.coordinator", "Tom Barasa", "Services", "Service coordinator"),
    DemoAccount("service_finance", "service.finance", "Rose Adhiambo", "Services", "Finance officer for services"),
    DemoAccount("service_member", "service.member", "Eric Lagat", "Services", "Project member"),
    DemoAccount("client_owner", "client.owner", "Miriam Tesfaye", "Services", "Client owner"),
    DemoAccount("client_reviewer", "client.reviewer", "Hassan Juma", "Services", "Client reviewer"),
]

CLIENT = "Sample Client Organization"
OFFERINGS = (
    ("sample-image-labelling", "Sample: image labelling",
     "A made-up service for trying out the pages. We mark what you name in your pictures, and a second person "
     "checks each one.",
     "What should we mark in the pictures?\nWho checks the result on your side? (optional)", 3),
    ("sample-data-review", "Sample: data review",
     "A made-up service for trying out the pages. We read your data set and list what is missing or does not fit.",
     "", None),
)


def _set_up(u):
    """The sample services, the client organization and who may do what. Returns the services and the client."""
    from accounts.models import Role
    from accounts.role_services import grant_role
    from divisions.models import Division
    from research.models import PartnerOrganization
    from services import access_rules
    from services.models import ServiceOffering
    from services.requests import PARTNER_ROLE

    division = Division.objects.get(slug="health")
    client = PartnerOrganization.objects.create(
        name=CLIENT, country="Kenya", institution_type=PartnerOrganization.InstitutionType.OTHER
    )
    partner, _ = Role.objects.get_or_create(
        slug=PARTNER_ROLE, defaults={"name": "Clinical Validation Partner", "can_access_partner_portal": True}
    )
    for key, role, place in (
        ("service_manager", "division-manager", division),
        ("service_coordinator", access_rules.COORDINATOR, division),
        ("service_finance", access_rules.FINANCE, division),
        ("client_owner", access_rules.CLIENT_OWNER, client),
        ("client_owner", partner.slug, None),
        ("client_reviewer", access_rules.CLIENT_REVIEWER, client),
        ("client_reviewer", partner.slug, None),
    ):
        grant_role(u[key], role, place, note="Demo data.")
        u[key]._live_grants = None
    offerings = [
        ServiceOffering.objects.create(
            division=division, slug=slug, name=name, summary=summary, questions=questions, reply_days=days,
            position=number, is_active=True,
        )
        for number, (slug, name, summary, questions, days) in enumerate(OFFERINGS)
    ]
    return offerings, client


def seed(ctx):
    from services import invoicing, messages, projects, quotes, requests

    u = ctx.users
    (labelling, review), client = _set_up(u)
    owner, manager, coordinator = u["client_owner"], u["service_manager"], u["service_coordinator"]
    today = timezone.localdate()

    def ask(offering, words, much, *, signed_in=True):
        questions = [question for question, _required in offering.question_list]
        return requests.send_request(
            offering,
            submission_key=uuid.uuid4(),
            details={
                "contact_name": owner.full_name if signed_in else "Sample Visitor",
                "contact_email": owner.email if signed_in else "visitor@demo.multition.test",
                "organization_name": CLIENT if signed_in else "Sample Clinic",
                "country": "Kenya", "what_they_have": words, "how_much": much,
                "needed_by": today + timedelta(days=45), "says_personal_data": "no",
                "answers": [{"question": question, "answer": "Sample answer."} for question in questions],
            },
            user=owner if signed_in else None,
            organization=client if signed_in else None,
        )[0]

    def scoped(*args):
        record = requests.take(ask(*args), by=coordinator)
        return requests.save_scope(record, personal_data=False, legal_note="", by=coordinator)

    def quoted(record, *prices, send=True):
        draft = quotes.save_draft(
            record,
            details={
                "currency": "USD", "terms": "Sample terms, for trying out the pages only.",
                "valid_until": today + timedelta(days=30), "payment_days": 14,
            },
            milestones=[
                {
                    "title": f"Sample part {number}", "description": "What the client gets in this part.",
                    "amount": Decimal(price), "due_on": today + timedelta(days=14 * number), "change_rounds": 2,
                }
                for number, price in enumerate(prices, start=1)
            ],
            by=coordinator,
        )
        quote = quotes.submit(draft, by=coordinator)
        return quotes.approve(quote, by=manager) if send else quote

    ask(review, "Sample request from the public form.", "One table", signed_in=False)
    scoped(review, "Sample request we are still talking about.", "Three tables")
    quoted(scoped(labelling, "Sample request with a quote to approve.", "200 pictures"), "120.00", send=False)
    quoted(scoped(labelling, "Sample request with a quote for the client.", "400 pictures"), "180.00", "90.50")
    requests.decline(
        scoped(review, "Sample request we cannot do.", "Not known"), reason="Sample reason.", by=manager
    )

    project = quotes.accept_quote(
        quoted(scoped(labelling, "Sample project under way.", "900 pictures"), "250.00", "250.00", "99.95"),
        full_name=owner.full_name, by=owner,
    )
    projects.add_member(project, u["service_member"].email, by=manager)
    messages.send_message(project.request, "Sample message from the client.", by=owner, from_client=True)
    messages.send_message(project.request, "Sample answer from the team.", by=coordinator, from_client=False)
    first, second, _third = project.milestones.order_by("position")
    paid = projects.accept_delivery(
        projects.deliver(first, note="Sample delivery of part 1.", by=coordinator), by=owner
    )
    invoicing.record_bank_payment(paid, bank_reference="SAMPLE-0001", by=u["service_finance"])
    delivery = projects.deliver(second, note="Sample delivery of part 2.", by=coordinator)
    projects.ask_for_changes(delivery, note="Sample request for a change.", by=owner)
    second.refresh_from_db()
    projects.deliver(second, note="Sample delivery of part 2, changed.", by=coordinator)

    ctx.expect(project.invoices.filter(status="paid").count() == 1, "The first sample invoice was not paid.")
    ctx.record("Services", "2 sample services, 6 requests at different steps, 1 project with a paid invoice")
