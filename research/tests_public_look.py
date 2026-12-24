"""Public research pages on the new public frame (base_site.html and base_division.html)."""

from __future__ import annotations

import re
from datetime import timedelta
from decimal import Decimal
from html.parser import HTMLParser

from django.contrib.staticfiles import finders
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from divisions.models import Division
from divisions.tests import create_division
from multition.testing import health_division, make_journal, make_user
from payments.models import DiscountCode
from payments.models import FeeRule as JournalFeeRule
from payments.tests_fee_rules import approved_rule
from research.models import (
    FeeRule,
    ManuscriptSubmission,
    PaymentTransaction,
    ResearchCall,
    ResearchStudy,
    WorkflowPipeline,
    WorkflowRun,
)

LONG_DASHES = ('\u2014', '\u2013', '&' 'mdash;', '&' 'ndash;', '&#' '8212;', '&#' '8211;')
LOCAL_SANDBOX = {
    'PAYSTACK_SECRET_KEY': '',
    'PAYSTACK_WEBHOOK_SECRET': 'test-webhook-secret',
    'DEBUG': True,
    'PAYSTACK_SANDBOX_ENABLED': True,
}
PRODUCTION_WITHOUT_KEYS = {
    'PAYSTACK_SECRET_KEY': '',
    'PAYSTACK_WEBHOOK_SECRET': 'test-webhook-secret',
    'DEBUG': False,
    'PAYSTACK_SANDBOX_ENABLED': False,
}


