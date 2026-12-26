"""The research desk, tried by ordinary research managers, reviewers and finance staff. Nobody here is a superuser."""

from decimal import Decimal
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditEvent, Role, UserRoleAssignment
from multition.testing import make_user
from research import paystack
from research.models import (
    EditorialDecision,
    FeeRule,
    ManuscriptSubmission,
    PaymentTransaction,
    PeerReviewAssignment,
    ResearcherProfile,
)

Status = ManuscriptSubmission.Status
FAKE_DOI = '10.5555/mlt.2026.ms-desk-1'
REAL_DOI = '10.1234/real.2026.7'
# The fee of these tests as a number of its own. The random ids in links and options can contain the same digits.
FEE_AMOUNT = r'(?:(?<![\w-])|(?<=USD))151(?![\w-])'


class DeskCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.manager = cls.person('Rose Achieng', can_access_research=True, can_manage_research=True)
        cls.manager_two = cls.person('Peter Kamau', can_access_research=True, can_manage_research=True)
        cls.finance = cls.person('Faith Naliaka', can_access_finance=True)
        cls.reader_one = cls.person('Omar Hassan', can_access_research=True)
        cls.reader_two = cls.person('Lucy Wambui', can_access_research=True)
        cls.paper = cls.make_paper('MS-DESK-1')

    @classmethod
    def person(cls, full_name, **rights):
        user = make_user(full_name=full_name)
        if rights:
            slug = '-'.join(sorted(rights))
            role, _ = Role.objects.get_or_create(slug=slug[:64], defaults={'name': slug[:100], **rights})
            UserRoleAssignment.objects.create(user=user, role=role)
        return user

    @classmethod
    def make_paper(cls, code, **extra):
        fields = {
            'title': f'Paper {code}', 'abstract': 'Abstract.', 'authors_text': 'Jane Writer, City Hospital, jane@writer.example',
            'corresponding_email': 'jane@writer.example', 'status': Status.UNDER_REVIEW,
        }
        return ManuscriptSubmission.objects.create(submission_code=code, **{**fields, **extra})

    def review(self, reviewer, paper=None, **extra):
        fields = {'recommendation': 'accept', 'completed_at': timezone.now(), 'comments_to_author': 'Good.'}
        return PeerReviewAssignment.objects.create(
            submission=paper or self.paper, reviewer=reviewer, **{**fields, **extra}
        )

    def two_reviews(self, paper=None):
        self.review(self.reader_one, paper)
        self.review(self.reader_two, paper)

    def desk(self, person, action, paper=None, **data):
        """Post an action on the page of the paper. Returns the page that follows, and reads the paper again."""
        paper = paper or self.paper
        self.client.force_login(person)
        response = self.client.post(
            reverse('research:submission_detail', args=[paper.pk]), {'action': action, **data}, follow=True
        )
        paper.refresh_from_db()
        return response

    def open_page(self, person, paper=None):
        self.client.force_login(person)
        return self.client.get(reverse('research:submission_detail', args=[(paper or self.paper).pk]), follow=True)

    def decide(self, person, decision='accept', paper=None, **data):
        return self.desk(person, 'record_decision', paper, decision=decision, rationale='Because of the reviews.', **data)

    def free_of_fees(self, paper=None):
        PaymentTransaction.objects.create(
            reference=f'WVR-{(paper or self.paper).submission_code}', submission=paper or self.paper, payer_email='x@x.example',
            amount_usd=Decimal('0'), status=PaymentTransaction.Status.WAIVED,
        )


