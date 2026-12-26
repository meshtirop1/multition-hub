"""A division that is not live leaves no trace on the public site. What is published for good stays."""

import re
from unittest import mock

from django.apps import apps
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from deployments.billing import any_package_for_sale
from deployments.models import ModelPackage
from divisions.models import Division
from divisions.tests import create_division
from divisions.tests_addresses import STATUS_BEFORE
from internships.models import (
    CertificateTemplate,
    InternshipApplication,
    InternshipEnrollment,
    InternshipOpportunity,
    InternshipProfile,
    IssuedCertificate,
)
from internships.profiles import ensure_public_slug
from multition.testing import make_application, make_internship_setup, make_journal, make_manuscript, make_publication, make_user
from publishing.forms import ManuscriptSubmissionForm
from publishing.models import Journal, JournalAuthorTemplate, Manuscript
from research.models import Publication, ResearchStudy
from website.models import Inquiry, NewsArticle, Product

APIS = (
    '/api/v1/public/products/', '/api/v1/public/insights/', '/api/v1/publishing/journals/',
    '/api/v1/publishing/templates/', '/api/v1/publishing/publications/',
)
LISTS = (
    *STATUS_BEFORE[200], *APIS, '/publishing/oai/?verb=ListSets', '/health/',
    '/publishing/oai/?verb=ListRecords&metadataPrefix=oai_dc',
)
# Models with a division that no public page lists.
NOT_LISTED = {'website.Inquiry', 'internships.InternshipProgram', 'services.ServiceRequest'}


class VisibilityTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.division = create_division()

    def set_status(self, status):
        self.division.status = status
        self.division.save()
        cache.clear()  # Some publishing numbers are cached for a minute.

    def text(self, address):
        response = self.client.get(address)
        self.assertEqual(response.status_code, 200, address)
        content = b''.join(response) if response.streaming else response.content
        return content.decode(errors='ignore')  # Some addresses are images.

    def sitemap(self):
        return re.findall(r'<loc>https?://[^/]+(.*?)</loc>', self.text('/sitemap.xml'))


