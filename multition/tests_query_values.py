"""An id that no record can have, sent with a form, is "not found" and never an error page."""

from __future__ import annotations

import uuid

from django.http import Http404
from django.test import TestCase
from django.urls import reverse

from internships.models import InternshipEnrollment
from multition.query_values import id_or_none, sent_object_or_404, year_or_none
from multition.testing import make_user
from workspace.models import Department

WRONG = ('', 'abc', '-1', "1' OR '1'='1", '9' * 40, 'not-a-uuid', '\x00', str(uuid.uuid4()))


class SentIdTests(TestCase):
    def test_the_right_id_finds_the_record_and_a_wrong_one_nothing(self):
        department = Department.objects.create(name='Records', code='REC')
        self.assertEqual(sent_object_or_404(Department, f' {department.pk} '), department)
        self.assertEqual(sent_object_or_404(Department.objects.filter(code='REC'), str(department.pk)), department)
        for text in (None, *WRONG):
            with self.subTest(text=text), self.assertRaises(Http404):
                sent_object_or_404(Department, text)
        with self.assertRaises(Http404):
            sent_object_or_404(Department, str(department.pk), code='OTHER')

    def test_an_id_of_the_other_kind_is_no_id(self):
        self.assertIsNone(id_or_none(Department, str(uuid.uuid4())))
        self.assertIsNone(id_or_none(InternshipEnrollment, '1'))

    def test_a_year_has_four_digits(self):
        self.assertEqual(year_or_none(' 2026 '), 2026)
        for text in (None, '', 'abc', '0000', '\u00b2', '20266', '9' * 30):
            with self.subTest(text=text):
                self.assertIsNone(year_or_none(text))


class FormsOfStaffTests(TestCase):
    """One form for each page that takes the id of a record. ``None`` stands for a form without an action."""

    FORMS = (
        ('internships:admin_dashboard', 'assign_supervisor_mentor', 'enrollment_id'),
        ('internships:admin_dashboard', 'approve_completion', 'enrollment_id'),
        ('internships:admin_dashboard', 'issue_certificate', 'enrollment_id'),
        ('internships:admin_dashboard', 'revoke_certificate', 'certificate_id'),
        ('internships:recruitment_dashboard', 'set_opportunity_status', 'opportunity_id'),
        ('research:lims_eln', 'sign_eln', 'entry_pk'),
        ('research:pipelines_hub', 'retry_run', 'run_pk'),
        ('research:pipelines_hub', 'complete_run', 'run_pk'),
        ('research:pipelines_hub', 'stop_session', 'session_pk'),
        ('research:knowledge_hub', 'flag_query', 'query_pk'),
        ('research:calls_manage', 'set_journal', 'call_pk'),
        ('research:calls_manage', 'update_application', 'app_pk'),
        ('research:calls_manage', 'onboard_applicant', 'app_pk'),
        ('research:payments_ledger', 'grant_waiver', 'submission_pk'),
        ('research:payments_ledger', 'issue_refund', 'tx_pk'),
        ('research:partner_access_manage', 'toggle_grant', 'grant_id'),
        ('deployments:sandbox', None, 'package_id'),
    )

    def setUp(self):
        self.boss = make_user(is_staff=True, is_superuser=True)
        self.client.force_login(self.boss)

    def test_a_wrong_id_is_not_found(self):
        for page, action, field in self.FORMS:
            for text in ('abc', '9' * 40):
                with self.subTest(page=page, action=action, text=text):
                    data = {field: text, **({'action': action} if action else {})}
                    self.assertEqual(self.client.post(reverse(page), data).status_code, 404)

    def test_a_wrong_filter_in_an_address_shows_the_page(self):
        lists = (
            ('internships:opportunities_list', 'department'), ('internships:recruitment_dashboard', 'opportunity'),
            ('internships:admin_dashboard', 'department'), ('publishing:publications_repository', 'year'),
            ('research_public:papers_list', 'year'), ('research:lineage_visuals', 'study'), ('workspace:directory', 'department'),
            ('workspace:task_create', 'project'),
            ('internships:bulk_certificates', 'program'), ('publishing:issue_certificates', 'journal'),
            ('publishing:verify_certificate', 'journal'),
        )
        for page, name in lists:
            for text in ('abc', '9' * 40, '\u00b2', '0000'):
                with self.subTest(page=page, text=text):
                    self.assertEqual(self.client.get(reverse(page), {name: text}).status_code, 200)

    def test_a_wrong_supervisor_does_not_remove_the_present_one(self):
        supervisor = make_user()
        enrollment = InternshipEnrollment.objects.create(
            intern=make_user(), title='Data intern', department=Department.objects.create(name='Records'), supervisor=supervisor
        )
        for field in ('supervisor_id', 'mentor_id', 'department_id'):
            data = {'action': 'assign_supervisor_mentor', 'enrollment_id': enrollment.pk, field: 'abc'}
            self.assertEqual(self.client.post(reverse('internships:admin_dashboard'), data).status_code, 404)
            enrollment.refresh_from_db()
            self.assertEqual(enrollment.supervisor, supervisor)