class OwnPaperTests(DeskCase):
    def assert_locked_out(self, person, paper):
        """Every action on the desk, with the reviews in place so that only the conflict can stop them."""
        self.two_reviews(paper)
        before = paper.status
        self.decide(person, paper=paper)
        self.assertEqual(paper.status, before)
        self.assertFalse(paper.editorial_decisions.exists())
        self.desk(person, 'assign_reviewer', paper, reviewer_pk=self.manager_two.pk)
        self.desk(person, 'submit_review', paper, recommendation='accept', coi_declared_none='on')
        self.assertEqual(paper.peer_reviews.count(), 2)
        self.desk(person, 'update_validations', paper, status='screening', copyediting_status='pending',
                  license_spdx='CC-BY-4.0', notice_type='none', validation_ethics_passed='on')
        self.assertFalse(paper.validation_ethics_passed)
        self.desk(person, 'run_ai_prescreen', paper)
        self.assertEqual(paper.ai_screening_note, '')
        EditorialDecision.objects.create(submission=paper, editor=self.manager_two, decision='accept', rationale='Fine.')
        self.desk(person, 'publish_paper', paper)
        self.assertEqual(paper.status, Status.APPROVED)
        ManuscriptSubmission.objects.filter(pk=paper.pk).update(status=Status.PUBLISHED, published_at=timezone.now())
        self.desk(person, 'post_notice', paper, notice_type='correction', notice_text='My own words.')
        self.assertEqual(paper.notice_text, '')
        self.assertTrue(AuditEvent.objects.filter(
            actor=person, action='research.manuscript.conflict_of_interest', outcome=AuditEvent.Outcome.DENIED,
        ).exists())

    def test_the_submitter(self):
        self.assert_locked_out(self.manager, self.make_paper('MS-OWN-1', corresponding_author=self.manager))

    def test_the_address_of_the_corresponding_author_without_an_account(self):
        self.assert_locked_out(self.manager, self.make_paper('MS-OWN-2', corresponding_email=self.manager.email.upper()))

    def test_an_address_in_the_author_list(self):
        self.assert_locked_out(
            self.manager, self.make_paper('MS-OWN-3', authors_text=f'A. Other; B. Third <{self.manager.email}>')
        )

    def test_the_orcid_in_the_author_list(self):
        ResearcherProfile.objects.create(user=self.manager, orcid='https://orcid.org/0000-0002-1825-0097')
        self.assert_locked_out(self.manager, self.make_paper('MS-OWN-4', authors_text='R. A. (ORCID: 0000-0002-1825-0097)'))

    def test_a_name_that_looks_the_same_needs_a_second_person(self):
        paper = self.make_paper('MS-OWN-5', authors_text='Jane Writer, City Hospital; R. Achieng, Lake University')
        self.assertContains(self.open_page(self.manager, paper), 'Ask another research manager')
        self.assert_locked_out(self.manager, paper)

    def test_the_second_person_can_handle_it(self):
        paper = self.make_paper('MS-OWN-6', authors_text='R. Achieng, Lake University')
        self.two_reviews(paper)
        self.decide(self.manager_two, paper=paper)
        self.assertEqual(paper.status, Status.APPROVED)

    def test_an_account_without_a_name_cannot_be_compared(self):
        nameless = self.person('', can_access_research=True, can_manage_research=True)
        self.assertContains(self.open_page(nameless), 'has no full name')

    def test_a_superuser_too(self):
        chief = make_user(full_name='Sam Root', is_staff=True, is_superuser=True)
        self.assert_locked_out(chief, self.make_paper('MS-OWN-9', corresponding_author=chief))

    def test_the_author_does_not_see_the_reviews_of_the_own_paper(self):
        paper = self.make_paper('MS-OWN-7', corresponding_author=self.manager)
        self.review(self.reader_one, paper, confidential_to_editor='Only for the editor.')
        self.assertNotContains(self.open_page(self.manager, paper), 'Only for the editor.')

    def test_an_author_cannot_be_the_reviewer(self):
        paper = self.make_paper('MS-OWN-8', authors_text='Omar Hassan, City Hospital', corresponding_email='j@w.example')
        self.desk(self.manager, 'assign_reviewer', paper, reviewer_pk=self.reader_one.pk)
        self.assertFalse(paper.peer_reviews.exists())


class NameComparisonTests(DeskCase):
    def test_names(self):
        from research.desk_rules import name_in_authors

        same = [
            ('Meshack Tirop', 'Meshack Tirop, Nairobi'),
            ('Dr. Meshack Tirop', 'TIROP, Meshack'),
            ('Meshack Tirop', 'M. Tirop and J. Doe'),
            ('Meshack Tirop', 'Tirop M'),
            ('Meshack Kiprop Tirop', 'Meshack K. Tirop'),
            ('José Álvarez', 'Jose Alvarez'),
            ('Madonna', 'Madonna, London'),
        ]
        other = [
            ('Meshack Tirop', 'Meshack Doe, Nairobi; Jane Tirop, Eldoret'),
            ('Rose Achieng', 'Jane Writer, City Hospital'),
            ('Li Wu', 'Jane Writer, Wuhan'),
        ]
        for name, authors in same:
            self.assertTrue(name_in_authors(name, authors), (name, authors))
        for name, authors in other:
            self.assertFalse(name_in_authors(name, authors), (name, authors))