class DraftDivisionTests(VisibilityTestCase):
    """Every record below has a word of its own in its title and its address."""

    def setUp(self):
        super().setUp()
        division = self.division
        self.product = Product.objects.create(division=division, slug='zproduct', name='Zproduct', tagline='Zproduct')
        self.news = NewsArticle.objects.create(
            division=division, slug='znews', title='Znews', summary='s', body='b', published_at=timezone.localdate()
        )
        self.journal = make_journal('ZJOURNAL')
        Journal.objects.filter(pk=self.journal.pk).update(division=division, title='Zjournal')
        self.template = JournalAuthorTemplate.objects.create(journal=self.journal, title='Ztemplate')
        study = ResearchStudy.objects.create(
            division=division, study_id='ZSTUDY', title='Zstudy', objective='o', principal_investigator=make_user(), is_public=True
        )
        Publication.objects.create(title='Zpreprint', authors='A', abstract='x', related_study=study, is_public=True)
        self.package = ModelPackage.objects.create(
            division=division, code='ZMODEL', slug='zmodel', name='Zmodel', description='d', modality='general_table',
            is_for_sale=True,
        )
        self.department, program, self.position = make_internship_setup()
        type(program).objects.filter(pk=program.pk).update(division=division)
        type(self.department).objects.filter(pk=self.department.pk).update(division=division, name='Zdepartment')
        InternshipOpportunity.objects.filter(pk=self.position.pk).update(title='Zposition', slug='zposition')
        self.intern = make_user(full_name='Zintern')
        self.enrollment = InternshipEnrollment.objects.create(
            intern=self.intern, opportunity=self.position, program=program, title='Zenrollment',
            department=self.department, category=self.position.category, status=InternshipEnrollment.Status.ACTIVE,
        )
        self.profile = InternshipProfile.objects.create(user=self.intern, public_profile_enabled=True)
        ensure_public_slug(self.profile)
        self.details = [
            '/energy/', '/technologies/zproduct/', '/insights/znews/', self.journal.get_absolute_url(),
            reverse('publishing:journal_archive', args=[self.journal.slug]), '/internships/opportunities/zposition/',
            reverse('internships:public_intern', args=[self.profile.public_slug]),
            f'/api/v1/public/products/{self.product.slug}/', f'/api/v1/public/insights/{self.news.slug}/',
            f'/api/v1/publishing/journals/{self.journal.slug}/', f'/api/v1/publishing/templates/{self.template.pk}/',
        ]

    def test_no_trace_while_it_is_a_draft_and_everything_back_when_live(self):
        words = re.compile(r'Z(?:product|news|journal|template|study|preprint|position|department|intern)|/energy/', re.I)
        with mock.patch.object(ModelPackage, 'can_be_sold', True):
            # While it is live each record is found, so the search below looks in the right places.
            found = {word.lower() for address in LISTS for word in words.findall(self.text(address))}
            self.assertEqual(found, {
                'zproduct', 'znews', 'zjournal', 'ztemplate', 'zstudy', 'zpreprint', 'zposition', 'zdepartment',
                'zintern', '/energy/',
            })
            for address in self.details:
                self.assertEqual(self.client.get(address).status_code, 200, address)
            self.assertTrue(any_package_for_sale())

            self.set_status('draft')
            for address in {*LISTS, *self.sitemap(), '/contact/?product=zproduct', '/contact/?division=energy', '/partnerships/?product=zproduct'}:
                with self.subTest(address=address):
                    self.assertEqual(words.findall(self.text(address)), [])
            for address in self.details:
                with self.subTest(address=address):
                    self.assertEqual(self.client.get(address).status_code, 404)
            self.assertFalse(any_package_for_sale())
            self.assertContains(self.client.get('/'), 'No model is for sale yet.')
        for kind in ('docx', 'pdf'):
            address = reverse(f'publishing:download_template_{kind}', args=[self.template.pk])
            self.assertEqual(self.client.get(address).status_code, 404)

    def test_records_of_the_group_stay_public(self):
        self.set_status('draft')
        NewsArticle.objects.create(slug='group', title='Group news', summary='s', body='b', published_at=timezone.localdate())
        InternshipOpportunity.objects.filter(pk=self.position.pk).update(program=None)
        self.assertIn('Group news', self.text('/insights/'))
        self.assertIn('Zposition', self.text('/internships/opportunities/'))
        self.assertIn('Zposition', self.text('/internships/opportunities/zposition/'))

    def test_the_contact_form_refuses_a_hidden_product(self):
        self.set_status('draft')
        self.client.post('/contact/', {
            'inquiry_type': 'pilot', 'full_name': 'Ada', 'email': 'ada@example.org', 'subject': 's', 'message': 'm',
            'consent_given': 'on', 'related_product': self.product.pk,
        })
        self.assertFalse(Inquiry.objects.exists())

    def test_people_keep_what_is_theirs(self):
        applicant, stranger, director = make_user(), make_user(), make_user()
        InternshipProfile.objects.create(user=director, is_director=True)
        application = make_application(self.position, applicant)
        self.set_status('draft')
        address = '/internships/opportunities/zposition/'
        for user, status in ((applicant, 200), (self.intern, 200), (stranger, 404), (director, 200)):
            self.client.force_login(user)
            self.assertEqual(self.client.get(address).status_code, status)
        self.client.force_login(applicant)
        page = self.client.get(reverse('internships:applicant_application_detail', args=[application.application_number]))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(self.client.get(address), 'Start your application')
        self.client.force_login(self.intern)
        self.assertContains(self.client.get(reverse('internships:intern_dashboard')), 'Zenrollment')

    def test_no_new_applications(self):
        self.set_status('draft')
        self.client.force_login(make_user())
        address = reverse('internships:opportunity_apply', args=['zposition'])
        self.assertEqual(self.client.get(address).status_code, 404)
        self.assertEqual(self.client.post(address, {}).status_code, 404)
        self.assertFalse(InternshipApplication.objects.exists())

    def test_certificates_always_work(self):
        certificate = IssuedCertificate.objects.create(
            enrollment=self.enrollment, template=CertificateTemplate.objects.create(name='T'), recipient_full_name='Zintern', issued_by=self.intern,
            internship_or_project_title='Zproject', start_date=timezone.localdate(), completion_date=timezone.localdate(),
        )
        self.set_status('draft')
        self.assertIn('Zproject', self.text(reverse('internships:verify_certificate_detail', args=[certificate.certificate_number])))
        self.assertIn(
            f'href="{certificate.get_verification_url()}"',
            self.text(reverse('internships:public_intern', args=[self.profile.public_slug])),
        )


