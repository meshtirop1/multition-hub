"""What somebody typed or uploaded is printed as words. It never becomes markup of the PDF."""

import io
import tempfile
from datetime import date
from pathlib import Path
from types import SimpleNamespace as Thing

from django.test import SimpleTestCase
from PIL import Image
from pypdf import PdfReader

from internships.services.documents_pdf import build_offer_letter_pdf_bytes
from publishing.services.verification_engine import build_verification_report_pdf_bytes


class WordsInPdfTests(SimpleTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        picture = Path(folder.name) / 'picture.png'
        Image.new('RGB', (4, 4), 'red').save(picture)
        self.picture = f'<img src="{picture.as_posix()}" width="4" height="4"/>'

    def check(self, pdf, *words):
        pages = PdfReader(io.BytesIO(pdf)).pages
        self.assertEqual([image for page in pages for image in page.images], [])
        text = ' '.join(' '.join(page.extract_text() for page in pages).split())
        for word in words:
            self.assertIn(word, text)

    def offer(self, words):
        opportunity = Thing(
            title=words, compensation_details='', get_category_display=lambda: 'Software', get_compensation_type_display=lambda: 'Unpaid',
        )
        return Thing(
            offer_number='O-1', agreement_version='1', application=Thing(full_legal_name=words, opportunity=opportunity),
            department=Thing(name=words), supervisor=None, get_work_arrangement_display=lambda: 'Remote', start_date=None, end_date=None,
            compensation_summary='', acceptance_deadline=date(2026, 1, 5), terms_and_conditions=words, issued_by=Thing(full_name=words, email=''),
        )

    def report(self, words):
        check = {'check_name': words, 'category': words, 'status': 'passed', 'expected': 12, 'actual': words, 'message': None, 'recommendation': words}
        return Thing(
            manuscript_version=Thing(version_number=1, manuscript=Thing(manuscript_number='M-1', journal=Thing(title=words))),
            template_version=None, compliance_score_pct=90, get_overall_status_display=lambda: 'Passed', passed_count=1, warning_count=0,
            failed_count=0, disclaimer='Only a check.', checks_json=[check],
        )

    def test_the_offer_letter(self):
        self.check(build_offer_letter_pdf_bytes(self.offer('Ann <b>Smith & Co')), 'Dear Ann <b>Smith & Co,')
        self.check(build_offer_letter_pdf_bytes(self.offer(self.picture)), '<img')

    def test_the_report_about_a_paper(self):
        self.check(build_verification_report_pdf_bytes(self.report('p <b>< 0.05')), 'p <b>< 0.05', '12')
        self.check(build_verification_report_pdf_bytes(self.report(self.picture)), '<img')