class DecisionTests(DeskCase):
    def test_accepting_needs_two_reviews(self):
        self.decide(self.manager)
        self.assertEqual(self.paper.status, Status.UNDER_REVIEW)
        self.review(self.reader_one)
        self.assertContains(self.decide(self.manager), 'needs 2 completed reviews')
        self.assertEqual(self.paper.status, Status.UNDER_REVIEW)
        self.review(self.reader_two)
        self.decide(self.manager)
        self.assertEqual(self.paper.status, Status.APPROVED)

    def test_reviews_that_do_not_count(self):
        self.review(self.reader_one)
        self.review(self.manager)  # The person who decides.
        self.review(self.reader_two, completed_at=None)
        self.review(self.finance, coi_declared_none=False)
        self.review(self.manager_two, recommendation='pending')
        self.review(self.reader_one, round_number=2)  # The same person again.
        self.review(self.person('Jane Writer'))  # An author.
        self.decide(self.manager)
        self.assertEqual(self.paper.status, Status.UNDER_REVIEW)

    def test_the_exception_needs_a_reason_and_leaves_a_trace(self):
        self.review(self.reader_one)
        self.decide(self.manager, review_exception_reason='Too short')
        self.assertEqual(self.paper.status, Status.UNDER_REVIEW)
        reason = 'The second reviewer fell ill and the topic is very narrow.'
        self.decide(self.manager, review_exception_reason=reason)
        self.assertEqual(self.paper.status, Status.APPROVED)
        self.assertIn(reason, self.paper.editorial_decisions.get().rationale)
        event = AuditEvent.objects.get(action='research.editorial_decision.review_exception')
        self.assertEqual((event.actor, event.metadata['completed'], event.metadata['needed']), (self.manager, 1, 2))

    def test_rejecting_and_asking_for_a_revision_need_no_reviews(self):
        self.decide(self.manager, 'revise')
        self.assertEqual(self.paper.status, Status.REVISION_REQUESTED)
        self.decide(self.manager, 'reject')
        self.assertEqual(self.paper.status, Status.REJECTED)

    def test_the_status_form_cannot_make_a_decision(self):
        for status in ('approved', 'published', 'retracted', 'rejected'):
            self.desk(self.manager, 'update_validations', status=status, copyediting_status='pending',
                      license_spdx='CC-BY-4.0', notice_type='none')
            self.assertEqual(self.paper.status, Status.UNDER_REVIEW, status)

    def test_the_status_form_cannot_undo_a_decision(self):
        for status in ('approved', 'rejected', 'published', 'retracted'):
            paper = self.make_paper(f'MS-DONE-{status}', status=status, published_at=timezone.now())
            self.desk(self.manager, 'update_validations', paper, status='screening', copyediting_status='pending',
                      license_spdx='CC-BY-4.0', notice_type='none', validation_ethics_passed='on')
            self.assertEqual(paper.status, status)
            self.assertTrue(paper.validation_ethics_passed)

    def test_the_status_form_still_moves_a_paper_along(self):
        self.desk(self.manager, 'update_validations', status='screening', copyediting_status='pending',
                  license_spdx='CC-BY-4.0', notice_type='none')
        self.assertEqual(self.paper.status, Status.SCREENING)

    def test_a_published_paper_gets_no_new_decision(self):
        paper = self.make_paper('MS-OUT', status=Status.PUBLISHED, published_at=timezone.now())
        self.two_reviews(paper)
        for decision in ('accept', 'reject', 'revise'):
            self.decide(self.manager, decision, paper)
            self.assertEqual(paper.status, Status.PUBLISHED)

    def test_nobody_appoints_themselves_as_a_reviewer(self):
        self.desk(self.manager, 'assign_reviewer', reviewer_pk=self.manager.pk)
        self.desk(self.manager, 'submit_review', recommendation='accept', coi_declared_none='on')
        self.assertFalse(self.paper.peer_reviews.exists())

    def test_a_review_is_closed_after_the_decision(self):
        review = self.review(self.reader_one)
        self.decide(self.manager, 'reject')
        self.desk(self.reader_one, 'submit_review', recommendation='reject', coi_declared_none='on')
        review.refresh_from_db()
        self.assertEqual(review.recommendation, 'accept')