class ScholarlyRecordTests(VisibilityTestCase):
    def setUp(self):
        super().setUp()
        self.journal = make_journal()
        self.journal.division = self.division
        self.journal.save()
        self.author = make_user(email_verified=True)
        self.article = make_publication(make_manuscript(self.journal, self.author))
        self.set_status('draft')

    def test_articles_issues_and_their_journal_stay(self):
        slug = self.article.manuscript.slug
        pages = [
            self.journal.get_absolute_url(), reverse('publishing:journal_archive', args=[self.journal.slug]),
            reverse('publishing:journal_issue', args=[self.journal.slug, '1', '1']), self.article.get_absolute_url(),
        ]
        listed = self.sitemap()
        for address in pages:
            self.assertIn(address, listed)
            self.assertEqual(self.client.get(address).status_code, 200, address)
        for name in ('article_cite_bibtex', 'article_cite_ris'):
            self.assertEqual(self.client.get(reverse(f'publishing:{name}', args=[slug])).status_code, 200)
        self.assertIn(self.journal.title, self.text('/publishing/oai/?verb=ListSets'))
        self.assertIn(self.article.manuscript.title, self.text('/api/v1/publishing/publications/'))
        self.assertIn(self.journal.title, self.text('/publishing/journals/'))
        self.article.is_published = False
        self.article.save()
        self.assertEqual(self.client.get(pages[0]).status_code, 404)

    def test_a_published_paper_of_a_study_stays(self):
        study = ResearchStudy.objects.create(
            division=self.division, study_id='S', title='Hidden study', objective='o', principal_investigator=self.author, is_public=True
        )
        Publication.objects.create(
            title='Permanent paper', authors='A', abstract='x', related_study=study, is_public=True, submission_status='published'
        )
        page = self.text('/research/')
        self.assertIn('Permanent paper', page)
        self.assertNotIn('Hidden study', page)

    def test_the_journal_takes_no_new_papers(self):
        submit = reverse('publishing:submit_manuscript')
        for address in (self.journal.get_absolute_url(), '/publishing/journals/', '/publishing/'):
            self.assertNotContains(self.client.get(address), f'{submit}?journal={self.journal.slug}')
        self.assertContains(self.client.get(self.journal.get_absolute_url()), 'does not accept new submissions')
        self.client.force_login(self.author)
        self.assertNotContains(self.client.get(f'{submit}?journal={self.journal.slug}'), self.journal.title)
        for draft in (True, False):
            form = ManuscriptSubmissionForm({'journal': self.journal.pk}, is_draft=draft)
            self.assertIn('journal', form.errors)

    def test_an_author_keeps_a_saved_draft_and_a_paper_in_review(self):
        draft = make_manuscript(self.journal, self.author, title='My draft', status=Manuscript.Status.DRAFT)
        in_review = make_manuscript(self.journal, self.author, title='In review', status=Manuscript.Status.UNDER_REVIEW)
        self.client.force_login(self.author)
        self.assertContains(self.client.get(reverse('publishing:resume_draft', args=[draft.manuscript_number])), 'My draft')
        page = self.client.get(reverse('publishing:manuscript_detail', args=[in_review.manuscript_number]))
        self.assertContains(page, 'In review')
        data = {'journal': self.journal.pk}
        self.assertNotIn('journal', ManuscriptSubmissionForm(data, instance=draft, is_draft=True).errors)
        final = ManuscriptSubmissionForm(data, instance=draft, is_draft=False)
        self.assertIn('does not accept new submissions', str(final.errors['journal']))


class RuleTests(TestCase):
    def test_every_model_with_a_division_says_what_is_public(self):
        """A new app fails here until it has a public() rule or is named in NOT_LISTED."""
        for model in apps.get_models():
            if model._meta.app_label == 'divisions' or model._meta.label in NOT_LISTED:
                continue
            if any(field.related_model is Division for field in model._meta.concrete_fields):
                with self.subTest(model=model._meta.label):
                    model.objects.public().exists()
