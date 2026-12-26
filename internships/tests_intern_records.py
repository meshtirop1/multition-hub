"""What an intern can change in their own records, and who can open the records of interns."""

from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, UserRoleAssignment
from accounts.portals import INTERNSHIPS
from internships.models import (
    AttendanceRecord,
    InternProject,
    InternshipEnrollment,
    InternshipProfile,
    LearningCompletion,
    LearningResource,
)
from multition.testing import make_application, make_internship_setup, make_user


class InternRecordTests(TestCase):
    def setUp(self):
        self.department, program, self.position = make_internship_setup()
        self.supervisor = make_user()
        self.intern = make_user(portal=INTERNSHIPS)
        self.enrollment = InternshipEnrollment.objects.create(
            intern=self.intern, opportunity=self.position, program=program, title='Placement', department=self.department,
            supervisor=self.supervisor, category=self.position.category, status=InternshipEnrollment.Status.ACTIVE,
            start_date=timezone.localdate() - timedelta(days=30), attendance_enabled=True, learning_enabled=True,
        )
        self.client.force_login(self.intern)

    def address(self, name):
        return reverse(f'internships:{name}', args=[self.enrollment.reference_number])

    def log(self, day, hours):
        return self.client.post(self.address('intern_attendance'), {
            'action': 'log_attendance', 'work_date': day.isoformat(), 'hours_logged': hours, 'status': 'present',
        }, follow=True)

    def test_an_approved_day_stays_as_it_was_approved(self):
        day = timezone.localdate() - timedelta(days=2)
        self.log(day, '1.0')
        self.log(day, '2.0')
        record = AttendanceRecord.objects.get()
        self.assertEqual(record.hours_logged, Decimal('2.0'))
        AttendanceRecord.objects.update(supervisor_approved=True, approved_by=self.supervisor)
        self.assertContains(self.log(day, '12.0'), 'already approved')
        record.refresh_from_db()
        self.assertEqual((record.hours_logged, record.supervisor_approved), (Decimal('2.0'), True))

    def test_only_the_resources_on_the_page_can_be_completed(self):
        other = InternProject.objects.create(title='Other', department=self.department, supervisor=self.supervisor)
        hidden = LearningResource.objects.create(title='Hidden resource', project=other, resource_type='tutorial')
        answer = self.client.post(self.address('intern_learning'), {'resource_id': hidden.pk})
        self.assertEqual(answer.status_code, 404)
        self.assertFalse(LearningCompletion.objects.exists())

    def test_a_score_is_a_number_from_0_to_100(self):
        resource = LearningResource.objects.create(title='Open', resource_type='tutorial')
        for score in ('abc', '-1', '101', '99999', 'NaN', 'Infinity'):
            answer = self.client.post(
                self.address('intern_learning'), {'resource_id': resource.pk, 'assessment_score': score}, follow=True
            )
            self.assertContains(answer, 'from 0 to 100', msg_prefix=score)
        self.assertFalse(LearningCompletion.objects.exists())
        for score, kept in (('87.5', Decimal('87.5')), ('', None)):
            self.client.post(self.address('intern_learning'), {'resource_id': resource.pk, 'assessment_score': score})
            self.assertEqual(LearningCompletion.objects.get().assessment_score, kept)


class WhoSeesApplicationsTests(TestCase):
    def test_the_staff_mark_alone_opens_nothing(self):
        position = make_internship_setup()[2]
        application = make_application(position, make_user(portal=INTERNSHIPS))
        director, manager = make_user(), make_user()
        InternshipProfile.objects.create(user=director, is_director=True)
        role = Role.objects.create(slug='people', name='People', can_manage_users=True)
        UserRoleAssignment.objects.create(user=manager, role=role)
        pages = (
            reverse('internships:recruitment_application_review', args=[application.application_number]),
            reverse('internships:bulk_certificates'),
        )
        for person, status in (
            (make_user(is_staff=True), 403), (director, 200), (manager, 200), (make_user(is_superuser=True), 200),
        ):
            self.client.force_login(person)
            for page in pages:
                self.assertEqual(self.client.get(page).status_code, status, page)