class PublishingTests(DeskCase):
    def accepted(self):
        self.two_reviews()
        self.decide(self.manager)
        self.free_of_fees()

    def test_publishing_an_accepted_paper_makes_no_doi(self):
        self.accepted()
        self.desk(self.manager, 'publish_paper')
        self.assertEqual((self.paper.status, self.paper.doi), (Status.PUBLISHED, ''))

    def test_a_later_rejection_cancels_the_acceptance(self):
        self.accepted()
        self.decide(self.manager_two, 'reject')
        self.desk(self.manager, 'publish_paper')
        self.assertEqual(self.paper.status, Status.REJECTED)

    def test_a_paper_that_was_only_set_to_approved_needs_a_decision(self):
        paper = self.make_paper('MS-HAND', status=Status.APPROVED)
        self.free_of_fees(paper)
        self.desk(self.manager, 'publish_paper', paper)
        self.assertEqual(paper.status, Status.APPROVED)

    def test_an_old_acceptance_by_an_author_does_not_count(self):
        paper = self.make_paper('MS-SELF', corresponding_author=self.manager_two)
        EditorialDecision.objects.create(submission=paper, editor=self.manager_two, decision='accept', rationale='Mine.')
        self.free_of_fees(paper)
        self.desk(self.manager, 'publish_paper', paper)
        self.assertEqual(paper.status, Status.APPROVED)

    def test_publishing_twice_keeps_the_date(self):
        self.accepted()
        self.desk(self.manager, 'publish_paper')
        first = self.paper.published_at
        self.desk(self.manager, 'publish_paper')
        self.assertEqual(self.paper.published_at, first)

    def test_an_open_fee_holds_the_paper_without_showing_the_amount(self):
        FeeRule.objects.create(name='Fee', amount_usd=Decimal('151.00'))
        self.two_reviews()
        self.decide(self.manager)
        response = self.desk(self.manager, 'publish_paper')
        self.assertEqual(self.paper.status, Status.APPROVED)
        self.assertNotRegex(response.content.decode(), FEE_AMOUNT)

    def test_a_notice_only_on_a_public_paper_and_only_a_known_one(self):
        self.desk(self.manager, 'post_notice', notice_type='retraction', notice_text='Never published.')
        self.assertEqual(self.paper.status, Status.UNDER_REVIEW)
        paper = self.make_paper('MS-OUT', status=Status.PUBLISHED, published_at=timezone.now())
        self.desk(self.manager, 'post_notice', paper, notice_type='anything', notice_text='Text.')
        self.assertEqual(paper.notice_text, '')
        self.desk(self.manager, 'post_notice', paper, notice_type='retraction', notice_text='The data were wrong.')
        self.assertEqual(paper.status, Status.RETRACTED)


