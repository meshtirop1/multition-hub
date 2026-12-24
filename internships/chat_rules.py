"""
Who talks to whom in the internship portal: one conversation for each enrollment, between the intern, the supervisor
and the mentor. ``internships.permissions.can_view_enrollment`` decides, each time somebody asks.
"""

from __future__ import annotations

from django.db.models import Q
from django.urls import reverse

from accounts.portals import INTERNSHIPS
from chat.channels import Channel, Heading, Seat, register_channel
from internships.models import InternshipEnrollment
from internships.permissions import can_view_enrollment

ENDED = (
    InternshipEnrollment.Status.COMPLETED, InternshipEnrollment.Status.ALUMNI, InternshipEnrollment.Status.TERMINATED,
)


def _name(person) -> str:
    return person.full_name or person.email


class EnrollmentChannel(Channel):
    portal = INTERNSHIPS
    model = InternshipEnrollment
    frame = 'internships/base_portal.html'
    mail_prefix = 'Multition Internships'
    audit_action = 'internships.chat'
    audit_type = 'internship_conversation'
    closed_text = 'This internship has ended, so no more messages can be sent. You can still read the messages.'
    open_rule = ~Q(status__in=ENDED)

    def seat(self, person, record_id) -> Seat | None:
        enrollment = InternshipEnrollment.objects.select_related('intern').filter(pk=record_id).first()
        if enrollment is None or not can_view_enrollment(person, enrollment):
            return None
        heading = self.heading(person, enrollment)
        if person.pk == enrollment.intern_id:
            back = f'{reverse("internships:intern_dashboard")}?enrollment={enrollment.reference_number}', 'Internship workspace'
        else:
            back = reverse('internships:supervisor_intern_detail', args=[enrollment.reference_number]), 'Page of the intern'
        return Seat(
            channel=self, person=person, record=enrollment, is_open=enrollment.status not in ENDED,
            title=heading.title, text=heading.text, back_url=back[0], back_label=back[1],
            hints=(
                'The intern, the supervisor and the mentor read this. The coordinators of the programme can open it too.',
                'Do not write passwords or anything about patients here.',
            ),
            passing_by=person.pk not in (enrollment.intern_id, enrollment.supervisor_id, enrollment.mentor_id),
        )

    def mine(self, person):
        return InternshipEnrollment.objects.filter(
            Q(intern=person) | Q(supervisor=person) | Q(mentor=person)
        ).select_related('intern')

    def heading(self, person, record) -> Heading:
        who = 'Your supervisor and mentor' if person.pk == record.intern_id else _name(record.intern)
        return Heading(who, f'{record.title}, {record.reference_number}')

    def writer(self, viewer, record, author) -> str:
        if author is None:
            return 'Deleted account'
        part = {record.mentor_id: 'mentor', record.supervisor_id: 'supervisor', record.intern_id: 'intern'}.get(author.pk)
        return f'{_name(author)}, {part}' if part else _name(author)

    def audience(self, record) -> list:
        people = {person.pk: person for person in (record.intern, record.supervisor, record.mentor) if person}
        return [person for person in people.values() if person.is_active and self._wants_email(person)]

    def _wants_email(self, person) -> bool:
        profile = getattr(person, 'internship_profile', None)
        return profile is None or profile.email_notifications_enabled

    def mail_topic(self, record) -> str:
        return f'internship {record.reference_number}'

    def audit_details(self, record) -> dict:
        return {'enrollment': record.reference_number}

    def menu(self, person) -> dict:
        from internships.portal_views import _ims_nav_context

        return _ims_nav_context(person)


def register() -> None:
    register_channel(EnrollmentChannel())
