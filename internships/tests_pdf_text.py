"""What people type is printed in our PDF files as text. It is never read as layout instructions."""

from __future__ import annotations

import io
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

from django.test import TestCase
from django.utils import timezone
from pypdf import PdfReader

from internships.services.documents_pdf import build_certificate_pdf_bytes, build_offer_letter_pdf_bytes
from multition.testing import make_application, make_internship_setup, make_journal, make_manuscript, make_user
from publishing.services.verification_engine import build_verification_report_pdf_bytes


class PdfTextTests(TestCase):
    def setUp(self):
        self.requests = requests = []

        class Recorder(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                requests.append(self.path)
                self.send_error(404)

            def log_message(self, *args):
                pass

        server = HTTPServer(('127.0.0.1', 0), Recorder)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.text = f'Ann <img src="http://127.0.0.1:{server.server_port}/x.png" width="5" height="5"/> & <b>Co'

    def assert_printed(self, pdf_bytes):
        printed = ''.join(''.join(page.extract_text().split()) for page in PdfReader(io.BytesIO(pdf_bytes)).pages)
        self.assertIn('Ann<imgsrc=', printed)
        self.assertIn('&<b>Co', printed)
        self.assertEqual(self.requests, [])

    def test_offer_letter(self):
        _, _, opportunity = make_internship_setup()
        application = make_application(opportunity, make_user())
        application.full_legal_name = self.text
        offer = SimpleNamespace(
            application=application,
            offer_number='OFFER-1',
            agreement_version='v1',
            department=opportunity.department,
            supervisor=None,
            get_work_arrangement_display=lambda: 'Remote',
            start_date=None,
            end_date=None,
            compensation_summary='None',
            acceptance_deadline=timezone.localdate() + timedelta(days=5),
            terms_and_conditions='Hours < 20 & rest',
            issued_by=None,
        )
        self.assert_printed(build_offer_letter_pdf_bytes(offer))

    def test_certificate_wording(self):
        from internships.models import CertificateTemplate

        today = timezone.localdate()
        certificate = SimpleNamespace(
            template=CertificateTemplate(name='Test'),
            certificate_number='CERT-1',
            version_number=1,
            get_certificate_type_display=lambda: 'Completion',
            recipient_full_name='Ann',
            internship_or_project_title=self.text,
            department_name='Research',
            start_date=today,
            completion_date=today,
            issue_date=today,
            supervisor_name='A Supervisor',
            supervisor_title='Lead',
            director_name='A Director',
            director_title='Director',
            enrollment=SimpleNamespace(supervisor=None),
        )
        self.assert_printed(build_certificate_pdf_bytes(certificate, 'https://example.org/verify')[0])

    def test_verification_report(self):
        manuscript = make_manuscript(make_journal(), make_user())
        report = SimpleNamespace(
            manuscript_version=SimpleNamespace(manuscript=manuscript, version_number=1),
            template_version=None,
            compliance_score_pct=50,
            get_overall_status_display=lambda: 'Checked',
            passed_count=0,
            warning_count=1,
            failed_count=0,
            disclaimer='Notice',
            checks_json=[{'check_name': 'Fonts', 'category': 'Style', 'status': 'warning', 'actual': self.text}],
        )
        self.assert_printed(build_verification_report_pdf_bytes(report))