class InventedDoiTests(DeskCase):
    def public_answers(self, paper):
        """Everything a visitor or a programme can read about the paper."""
        self.client.logout()
        pages = [
            reverse('research_public:papers_list'),
            reverse('research_public:paper_detail', args=[paper.slug]),
            reverse('research_public:paper_bibtex', args=[paper.slug]),
            reverse('research_public:paper_ris', args=[paper.slug]),
            '/api/v1/public/papers/',
            f'/api/v1/public/papers/{paper.slug}/',
            reverse('website:rss_feed'),
        ]
        return {page: self.client.get(page) for page in pages}

    def test_a_visitor_never_sees_it(self):
        paper = self.make_paper('MS-FAKE', status=Status.PUBLISHED, published_at=timezone.now(), doi=FAKE_DOI)
        for page, response in self.public_answers(paper).items():
            text = response.content.decode()
            self.assertNotIn('10.5555', text, page)
            self.assertNotIn('citation_doi', text, page)
        paper.refresh_from_db()
        self.assertEqual(paper.doi, FAKE_DOI)

    def test_the_other_ways_to_write_it(self):
        for number, doi in enumerate(('https://doi.org/10.5555/abc', 'doi:10.5555/abc', ' 10.5555/ABC')):
            paper = self.make_paper(f'MS-FAKE-{number}', status=Status.PUBLISHED, published_at=timezone.now(), doi=doi)
            self.assertNotContains(self.client.get(paper.get_absolute_url()), '10.5555')

    def test_a_real_doi_stays_on_the_page(self):
        paper = self.make_paper('MS-REAL', status=Status.PUBLISHED, published_at=timezone.now(), doi=REAL_DOI)
        answers = self.public_answers(paper)
        self.assertContains(answers[paper.get_absolute_url()], f'<meta name="citation_doi" content="{REAL_DOI}">')
        self.assertContains(answers[paper.get_absolute_url()], f'https://doi.org/{REAL_DOI}')
        self.assertContains(answers[reverse('research_public:paper_bibtex', args=[paper.slug])], REAL_DOI)
        self.assertContains(answers[reverse('research_public:paper_ris', args=[paper.slug])], f'DO  - {REAL_DOI}')

    def test_staff_pages_and_the_form(self):
        paper = self.make_paper('MS-FAKE', status=Status.PUBLISHED, published_at=timezone.now(), doi=FAKE_DOI)
        for url in (
            reverse('research:submissions_desk'), reverse('research:submission_detail', args=[paper.pk]),
            reverse('research:overview'), '/api/v1/research/submissions/',
        ):
            self.client.force_login(self.manager)
            self.assertNotContains(self.client.get(url), '10.5555/')
        form = {'copyediting_status': 'completed', 'license_spdx': 'CC-BY-4.0', 'notice_type': 'none'}
        self.desk(self.manager, 'update_validations', paper, doi='', **form)
        self.assertEqual((paper.doi, paper.copyediting_status), (FAKE_DOI, 'completed'))
        self.desk(self.manager, 'update_validations', paper, doi='10.5555/new', **form)
        self.assertEqual(paper.doi, FAKE_DOI)
        self.desk(self.manager, 'update_validations', paper, doi=REAL_DOI, **form)
        self.assertEqual(paper.doi, REAL_DOI)