class _FormAccessibilityParser(HTMLParser):
    """Collect labels, controls and element IDs inside <main> for accessibility checks."""

    def __init__(self):
        super().__init__()
        self.in_main = False
        self.label_fors: set[str] = set()
        self.element_ids: set[str] = set()
        self.controls: list[dict[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k: (v or '') for k, v in attrs}
        if tag == 'main':
            self.in_main = True
        if not self.in_main:
            return
        if 'id' in attr_map and attr_map['id']:
            self.element_ids.add(attr_map['id'])
        if tag == 'label' and attr_map.get('for'):
            self.label_fors.add(attr_map['for'])
        if tag in {'input', 'select', 'textarea'}:
            if tag == 'input' and attr_map.get('type', 'text') in {'hidden', 'submit', 'button'}:
                return
            self.controls.append({'tag': tag, **attr_map})

    def handle_endtag(self, tag: str) -> None:
        if tag == 'main':
            self.in_main = False


class PublicResearchLookTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

        today = timezone.localdate()
        self.author = make_user(full_name='Dr. Amina Ochieng')
        self.staff = make_user(is_staff=True, is_superuser=True, full_name='Research Staff')

        self.health_study = ResearchStudy.objects.create(
            division=health_division(),
            study_id='STD-LOOK-HEALTH-01',
            title='Cardiometabolic Validation Study',
            objective='Evaluate ECG calibration across cohorts.',
            principal_investigator=self.author,
            status=ResearchStudy.Status.ACTIVE,
            is_public=True,
        )
        self.pipeline = WorkflowPipeline.objects.create(
            pipeline_id='PIPE-LOOK-01',
            name='ECG Validation Pipeline',
            version='1.0.0',
            description='Reproducible ECG pipeline.',
            container_image_digest='ghcr.io/multition/ecg@sha256:abcdef0123456789',
        )
        self.workflow_run = WorkflowRun.objects.create(
            run_id='WFR-LOOK-01',
            pipeline=self.pipeline,
            study=self.health_study,
            status=WorkflowRun.Status.COMPLETED,
        )

        self.fellowship_call = ResearchCall.objects.create(
            slug='fellowship-2026',
            title='Clinical AI Research Fellowship',
            call_type=ResearchCall.CallType.FELLOWSHIP,
            field='Cardiometabolic AI',
            description='Join our research fellowship on reproducible validation.',
            submission_fee_usd=Decimal('0.00'),
            publication_fee_usd=Decimal('150.00'),
            deadline=today + timedelta(days=30),
            is_open=True,
        )
        self.abstract_call = ResearchCall.objects.create(
            slug='abstracts-2026',
            title='Call for Reproducible Abstracts',
            call_type=ResearchCall.CallType.ABSTRACT_CALL,
            field='Biomedical AI',
            description='Submit original research abstracts for six-point validation.',
            submission_fee_usd=Decimal('20.00'),
            publication_fee_usd=Decimal('150.00'),
            deadline=today + timedelta(days=45),
            is_open=True,
        )

        self.group_paper = ManuscriptSubmission.objects.create(
            submission_code='MS-LOOK-GRP1',
            slug='group-validated-paper',
            call=self.abstract_call,
            title='Cross-Division Reproducible Benchmark Study',
            abstract='A validated study that is not linked to a single division study.',
            keywords='benchmark, validation, open science',
            authors_text='Dr. Amina Ochieng (Nairobi)\nEng. Samuel Mutua (Multition)',
            corresponding_author=self.author,
            corresponding_email=self.author.email,
            field='Open Science',
            doi='10.1234/mlt.2026.look01',
            pdf_url='https://example.org/papers/group-validated-paper.pdf',
            license_spdx='CC-BY-4.0',
            version_label='v1.0',
            status=ManuscriptSubmission.Status.PUBLISHED,
            approved_at=timezone.now() - timedelta(days=2),
            published_at=timezone.now() - timedelta(days=1),
            validation_plagiarism_passed=True,
            validation_similarity_pct=Decimal('4.50'),
            validation_references_passed=True,
            validation_ethics_passed=True,
            validation_data_code_passed=True,
            validation_coi_passed=True,
            validation_reproducibility_passed=True,
            linked_workflow_run=self.workflow_run,
        )
        self.health_paper = ManuscriptSubmission.objects.create(
            submission_code='MS-LOOK-HLT1',
            slug='health-validated-paper',
            call=self.abstract_call,
            related_study=self.health_study,
            title='Patient-Level ECG Arrhythmia Calibration Study',
            abstract='Clinical ECG calibration study owned by the Health Tech division.',
            keywords='ECG, calibration, cardiology',
            authors_text='Dr. Amina Ochieng',
            corresponding_author=self.author,
            corresponding_email=self.author.email,
            field='Cardiovascular AI',
            doi='10.1234/mlt.2026.look02',
            status=ManuscriptSubmission.Status.PUBLISHED,
            approved_at=timezone.now() - timedelta(days=2),
            published_at=timezone.now() - timedelta(days=1),
            validation_plagiarism_passed=True,
            validation_references_passed=True,
            validation_ethics_passed=True,
            validation_data_code_passed=True,
            validation_coi_passed=True,
            validation_reproducibility_passed=True,
        )
        self.under_review_paper = ManuscriptSubmission.objects.create(
            submission_code='MS-LOOK-PRIV',
            slug='private-under-review-paper',
            title='Confidential Under-Review Manuscript',
            abstract='Must never appear on the public library.',
            authors_text='Hidden Author',
            corresponding_email='hidden@example.org',
            field='Cardiovascular AI',
            status=ManuscriptSubmission.Status.UNDER_REVIEW,
        )

        FeeRule.objects.create(
            name='Default Abstract Fee',
            fee_type=FeeRule.FeeType.ABSTRACT_SUBMISSION,
            amount_usd=Decimal('20.00'),
        )
        FeeRule.objects.create(
            name='Default Publication Fee',
            fee_type=FeeRule.FeeType.PUBLICATION_FEE,
            amount_usd=Decimal('150.00'),
        )
        self.checkout_submission = ManuscriptSubmission.objects.create(
            submission_code='MS-LOOK-PAY1',
            slug='checkout-manuscript-look',
            call=self.abstract_call,
            title='Manuscript Awaiting Fee Settlement',
            abstract='Abstract awaiting payment.',
            authors_text='Dr. Amina Ochieng',
            corresponding_author=self.author,
            corresponding_email=self.author.email,
            field='Biomedical AI',
            status=ManuscriptSubmission.Status.FEE_PENDING,
        )

    def assertNewPublicAssets(self, html: str, address: str) -> None:
        self.assertIn('css/public.css', html, address)
        self.assertIn('css/research-public.css', html, address)
        self.assertIn('js/public.js', html, address)
        self.assertNotIn('fonts.googleapis.com', html, address)
        self.assertNotIn('css/multition.css', html, address)
        self.assertNotIn('research/css/research.css', html, address)
        self.assertNotIn('research/js/research.js', html, address)

    def assertCleanPublicMarkup(self, html: str, address: str) -> None:
        self.assertIn('class="skip-link"', html, address)
        self.assertIn('type="application/rss+xml"', html, address)
        self.assertNotIn('<div', html.lower(), address)
        self.assertNotIn('style="', html, address)
        for dash in LONG_DASHES:
            self.assertNotIn(dash, html, address)
        self.assertEqual(html.count('<h1'), 1, address)
        self.assertEqual(html.count('<main'), 1, address)
        self.assertEqual(html.count('<header'), 1, address)
        self.assertLess(html.index('<header'), html.index('<main'), address)

    def assertSeparatePortalSignInLinks(self, html: str, address: str) -> None:
        for login_url in ('/publishing/login/', '/internships/login/', '/workspace/login/'):
            self.assertIn(f'href="{login_url}"', html, address)

    def assertAllFieldsLabelled(self, html: str, address: str) -> _FormAccessibilityParser:
        parser = _FormAccessibilityParser()
        parser.feed(html)
        self.assertTrue(parser.controls, f'Expected form controls on {address}')
        for ctrl in parser.controls:
            ctrl_id = ctrl.get('id', '')
            self.assertTrue(ctrl_id, f'Control missing id on {address}: {ctrl}')
            self.assertIn(ctrl_id, parser.label_fors, f'Control #{ctrl_id} missing <label for> on {address}')
        return parser

    def test_group_frame_public_research_pages_use_new_frame(self):
        urls = [
            reverse('research_public:calls_list'),
            reverse('research_public:call_apply', kwargs={'slug': self.fellowship_call.slug}),
            reverse('research_public:papers_list'),
            self.group_paper.get_absolute_url(),
            self.checkout_submission.get_checkout_url(),
        ]
        for url in urls:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                html = response.content.decode('utf-8')
                self.assertNewPublicAssets(html, url)
                self.assertCleanPublicMarkup(html, url)
                self.assertSeparatePortalSignInLinks(html, url)
                self.assertIn('<header class="mt-bar">', html)
                self.assertNotIn('mt-division-bar', html)
                self.assertIn('<footer class="mt-footer">', html)
                self.assertNotIn('is a division of Multition', html)

    def test_paper_detail_uses_live_division_frame_and_colours(self):
        response = self.client.get(self.health_paper.get_absolute_url())
        self.assertEqual(response.status_code, 200)
        html = response.content.decode('utf-8')
        self.assertNewPublicAssets(html, self.health_paper.get_absolute_url())
        self.assertCleanPublicMarkup(html, self.health_paper.get_absolute_url())
        self.assertSeparatePortalSignInLinks(html, self.health_paper.get_absolute_url())
        self.assertIn('mt-bar--thin', html)
        self.assertIn('mt-division-bar', html)
        self.assertIn('--division: #0B6668;', html)
        self.assertIn('is a division of Multition', html)

        transport = Division.objects.get(slug='transport')
        transport_study = ResearchStudy.objects.create(
            division=transport,
            study_id='STD-LOOK-TRN-01',
            title='Corridor Safety Study',
            objective='Analyse corridor telemetry.',
            principal_investigator=self.author,
            status=ResearchStudy.Status.ACTIVE,
            is_public=True,
        )
        transport_paper = ManuscriptSubmission.objects.create(
            submission_code='MS-LOOK-TRN1',
            slug='transport-validated-paper',
            related_study=transport_study,
            title='Corridor Traffic Speed Calibration',
            abstract='Published transport validation study.',
            authors_text='Dr. Amina Ochieng',
            corresponding_email=self.author.email,
            field='Transport Analytics',
            status=ManuscriptSubmission.Status.PUBLISHED,
            published_at=timezone.now(),
        )
        transport_resp = self.client.get(transport_paper.get_absolute_url())
        self.assertEqual(transport_resp.status_code, 200)
        transport_html = transport_resp.content.decode('utf-8')
        self.assertCleanPublicMarkup(transport_html, transport_paper.get_absolute_url())
        self.assertIn('mt-division-bar', transport_html)
        self.assertIn('--division: #A8430A;', transport_html)
        self.assertIn('is a division of Multition', transport_html)

    def test_paper_detail_falls_back_to_group_frame_without_study_or_for_draft_division(self):
        group_resp = self.client.get(self.group_paper.get_absolute_url())
        self.assertEqual(group_resp.status_code, 200)
        self.assertNotIn('base_division.html', [t.name for t in group_resp.templates])

        draft_division = create_division(status='draft')
        draft_study = ResearchStudy.objects.create(
            division=draft_division,
            study_id='STD-LOOK-DRAFT-01',
            title='Draft Division Study',
            objective='Draft division study.',
            principal_investigator=self.author,
            status=ResearchStudy.Status.ACTIVE,
            is_public=True,
        )
        draft_paper = ManuscriptSubmission.objects.create(
            submission_code='MS-LOOK-DRFT',
            slug='draft-division-published-paper',
            related_study=draft_study,
            title='Permanent Paper Linked to Draft Division',
            abstract='Published papers remain accessible permanently.',
            authors_text='Dr. Amina Ochieng',
            corresponding_email=self.author.email,
            field='Energy Systems',
            status=ManuscriptSubmission.Status.PUBLISHED,
            published_at=timezone.now(),
        )
        draft_resp = self.client.get(draft_paper.get_absolute_url())
        self.assertEqual(draft_resp.status_code, 200)
        draft_html = draft_resp.content.decode('utf-8')
        self.assertCleanPublicMarkup(draft_html, draft_paper.get_absolute_url())
        self.assertIn('<header class="mt-bar">', draft_html)
        self.assertNotIn('mt-division-bar', draft_html)
        self.assertNotIn('/energy/', draft_html)
        self.assertNotIn('base_division.html', [t.name for t in draft_resp.templates])

    def test_calls_list_shows_call_types_the_fees_of_the_journal_and_links(self):
        self.abstract_call.journal = make_journal()
        self.abstract_call.save(update_fields=['journal'])
        approved_rule(JournalFeeRule.Kind.PAPER_SUBMISSION, self.abstract_call.journal, '20.00')
        approved_rule(JournalFeeRule.Kind.PAPER_PUBLICATION, self.abstract_call.journal, '150.00')
        url = reverse('research_public:calls_list')
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        html = response.content.decode('utf-8')
        self.assertIn(f"{reverse('research_public:submit_manuscript')}?call={self.abstract_call.slug}", html)
        self.assertIn('Submit to this call', html)
        self.assertIn(reverse('research_public:call_apply', kwargs={'slug': self.fellowship_call.slug}), html)
        self.assertIn('Submission fee: USD 20.00', html)
        self.assertIn('Publication fee: USD 150.00', html)

    def test_call_apply_form_has_labels_and_aria_describedby_errors(self):
        cases = [
            (
                reverse('research_public:call_apply', kwargs={'slug': self.fellowship_call.slug}),
                {'email': 'not-an-email', 'cv_url': 'not-a-url'},
                ('id_full_name', 'id_email', 'id_affiliation', 'id_research_interests', 'id_cv_url'),
            ),
        ]
        for url, bad_payload, expected_error_ids in cases:
            with self.subTest(url=url):
                get_resp = self.client.get(url)
                self.assertEqual(get_resp.status_code, 200)
                get_html = get_resp.content.decode('utf-8')
                self.assertIn('name="csrfmiddlewaretoken"', get_html)
                self.assertAllFieldsLabelled(get_html, url)

                post_resp = self.client.post(url, bad_payload)
                self.assertEqual(post_resp.status_code, 200)
                post_html = post_resp.content.decode('utf-8')
                self.assertCleanPublicMarkup(post_html, f'POST {url}')
                parser = self.assertAllFieldsLabelled(post_html, f'POST {url}')
                controls_by_id = {c['id']: c for c in parser.controls}
                for field_id in expected_error_ids:
                    ctrl = controls_by_id[field_id]
                    self.assertEqual(ctrl.get('aria-invalid'), 'true', f'{field_id} missing aria-invalid on {url}')
                    described = ctrl.get('aria-describedby', '').split()
                    error_id = f'{field_id}_error'
                    self.assertIn(error_id, described, f'{field_id} missing {error_id} in aria-describedby on {url}')
                    self.assertIn(error_id, parser.element_ids, f'Missing element #{error_id} on {url}')

    def test_the_title_in_the_page_is_the_one_that_search_results_show_in_full(self):
        name = 'Early Warning Scores Recalibrated for Hospitals at a High Altitude'
        type(self.group_paper).objects.filter(pk=self.group_paper.pk).update(title=name)
        type(self.fellowship_call).objects.filter(pk=self.fellowship_call.pk).update(title=name)
        for address, title in (
            (self.group_paper.get_absolute_url(), name),
            (reverse('research_public:call_apply', kwargs={'slug': self.fellowship_call.slug}), f'{name} | Apply'),
            (reverse('research_public:papers_list'), 'Papers | Multition'),
            (reverse('research_public:calls_list'), 'Open calls for researchers | Multition'),
        ):
            with self.subTest(address):
                page = self.client.get(address)
                self.assertContains(page, f'<title>{title}</title>')
                self.assertContains(page, f'<meta property="og:title" content="{title}">')

    def test_papers_list_preserves_filters_notices_citation_links_and_isolation(self):
        self.group_paper.notice_type = ManuscriptSubmission.NoticeType.CORRECTION
        self.group_paper.notice_text = 'Updated Table 2 units.'
        self.group_paper.save(update_fields=['notice_type', 'notice_text'])

        url = reverse('research_public:papers_list')
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        html = response.content.decode('utf-8')
        self.assertAllFieldsLabelled(html, url)
        self.assertIn('method="get"', html)
        for field in ('q', 'field', 'year'):
            self.assertIn(f'name="{field}"', html)
        self.assertIn('Published Correction / Erratum:', html)
        self.assertIn('Updated Table 2 units.', html)
        self.assertIn(reverse('research_public:paper_bibtex', kwargs={'slug': self.group_paper.slug}), html)
        self.assertIn(reverse('research_public:paper_ris', kwargs={'slug': self.group_paper.slug}), html)
        self.assertNotIn(self.under_review_paper.title, html)

    def test_paper_detail_preserves_scholar_meta_jsonld_validation_table_and_notice(self):
        self.group_paper.notice_type = ManuscriptSubmission.NoticeType.CORRECTION
        self.group_paper.notice_text = 'Clarified confidence interval label.'
        self.group_paper.save(update_fields=['notice_type', 'notice_text'])

        response = self.client.get(self.group_paper.get_absolute_url())
        self.assertEqual(response.status_code, 200)
        html = response.content.decode('utf-8')
        for meta_name in (
            'citation_title',
            'citation_author',
            'citation_publication_date',
            'citation_journal_title',
            'citation_doi',
            'citation_pdf_url',
            'citation_language',
        ):
            self.assertIn(f'name="{meta_name}"', html)
        self.assertIn('"@type":"ScholarlyArticle"', html)
        self.assertIn('"@type":"BreadcrumbList"', html)
        self.assertIn('6 of 6 checks recorded', html)
        self.assertIn('class="mt-table"', html)
        self.assertIn('data-label="Detail"', html)
        self.assertIn('data-label="Status"', html)
        self.assertIn('Clarified confidence interval label.', html)
        self.assertIn('WFR-LOOK-01', html)
        self.assertIn('@article{', html)

    def test_checkout_preserves_money_wording_sandbox_unavailable_discounts_and_hides_secrets(self):
        checkout_url = self.checkout_submission.get_checkout_url()
        pending_tx = PaymentTransaction.objects.create(
            reference='MLT-PAY-LOOK-001',
            submission=self.checkout_submission,
            fee_type=FeeRule.FeeType.ABSTRACT_SUBMISSION,
            payer_email=self.author.email,
            amount_usd=Decimal('20.00'),
            currency='USD',
            status=PaymentTransaction.Status.PENDING,
            paystack_access_code='ac_secret_code_never_render',
            paystack_authorization_url='https://checkout.paystack.com/secret_auth_url_never_render',
            webhook_event_id='evt_secret_webhook_never_render',
        )

        with override_settings(**LOCAL_SANDBOX):
            resp = self.client.get(checkout_url)
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp['X-Robots-Tag'], 'noindex, nofollow, noarchive, nosnippet')
            html = resp.content.decode('utf-8')
            self.assertCleanPublicMarkup(html, checkout_url)
            self.assertAllFieldsLabelled(html, checkout_url)
            self.assertIn('<meta name="robots" content="noindex, nofollow, noarchive">', html)
            self.assertIn('Local development sandbox.', html)
            self.assertIn('No live Paystack key is configured, so checkouts are simulated and no money moves.', html)
            self.assertIn('Abstract submission fee', html)
            self.assertIn('Publication fee (after acceptance)', html)
            self.assertIn('$20.00', html)
            self.assertIn('$150.00', html)
            self.assertIn('USD', html)
            self.assertIn('Pay $20.00 USD via Paystack', html)
            self.assertIn('Pay $150.00 USD via Paystack', html)
            self.assertIn('Simulate successful payment (local sandbox)', html)
            self.assertIn('Have a discount code?', html)
            self.assertIn(pending_tx.reference, html)
            # Secrets must never appear anywhere in the rendered HTML.
            self.assertNotIn(self.checkout_submission.access_token, html)
            self.assertNotIn('ac_secret_code_never_render', html)
            self.assertNotIn('secret_auth_url_never_render', html)
            self.assertNotIn('evt_secret_webhook_never_render', html)

        with override_settings(**PRODUCTION_WITHOUT_KEYS):
            prod_resp = self.client.get(checkout_url)
            self.assertEqual(prod_resp.status_code, 200)
            prod_html = prod_resp.content.decode('utf-8')
            self.assertCleanPublicMarkup(prod_html, f'prod {checkout_url}')
            self.assertIn('Online payment is not available yet.', prod_html)
            self.assertIn(self.checkout_submission.submission_code, prod_html)
            self.assertNotIn('Local development sandbox.', prod_html)
            self.assertNotIn('Pay $20.00 USD via Paystack', prod_html)
            self.assertNotIn('Simulate successful payment', prod_html)
            self.assertNotIn(self.checkout_submission.access_token, prod_html)

        DiscountCode.objects.create(code='RESHALF', percent_off=50)
        with override_settings(**LOCAL_SANDBOX):
            self.client.post(
                checkout_url,
                {'action': 'apply_discount_code', 'fee_type': 'publication_fee', 'discount_code': 'RESHALF'},
            )
            disc_resp = self.client.get(checkout_url)
            disc_html = disc_resp.content.decode('utf-8')
            self.assertCleanPublicMarkup(disc_html, f'discount {checkout_url}')
            self.assertIn('Discount code', disc_html)
            self.assertIn('RESHALF', disc_html)
            self.assertIn('50% off (was USD 150.00).', disc_html)
            self.assertIn('Pay $75.00 USD via Paystack', disc_html)

        with override_settings(
            PAYSTACK_SECRET_KEY='sk_test_never_leak_secret_key',
            PAYSTACK_WEBHOOK_SECRET='whsec_never_leak_webhook_secret',
        ):
            live_resp = self.client.get(checkout_url)
            self.assertEqual(live_resp.status_code, 200)
            live_html = live_resp.content.decode('utf-8')
            self.assertNotIn('sk_test_never_leak_secret_key', live_html)
            self.assertNotIn('whsec_never_leak_webhook_secret', live_html)
            self.assertNotIn(self.checkout_submission.access_token, live_html)

    @override_settings(SECURITY_ENFORCE_PRIVILEGED_MFA=False)
    def test_out_of_scope_internal_research_pages_stay_on_workspace_assets(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse('research:overview'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'research/css/research.css')
        self.assertContains(response, 'research/js/research.js')


class ResearchPublicStylesheetTests(SimpleTestCase):
    def test_stylesheet_exists_uses_only_public_css_variables_and_mt_res_prefix(self):
        css_path = finders.find('css/research-public.css')
        self.assertIsNotNone(css_path)
        with open(css_path, encoding='utf-8') as handle:
            css = handle.read()

        # No hardcoded colours (hex, rgb, rgba, hsl, hsla).
        self.assertIsNone(re.search(r'#[0-9a-fA-F]{3,8}\b', css))
        self.assertIsNone(re.search(r'\b(?:rgba?|hsla?)\s*\(', css, re.IGNORECASE))
        # No shadows or long dashes.
        self.assertNotIn('box-shadow', css)
        self.assertNotIn('text-shadow', css)
        for dash in ('\u2014', '\u2013'):
            self.assertNotIn(dash, css)
        # No legacy multition.css tokens.
        for forbidden_token in ('--teal', '--navy', '--paper', '--border', '--surface'):
            self.assertNotIn(f'var({forbidden_token}', css)
        # Every custom research class starts with mt-res-.
        css_no_comments = re.sub(r'/\*.*?\*/', '', css, flags=re.DOTALL)
        classes = set(re.findall(r'\.([a-zA-Z][a-zA-Z0-9_-]*)', css_no_comments))
        shared_mt_classes = {
            'mt-page',
            'mt-section',
            'mt-section--tint',
            'mt-section--division',
            'mt-section--deep',
            'mt-section--navy',
            'mt-button',
            'mt-row-title',
            'mt-hero',
            'mt-title',
            'mt-stack',
            'mt-rows',
            'mt-records',
            'mt-notice',
        }
        for cls_name in classes:
            if cls_name not in shared_mt_classes:
                self.assertTrue(cls_name.startswith('mt-res-'), f'Unexpected class .{cls_name}')