class PaymentTests(DeskCase):
    def setUp(self):
        FeeRule.objects.create(name='Fee', amount_usd=Decimal('151.00'))
        self.payment = PaymentTransaction.objects.create(
            reference='MLT-PAY-SECRET', submission=self.paper, payer_email='payer@writer.example', amount_usd=Decimal('151.00'),
            status=PaymentTransaction.Status.PAID, paid_at=timezone.now(),
        )
        self.page = reverse('research:payments_ledger')

    def waive(self, person, paper, reason='Low income country.', fee_type='publication_fee'):
        self.client.force_login(person)
        return self.client.post(self.page, {
            'action': 'grant_waiver', 'submission_pk': paper.pk, 'fee_type': fee_type, 'waiver_reason': reason,
        }, follow=True)

    def test_only_finance_opens_the_payments(self):
        urls = (self.page, reverse('research:payments_export_csv'), '/api/v1/research/payments/')
        for person, code in ((self.manager, 403), (self.reader_one, 403), (self.finance, 200)):
            self.client.force_login(person)
            for url in urls:
                self.assertEqual(self.client.get(url).status_code, code, url)

    def test_a_research_manager_cannot_waive_refund_or_set_a_fee(self):
        self.waive(self.manager, self.make_paper('MS-W'))
        self.client.post(self.page, {'action': 'issue_refund', 'tx_pk': self.payment.pk, 'refund_reason': 'x'})
        self.client.post(self.page, {
            'action': 'create_fee_rule', 'name': 'New', 'fee_type': 'publication_fee', 'amount_usd': '1', 'currency': 'USD',
            'waiver_policy': 'x', 'is_active': 'on',
        })
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, PaymentTransaction.Status.PAID)
        self.assertEqual((PaymentTransaction.objects.count(), FeeRule.objects.count()), (1, 1))

    def test_the_editorial_pages_do_not_show_payments(self):
        for person in (self.manager, self.reader_one):
            self.client.force_login(person)
            for url in (
                reverse('research:submission_detail', args=[self.paper.pk]), reverse('research:submissions_desk'),
                reverse('research:overview'),
            ):
                text = self.client.get(url).content.decode()
                for secret in ('MLT-PAY-SECRET', self.paper.access_token, 'Paystack Ledger'):
                    self.assertNotIn(secret, text, url)
                self.assertNotRegex(text, FEE_AMOUNT, url)
            page = reverse('research_public:submission_checkout', args=[self.paper.submission_code])
            self.assertEqual(self.client.get(page).status_code, 404)

    def test_a_paper_that_waits_for_its_submission_fee_is_not_on_the_desk(self):
        paper = self.make_paper('MS-WAITING', status=Status.FEE_PENDING)
        self.client.force_login(self.manager)
        for url in (reverse('research:submissions_desk'), reverse('research:overview'), '/api/v1/research/submissions/'):
            self.assertNotContains(self.client.get(url), 'MS-WAITING')
        self.assertEqual(self.client.get(reverse('research:submission_detail', args=[paper.pk])).status_code, 404)
        self.client.force_login(self.finance)
        self.assertContains(self.client.get(self.page), 'MS-WAITING')

    def test_the_links_of_finance_work_without_a_research_role(self):
        page = reverse('research_public:submission_checkout', args=[self.paper.submission_code])
        for url in (self.page, reverse('payments:finance_overview')):
            self.client.force_login(self.finance)
            self.assertContains(self.client.get(url), page)
        self.assertEqual(self.client.get(page).status_code, 200)

    def test_finance_waives_with_a_reason_once(self):
        paper = self.make_paper('MS-W')
        self.waive(self.finance, paper, reason=' ')
        self.assertFalse(paper.payments.exists())
        self.waive(self.finance, paper, fee_type='anything')
        self.assertFalse(paper.payments.exists())
        self.waive(self.finance, paper)
        self.waive(self.finance, paper)
        waiver = paper.payments.get()
        self.assertEqual((waiver.status, waiver.waived_by), (PaymentTransaction.Status.WAIVED, self.finance))

    def test_nobody_waives_or_refunds_the_own_fee(self):
        by_name = self.make_paper('MS-W1', authors_text='F. Naliaka, Nairobi')
        by_address = self.make_paper('MS-W2', corresponding_email=self.finance.email)
        for paper in (by_name, by_address):
            self.waive(self.finance, paper)
            self.assertFalse(paper.payments.exists())
        ManuscriptSubmission.objects.filter(pk=self.paper.pk).update(corresponding_author=self.finance)
        self.client.post(self.page, {'action': 'issue_refund', 'tx_pk': self.payment.pk, 'refund_reason': 'I want it back.'})
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, PaymentTransaction.Status.PAID)

    def test_finance_staff_who_review_the_paper_do_not_see_its_payments(self):
        both = self.person('Hana Yusuf', can_access_research=True, can_access_finance=True)
        self.review(both)
        self.client.force_login(both)
        for url in (self.page, reverse('research:payments_export_csv'), '/api/v1/research/payments/',
                    reverse('payments:finance_overview'), reverse('payments:finance_ledger_csv')):
            self.assertNotContains(self.client.get(url), 'MLT-PAY-SECRET')
        self.assertEqual(
            self.client.get(reverse('research_public:submission_checkout', args=[self.paper.submission_code])).status_code, 404
        )
        ManuscriptSubmission.objects.filter(pk=self.paper.pk).update(status=Status.APPROVED)
        self.assertContains(self.client.get(self.page), 'MLT-PAY-SECRET')


class ReviewerTests(DeskCase):
    def test_a_reviewer_sees_only_the_blinded_paper_and_the_own_review(self):
        self.review(self.reader_one, comments_to_author='Words of the first reviewer.')
        self.review(self.reader_two, comments_to_author='Words of the second reviewer.', confidential_to_editor='Secret.')
        page = self.open_page(self.reader_one)
        self.assertContains(page, 'Words of the first reviewer.')
        for hidden in ('Words of the second', 'Secret.', 'Jane Writer', 'jane@writer.example', 'Lucy Wambui'):
            self.assertNotContains(page, hidden)

    def test_a_single_blind_reviewer_sees_the_authors(self):
        paper = self.make_paper('MS-SINGLE', review_mode='single_blind')
        self.review(self.reader_one, paper)
        self.assertContains(self.open_page(self.reader_one, paper), 'Jane Writer')

    def test_other_research_staff_do_not_see_the_paper(self):
        self.assertEqual(self.open_page(self.reader_one).status_code, 404)
        for url in (reverse('research:submissions_desk'), '/api/v1/research/submissions/'):
            self.assertNotContains(self.client.get(url), 'MS-DESK-1')

    def test_a_reviewer_can_still_send_a_review(self):
        self.desk(self.manager, 'assign_reviewer', reviewer_pk=self.reader_one.pk)
        self.desk(self.reader_one, 'submit_review', recommendation='minor_revision', coi_declared_none='on', score_clarity='4')
        review = self.paper.peer_reviews.get()
        self.assertEqual((review.recommendation, review.completed_at is not None), ('minor_revision', True))


class AdminTests(DeskCase):
    def test_the_admin_is_no_way_around_the_desk(self):
        chief = make_user(full_name='Sam Root', is_staff=True, is_superuser=True)
        self.client.force_login(chief)
        self.assertEqual(self.client.get(reverse('admin:research_editorialdecision_add')).status_code, 403)
        self.assertEqual(self.client.get(reverse('admin:research_peerreviewassignment_add')).status_code, 403)
        self.assertEqual(self.client.get(reverse('admin:research_paymenttransaction_add')).status_code, 403)
        page = reverse('admin:research_manuscriptsubmission_change', args=[self.paper.pk])
        self.client.post(page, {'status': 'published', 'title': 'Changed', '_save': '1'})
        self.paper.refresh_from_db()
        self.assertEqual(self.paper.status, Status.UNDER_REVIEW)
        self.assertEqual(self.client.get(reverse('admin:research_manuscriptsubmission_delete', args=[self.paper.pk])).status_code, 403)


class CountCommandTests(DeskCase):
    def test_it_counts_and_names_nobody(self):
        self.make_paper('MS-2026-001', status=Status.PUBLISHED, published_at=timezone.now(), doi=FAKE_DOI)
        self.make_paper('MS-B', authors_text='Two People and Another', corresponding_author=self.reader_one, doi=REAL_DOI)
        self.make_paper('MS-C', status=Status.APPROVED)
        FeeRule.objects.create(name='Fee', amount_usd=Decimal('151.00'))
        before = ManuscriptSubmission.objects.count(), AuditEvent.objects.count()
        out = StringIO()
        call_command('check_research_move', stdout=out)
        text = out.getvalue()
        for line in (
            'Papers in total: 4', 'published: 1', 'approved: 1', 'without an account: 3', 'author list a person must read: 1',
            'invented DOI: 1', 'other DOI: 1', 'open publication fee: 1', 'approved without a decision: 1', 'sample paper: yes',
        ):
            self.assertIn(line, text)
        for private in ('Jane', 'writer.example', 'MS-B', self.reader_one.email, REAL_DOI):
            self.assertNotIn(private, text)
        self.assertEqual((ManuscriptSubmission.objects.count(), AuditEvent.objects.count()), before)


class RefundTests(DeskCase):
    def test_two_clicks_ask_paystack_once(self):
        paid = PaymentTransaction.objects.create(
            reference='REF-TWICE', submission=self.paper, fee_type='submission_fee', payer_email='jane@writer.example',
            amount_usd=Decimal('10'), status=PaymentTransaction.Status.PAID,
        )
        first, second = (PaymentTransaction.objects.get(pk=paid.pk) for _ in range(2))
        with (
            mock.patch.object(paystack.paystack_core, 'live_enabled', return_value=True),
            mock.patch.object(
                paystack.paystack_core, 'refund_transaction', return_value={'ok': True, 'refund_reference': 'R1'}
            ) as ask,
        ):
            self.assertTrue(paystack.issue_paystack_refund(first, 'Sent twice')[0])
            self.assertFalse(paystack.issue_paystack_refund(second, 'Sent twice')[0])
        self.assertEqual(ask.call_count, 1)
        self.assertEqual((first.status, first.refund_reference), (PaymentTransaction.Status.REFUNDED, 'R1'))
