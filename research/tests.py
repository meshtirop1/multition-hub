from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditEvent, Role, User, UserRoleAssignment
from multition.testing import health_division
from research.models import (
    Dataset,
    EvaluationReport,
    ExperimentRun,
    ModelVersion,
    PartnerOrganization,
    PartnerReviewNote,
    PartnerStudyAccess,
    ResearchStudy,
)
from research.release_rules import set_leakage_check
from workspace.models import Notification


class ResearchGovernanceAndPartnerPortalTests(TestCase):
    def setUp(self):
        self.research_role = Role.objects.create(
            name='Clinical Research Lead',
            slug='clinical-research-lead',
            can_access_research=True,
            can_manage_research=True,
            can_access_partner_portal=True,
        )
        self.partner_role = Role.objects.create(
            name='Clinical Validation Partner',
            slug='clinical-validation-partner',
            can_access_partner_portal=True,
        )

        self.pi_user = User.objects.create_user(
            email='pi@multitionhealth.com',
            password='StrongPassword2026!',
            full_name='Dr. Research Lead',
            is_active=True,
        )
        UserRoleAssignment.objects.create(user=self.pi_user, role=self.research_role)

        self.partner_user = User.objects.create_user(
            email='reviewer@hospital.org',
            password='StrongPassword2026!',
            full_name='Dr. Hospital Reviewer',
            is_active=True,
        )
        UserRoleAssignment.objects.create(user=self.partner_user, role=self.partner_role)

        self.granted_study = ResearchStudy.objects.create(
            division=health_division(),
            study_id='STD-CARDIO-TEST-01',
            title='Synthetic Cardiac Validation Study',
            product_line='cardiosense-ai',
            objective='Verify synthetic ECG pipeline governance.',
            principal_investigator=self.pi_user,
            status=ResearchStudy.Status.ACTIVE,
        )
        self.private_study = ResearchStudy.objects.create(
            division=health_division(),
            study_id='STD-PRIVATE-TEST-02',
            title='Internal Unshared R&D Study',
            product_line='glycopulse-ai',
            objective='Internal only.',
            principal_investigator=self.pi_user,
            status=ResearchStudy.Status.PROPOSED,
        )

        self.dataset = Dataset.objects.create(
            dataset_id='DS-ECG-TEST-001',
            name='Synthetic 12-Lead Verification Fixture',
            source='Multition Synthetic Generator',
            modality='ECG',
            record_count=500,
            deidentified_confirmed=True,
            irb_ethics_verified=True,
            dua_signed=False,
            patient_split_enforced=True,
            subgroup_representation_documented=False,
            data_owner=self.pi_user,
        )
        self.experiment = ExperimentRun.objects.create(
            run_id='EXP-TEST-001',
            study=self.granted_study,
            dataset=self.dataset,
            created_by=self.pi_user,
            status=ExperimentRun.Status.COMPLETED,
        )
        self.model_version = ModelVersion.objects.create(
            model_id='cardiosense-test',
            version='0.1.0',
            product_line='cardiosense-ai',
            training_run=self.experiment,
            architecture='1D ResNet + Transformer',
            artifact_checksum='e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
            intended_use='Research prototype only.',
            prohibited_use='Not for clinical diagnosis.',
            known_limitations='Synthetic fixture only.',
            evaluation_summary='Preliminary baseline evaluation.',
            owner=self.pi_user,
        )

        self.partner_org = PartnerOrganization.objects.create(
            name='Metro Teaching Hospital',
            institution_type=PartnerOrganization.InstitutionType.HOSPITAL,
            country='Tanzania',
            dua_reference='DUA-2026-TEST',
            ethics_reference='IRB-2026-TEST',
        )
        self.grant = PartnerStudyAccess.objects.create(
            organization=self.partner_org,
            partner_user=self.partner_user,
            study=self.granted_study,
            access_role=PartnerStudyAccess.AccessRole.REVIEWER,
            granted_by=self.pi_user,
        )

    def test_dataset_statement_checklist_and_exports(self):
        self.client.force_login(self.pi_user)
        # Initial readiness: 3 of 5 = 60%
        self.assertEqual(self.dataset.readiness_score, 60)

        # Update checklist to 5/5 via detail view
        resp = self.client.post(
            reverse('research:dataset_detail', kwargs={'pk': self.dataset.pk}),
            {
                'permission_status': 'Approved for Synthetic Verification',
                'deidentified_confirmed': 'on',
                'irb_ethics_verified': 'on',
                'dua_signed': 'on',
                'patient_split_enforced': 'on',
                'subgroup_representation_documented': 'on',
                'bias_risks_notes': 'Synthetic uniform age/sex split.',
                'quality_notes': 'All synthetic records validated.',
            },
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.dataset.refresh_from_db()
        self.assertEqual(self.dataset.readiness_score, 100)

        # CSV export
        csv_resp = self.client.get(reverse('research:datasets_export_csv'))
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn('text/csv', csv_resp['Content-Type'])
        self.assertIn('DS-ECG-TEST-001', csv_resp.content.decode('utf-8'))
        self.assertTrue(AuditEvent.objects.filter(action='research.dataset.exported_csv').exists())

        # JSON statement export
        json_resp = self.client.get(reverse('research:dataset_statement_json', kwargs={'pk': self.dataset.pk}))
        self.assertEqual(json_resp.status_code, 200)
        data = json_resp.json()
        self.assertEqual(data['dataset_id'], 'DS-ECG-TEST-001')
        self.assertEqual(data['governance_checklist']['readiness_score_pct'], 100)

    def test_structured_evaluation_report_and_model_card_json_export(self):
        self.client.force_login(self.pi_user)
        resp = self.client.post(
            reverse('research:model_detail', kwargs={'pk': self.model_version.pk}),
            {
                'test_protocol': 'Synthetic Stratified 5-Fold CV',
                'cohort_description': '500 synthetic patient records',
                'roc_auc': '0.912',
                'pr_auc': '0.884',
                'sensitivity': '0.890',
                'specificity': '0.920',
                'f1_score': '0.875',
                'brier_score': '0.078',
                'ece_calibration': '0.029',
                'subgroup_audit_passed': 'on',
                'calibration_notes': 'Well-calibrated on synthetic holdout.',
                'limitations': 'Synthetic waveforms only.',
            },
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        report = EvaluationReport.objects.get(model_version=self.model_version)
        self.assertAlmostEqual(float(report.roc_auc), 0.912, places=3)
        self.assertAlmostEqual(report.metrics['roc_auc'], 0.912, places=3)
        self.assertAlmostEqual(report.metrics['ece_calibration'], 0.029, places=3)
        self.assertTrue(report.subgroup_audit_passed)

        # Export model card JSON
        export_resp = self.client.get(reverse('research:model_card_json', kwargs={'pk': self.model_version.pk}))
        self.assertEqual(export_resp.status_code, 200)
        payload = export_resp.json()
        self.assertEqual(payload['schema'], 'multition.model_card.v1')
        self.assertEqual(payload['model_id'], 'cardiosense-test')
        self.assertEqual(payload['completeness_percent'], 100)
        self.assertEqual(len(payload['evaluation_reports']), 1)
        self.assertAlmostEqual(payload['evaluation_reports'][0]['structured_metrics']['roc_auc'], 0.912, places=3)
        self.assertTrue(AuditEvent.objects.filter(action='research.model_card.exported_json').exists())

    def test_partner_portal_isolation_scoping_and_review_workflow(self):
        # Partner login redirects straight to /partner-portal/
        resp = self.client.post(
            reverse('accounts:login'),
            {'email': self.partner_user.email, 'password': 'StrongPassword2026!'},
        )
        self.assertRedirects(resp, '/partner-portal/')

        # Middleware blocks internal workspace pages and internal REST APIs with 403
        for forbidden_url in [
            '/workspace/directory/',
            '/workspace/finance/',
            '/workspace/research/',
            '/api/v1/workspace/projects/',
            '/api/v1/research/studies/',
            '/api/v1/audit/events/',
        ]:
            blocked = self.client.get(forbidden_url)
            self.assertEqual(blocked.status_code, 403, f'Expected 403 for partner accessing {forbidden_url}')

        self.assertTrue(AuditEvent.objects.filter(action='partner.isolation.blocked', actor=self.partner_user).exists())

        # Partner can access granted study & model card, but NOT ungranted study
        granted_resp = self.client.get(reverse('partner_portal:study_detail', kwargs={'pk': self.granted_study.pk}))
        self.assertEqual(granted_resp.status_code, 200)
        self.assertContains(granted_resp, 'STD-CARDIO-TEST-01')

        denied_resp = self.client.get(reverse('partner_portal:study_detail', kwargs={'pk': self.private_study.pk}))
        self.assertEqual(denied_resp.status_code, 403)
        self.assertTrue(AuditEvent.objects.filter(action='partner.study.access_denied', actor=self.partner_user).exists())

        # Partner can view model card and export JSON
        mc_resp = self.client.get(reverse('partner_portal:model_detail', kwargs={'pk': self.model_version.pk}))
        self.assertEqual(mc_resp.status_code, 200)
        mc_json = self.client.get(reverse('partner_portal:model_export_json', kwargs={'pk': self.model_version.pk}))
        self.assertEqual(mc_json.status_code, 200)
        self.assertEqual(mc_json.json()['model_id'], 'cardiosense-test')

        # Partner submits a clinical review note -> logged and notifies Study PI
        review_resp = self.client.post(
            reverse('partner_portal:study_detail', kwargs={'pk': self.granted_study.pk}),
            {
                'model_version': str(self.model_version.pk),
                'category': PartnerReviewNote.Category.PROTOCOL_ETHICS,
                'severity': PartnerReviewNote.Severity.BLOCKER,
                'summary': 'Confirm regional calibration subgroup protocol before pilot.',
                'details': 'Include adult age strata >= 65 years in ethics submission.',
            },
            follow=True,
        )
        self.assertEqual(review_resp.status_code, 200)
        self.assertTrue(PartnerReviewNote.objects.filter(study=self.granted_study, author=self.partner_user).exists())
        self.assertTrue(Notification.objects.filter(recipient=self.pi_user).exists())

        # Scoped Partner REST API returns ONLY granted studies and allows creating review note
        api_studies = self.client.get('/api/v1/partner/studies/')
        self.assertEqual(api_studies.status_code, 200)
        study_ids = [item['study_id'] for item in api_studies.json()['results']]
        self.assertEqual(study_ids, ['STD-CARDIO-TEST-01'])

        api_review_ok = self.client.post(
            '/api/v1/partner/reviews/',
            {
                'study': str(self.granted_study.pk),
                'category': 'clinical_safety',
                'severity': 'advisory',
                'summary': 'API review note for granted study',
                'details': 'Looks aligned with hospital pilot checklist.',
            },
            content_type='application/json',
        )
        self.assertEqual(api_review_ok.status_code, 201)

        other_model = ModelVersion.objects.create(
            model_id='not-shared', architecture='A', intended_use='I', owner=self.pi_user
        )
        api_review_other_model = self.client.post(
            '/api/v1/partner/reviews/',
            {
                'study': str(self.granted_study.pk),
                'model_version': str(other_model.pk),
                'category': 'clinical_safety',
                'severity': 'advisory',
                'summary': 'About a model that is not shared',
                'details': 'Should be refused.',
            },
            content_type='application/json',
        )
        self.assertEqual(api_review_other_model.status_code, 400)

        api_review_denied = self.client.post(
            '/api/v1/partner/reviews/',
            {
                'study': str(self.private_study.pk),
                'category': 'protocol_ethics',
                'severity': 'advisory',
                'summary': 'Unauthorized study note',
                'details': 'Should be blocked.',
            },
            content_type='application/json',
        )
        self.assertEqual(api_review_denied.status_code, 403)


class ResearchInstituteModulesTests(TestCase):
    """Comprehensive tests covering Modules M1 through M14 of the Research Institute Platform."""

    def setUp(self):
        from datetime import date, timedelta
        from decimal import Decimal

        from research.models import (
            Dataset,
            ExperimentRun,
            FeeRule,
            KnowledgeArticle,
            ModelVersion,
            ResearchCall,
            ResearchStudy,
            WorkflowPipeline,
        )

        self.lead_role = Role.objects.create(
            name='Research Lead & Editor',
            slug='research-lead-test',
            can_access_research=True,
            can_manage_research=True,
        )
        self.scientist_role = Role.objects.create(
            name='Computational Scientist',
            slug='ai-engineer-data-scientist',
            can_access_research=True,
        )

        self.editor = User.objects.create_user(
            email='editor@multitionhealth.com',
            password='StrongPassword2026!',
            full_name='Dr. Chief Editor',
            is_active=True,
        )
        UserRoleAssignment.objects.create(user=self.editor, role=self.lead_role)

        self.second_steward = User.objects.create_user(
            email='steward2@multitionhealth.com',
            password='StrongPassword2026!',
            full_name='Dr. Ethics Steward',
            is_active=True,
        )
        UserRoleAssignment.objects.create(user=self.second_steward, role=self.lead_role)

        self.scientist = User.objects.create_user(
            email='scientist@multitionhealth.com',
            password='StrongPassword2026!',
            full_name='Jane Scientist',
            is_active=True,
        )
        UserRoleAssignment.objects.create(user=self.scientist, role=self.scientist_role)

        self.study = ResearchStudy.objects.create(
            division=health_division(),
            study_id='STD-INST-001',
            title='Cardiometabolic Genomics & ECG Study',
            product_line='Multition BioAI',
            objective='Verify M1-M14 research institute lifecycle.',
            principal_investigator=self.editor,
            status=ResearchStudy.Status.ACTIVE,
        )
        self.public_ds = Dataset.objects.create(
            dataset_id='DS-PUB-001',
            name='Public Synthetic ECG Benchmark',
            source='Synthetic Bench',
            modality='12-lead ECG',
            file_format=Dataset.FileFormat.WFDB,
            access_class=Dataset.AccessClass.PUBLIC_BENCHMARK,
            license_terms='CC-BY-4.0',
            data_owner=self.editor,
        )
        self.restricted_ds = Dataset.objects.create(
            dataset_id='DS-REST-SECRET',
            name='Restricted Human Cardiometabolic Cohort',
            source='Hospital Partner Vault',
            modality='WGS',
            file_format=Dataset.FileFormat.VCF,
            access_class=Dataset.AccessClass.RESTRICTED,
            license_terms='Restricted DUA',
            tags='secretcohort, cardiometabolic, restricted',
            data_owner=self.editor,
        )
        self.exp = ExperimentRun.objects.create(
            run_id='EXP-INST-001',
            study=self.study,
            dataset=self.public_ds,
            created_by=self.scientist,
            status=ExperimentRun.Status.COMPLETED,
        )
        self.model_ver = ModelVersion.objects.create(
            model_id='bioai-cardio-v1',
            version='1.0.0',
            model_family=ModelVersion.ModelFamily.GENOMICS,
            architecture='Graph Transformer',
            training_run=self.exp,
            artifact_checksum='a' * 64,
            intended_use='Research benchmark only.',
            prohibited_use='Not for clinical diagnosis.',
            known_limitations='Synthetic validation cohort only.',
            owner=self.scientist,
        )
        self.pipeline = WorkflowPipeline.objects.create(
            pipeline_id='PIPE-NF-TEST',
            name='Nextflow Variant QC',
            version='1.0.0',
            engine=WorkflowPipeline.Engine.NEXTFLOW,
            category=WorkflowPipeline.Category.VARIANT_CALLING,
            description='Pinned container variant calling pipeline.',
            container_image_digest='ghcr.io/multition/nf-var@sha256:1234567890abcdef',
            est_cost_usd_per_run=Decimal('5.00'),
        )
        self.article = KnowledgeArticle.objects.create(
            slug='sop-sample-barcoding',
            title='SOP: LIMS Sample Barcoding & Freezer Storage',
            category=KnowledgeArticle.Category.SOP,
            tags='lims, barcode, freezer',
            body='Always generate QR barcode labels before transferring aliquots into Freezer-B2.',
            author=self.editor,
        )
        self.call = ResearchCall.objects.create(
            slug='call-2026-papers',
            title='2026 Biomedical AI Research Call',
            call_type=ResearchCall.CallType.ABSTRACT_CALL,
            field='Biomedical AI',
            description='Submit reproducible research abstracts.',
            submission_fee_usd=Decimal('0.00'),
            publication_fee_usd=Decimal('150.00'),
            deadline=date.today() + timedelta(days=30),
            is_open=True,
        )
        self.fee_rule = FeeRule.objects.create(
            name='Default Publication Fee',
            fee_type=FeeRule.FeeType.PUBLICATION_FEE,
            amount_usd=Decimal('150.00'),
            currency='USD',
            is_active=True,
        )

    def test_lims_qr_lineage_and_immutable_signed_eln(self):
        from django.core.exceptions import ValidationError

        from research.citations import generate_sample_qr_svg
        from research.models import Biosample, LabNotebookEntry

        parent = Biosample.objects.create(
            sample_id='SMP-001',
            study=self.study,
            tissue_source='Whole blood (UBERON:0000178)',
            freezer_location='Freezer-B2 / Box-1 / A1',
            created_by=self.scientist,
        )
        child = Biosample.objects.create(
            sample_id='SMP-001-A',
            study=self.study,
            parent_sample=parent,
            tissue_source='PBMC RNA Extract',
            biosafety_level=Biosample.BiosafetyLevel.DUAL_USE,
            created_by=self.scientist,
        )
        self.assertTrue(child.biosafety_flagged)
        self.assertEqual(child.parent_sample, parent)
        svg = generate_sample_qr_svg(child.barcode)
        self.assertIn('<svg', svg)

        entry = LabNotebookEntry.objects.create(
            entry_id='ELN-TEST-01',
            title='RNA Extraction Protocol Log',
            study=self.study,
            content='Extracted total RNA from SMP-001-A.',
            author=self.scientist,
        )
        entry.sign_and_lock(self.scientist)
        self.assertTrue(len(entry.content_hash_sha256) == 64)

        # Signed ELN entry MUST be immutable
        entry.content = 'Attempted post-sign tampering'
        with self.assertRaises(ValidationError):
            entry.save()

    def test_restricted_data_access_two_person_rule_and_assistant_rbac_isolation(self):
        from datetime import date, timedelta

        from research.assistant import answer_research_query
        from research.models import DataAccessRequest

        # Without an approved DAR, assistant MUST NOT leak restricted dataset to scientist
        log_before = answer_research_query(self.scientist, 'secretcohort restricted cardiometabolic')
        self.assertNotIn('DS-REST-SECRET', log_before.response_text)
        self.assertTrue(log_before.unverified_notice_shown)

        # Create DAR for restricted dataset -> first approval alone is NOT valid (two-person rule)
        dar = DataAccessRequest.objects.create(
            request_code='DAR-TEST-01',
            dataset=self.restricted_ds,
            study=self.study,
            requester=self.scientist,
            justification='Approved genomics analysis.',
            expires_at=date.today() + timedelta(days=30),
            status=DataAccessRequest.Status.APPROVED,
            reviewed_by=self.editor,
        )
        self.assertFalse(dar.is_currently_valid)

        # Second distinct approver satisfies two-person rule
        dar.second_approver = self.second_steward
        dar.save(update_fields=['second_approver'])
        self.assertTrue(dar.is_currently_valid)

        # Now assistant CAN cite the permitted dataset and wiki SOP
        log_after = answer_research_query(self.scientist, 'secretcohort barcode')
        self.assertIn('DS-REST-SECRET', log_after.response_text)
        self.assertIn('SOP: LIMS Sample Barcoding', log_after.response_text)

    def test_workflow_launch_retry_and_responsible_ai_model_approval_gate(self):
        from decimal import Decimal

        from django.core.exceptions import ValidationError

        from research.models import ModelMonitoringSnapshot, WorkflowRun

        self.client.force_login(self.editor)

        # Launch workflow run and resume via cached retry
        launch_resp = self.client.post(
            reverse('research:pipelines_hub'),
            {
                'action': 'launch_run',
                'run_id': 'WFR-TEST-01',
                'pipeline': str(self.pipeline.pk),
                'study': str(self.study.pk),
                'queue_name': 'cpu-standard',
                'priority': 'normal',
                'parameters_text': '{"min_q30": 30}',
            },
            follow=True,
        )
        self.assertEqual(launch_resp.status_code, 200)
        orig = WorkflowRun.objects.get(run_id='WFR-TEST-01')

        retry_resp = self.client.post(
            reverse('research:pipelines_hub'),
            {'action': 'retry_run', 'run_pk': str(orig.pk)},
            follow=True,
        )
        self.assertEqual(retry_resp.status_code, 200)
        rerun = WorkflowRun.objects.get(parent_run=orig)
        self.assertEqual(rerun.status, WorkflowRun.Status.CACHED)

        # Responsible AI release gate blocks before subgroup audit & leakage check
        with self.assertRaises(ValidationError):
            self.model_ver.approve_for_release(self.editor)

        # Satisfy prerequisites: signed evaluation report with subgroup audit + leakage check
        EvaluationReport.objects.create(
            model_version=self.model_ver,
            test_protocol='Holdout Audit',
            cohort_description='Synthetic 500 records',
            roc_auc=Decimal('0.9100'),
            subgroup_audit_passed=True,
            limitations='Synthetic fixture only.',
            reviewer=self.second_steward,
            signed_off_at=timezone.now(),
        )
        set_leakage_check(self.model_ver, True, by=self.second_steward)
        self.model_ver.approve_for_release(self.editor)
        self.model_ver.refresh_from_db()
        self.assertEqual(self.model_ver.release_state, ModelVersion.ReleaseState.PILOT_APPROVED)
        self.assertEqual(self.model_ver.approved_by, self.editor)

        # Drift monitoring snapshot triggers alert when PSI >= 0.20
        snap = ModelMonitoringSnapshot.objects.create(
            model_version=self.model_ver,
            input_drift_score=Decimal('0.2500'),
            latency_p95_ms=Decimal('55.00'),
            request_count=400,
        )
        self.assertTrue(snap.alert_triggered)

        # Lineage JSON export
        lin_resp = self.client.get(f"{reverse('research:lineage_visuals')}?study={self.study.pk}&format=json")
        self.assertEqual(lin_resp.status_code, 200)
        self.assertEqual(lin_resp.json()['study'], 'STD-INST-001')

    def test_researcher_recruitment_and_one_click_onboarding(self):
        from research.models import ResearcherApplication, ResearcherProfile

        # Public researcher application
        apply_resp = self.client.post(
            reverse('research_public:call_apply', kwargs={'slug': self.call.slug}),
            {
                'full_name': 'Dr. Grace Wanjiku',
                'email': 'grace.wanjiku@example.ac.ke',
                'orcid': '0000-0002-9999-8888',
                'affiliation': 'KEMRI Research Centre',
                'research_interests': 'Cardiometabolic epidemiology & ML calibration',
                'cv_url': 'https://orcid.org/0000-0002-9999-8888',
                'referees': 'Prof. A <a@example.org>; Dr. B <b@example.org>',
            },
            follow=True,
        )
        self.assertEqual(apply_resp.status_code, 200)
        app = ResearcherApplication.objects.get(email='grace.wanjiku@example.ac.ke')

        # Internal 1-click Accept & Onboard creates User + ResearcherProfile + Role
        self.client.force_login(self.editor)
        onboard_resp = self.client.post(
            reverse('research:calls_manage'),
            {
                'action': 'onboard_applicant',
                'app_pk': str(app.pk),
                'role_slug': self.scientist_role.slug,
                'track': ResearcherProfile.Track.COMPUTATIONAL,
            },
            follow=True,
        )
        self.assertEqual(onboard_resp.status_code, 200)
        app.refresh_from_db()
        self.assertEqual(app.stage, ResearcherApplication.Stage.ACCEPTED)
        self.assertIsNotNone(app.onboarded_user)
        self.assertEqual(app.onboarded_user.researcher_profile.orcid, '0000-0002-9999-8888')
        self.assertTrue(app.onboarded_user.has_workspace_permission('can_access_research'))

    def test_editorial_immutability_paystack_webhook_idempotency_and_public_papers_isolation(self):
        import hashlib
        import hmac
        import json
        from decimal import Decimal

        from django.core.exceptions import ValidationError
        from django.test import override_settings

        from research.models import EditorialDecision, FeeRule, ManuscriptSubmission, PaymentTransaction
        from research.paystack import issue_paystack_refund

        sub = ManuscriptSubmission.objects.create(
            submission_code='MS-TEST-009',
            call=self.call,
            title='Validated ECG Arrhythmia Calibration Benchmark',
            abstract='A comprehensive reproducible evaluation study.',
            keywords='ECG, calibration, benchmark',
            authors_text='Jane Scientist, Multition (ORCID: 0000-0002-1111-2222)',
            corresponding_author=self.scientist,
            corresponding_email=self.scientist.email,
            field='Cardiometabolic AI',
            status=ManuscriptSubmission.Status.UNDER_REVIEW,
            validation_plagiarism_passed=True,
            validation_references_passed=True,
            validation_ethics_passed=True,
            validation_data_code_passed=True,
            validation_coi_passed=True,
            validation_reproducibility_passed=True,
        )

        # 1. Under-review paper MUST NOT be visible publicly (HTML or Public API)
        self.assertEqual(self.client.get(reverse('research_public:paper_detail', kwargs={'slug': sub.slug})).status_code, 404)
        pub_api = self.client.get('/api/v1/public/papers/')
        self.assertNotIn('MS-TEST-009', [p['submission_code'] for p in pub_api.json()['results']])

        # 2. Record immutable EditorialDecision -> verify editing/deleting raises ValidationError
        dec = EditorialDecision.objects.create(
            submission=sub,
            editor=self.editor,
            round_number=1,
            decision=EditorialDecision.Decision.ACCEPT,
            rationale='Strong methodology and full 6/6 validation pass.',
        )
        sub.refresh_from_db()
        self.assertEqual(sub.status, ManuscriptSubmission.Status.APPROVED)

        dec.rationale = 'Tampered rationale'
        with self.assertRaises(ValidationError):
            dec.save()
        with self.assertRaises(ValidationError):
            dec.delete()

        # 3. Attempting to publish BEFORE Paystack fee is paid/waived MUST stay blocked!
        self.client.force_login(self.editor)
        self.client.post(
            reverse('research:submission_detail', kwargs={'pk': sub.pk}),
            {'action': 'publish_paper'},
            follow=True,
        )
        sub.refresh_from_db()
        self.assertEqual(sub.status, ManuscriptSubmission.Status.APPROVED)

        # 4. Create pending PaymentTransaction & test Paystack HMAC-SHA512 webhook + idempotency
        tx = PaymentTransaction.objects.create(
            reference='MLT-PAY-TEST-009',
            submission=sub,
            fee_rule=self.fee_rule,
            fee_type=FeeRule.FeeType.PUBLICATION_FEE,
            payer_email=self.scientist.email,
            amount_usd=Decimal('150.00'),
            currency='USD',
            status=PaymentTransaction.Status.PENDING,
        )
        webhook_payload = json.dumps(
            {
                'id': 'evt_paystack_unique_009',
                'event': 'charge.success',
                'data': {
                    'reference': 'MLT-PAY-TEST-009',
                    'amount': 15000,
                    'currency': 'USD',
                },
            }
        ).encode('utf-8')

        with override_settings(PAYSTACK_WEBHOOK_SECRET='test_webhook_secret_key', PAYSTACK_SECRET_KEY=''):
            # Invalid signature -> 403
            bad_resp = self.client.post(
                '/api/v1/research/payments/paystack/webhook/',
                data=webhook_payload,
                content_type='application/json',
                HTTP_X_PAYSTACK_SIGNATURE='invalid-signature',
            )
            self.assertEqual(bad_resp.status_code, 403)

            # Valid HMAC-SHA512 signature -> 200 & unlocks payment
            good_sig = hmac.new(b'test_webhook_secret_key', webhook_payload, hashlib.sha512).hexdigest()
            ok_resp = self.client.post(
                '/api/v1/research/payments/paystack/webhook/',
                data=webhook_payload,
                content_type='application/json',
                HTTP_X_PAYSTACK_SIGNATURE=good_sig,
            )
            self.assertEqual(ok_resp.status_code, 200)
            tx.refresh_from_db()
            self.assertEqual(tx.status, PaymentTransaction.Status.PAID)
            self.assertIsNotNone(tx.receipt_sent_at)

            # Duplicate webhook delivery -> idempotent 200 no-op
            dup_resp = self.client.post(
                '/api/v1/research/payments/paystack/webhook/',
                data=webhook_payload,
                content_type='application/json',
                HTTP_X_PAYSTACK_SIGNATURE=good_sig,
            )
            self.assertEqual(dup_resp.status_code, 200)
            self.assertIn('idempotent', dup_resp.json()['detail'].lower())

        # 5. Now publication succeeds -> visible on /papers/, BibTeX, RIS & Google Scholar meta tags!
        self.client.post(
            reverse('research:submission_detail', kwargs={'pk': sub.pk}),
            {'action': 'publish_paper'},
            follow=True,
        )
        sub.refresh_from_db()
        self.assertEqual(sub.status, ManuscriptSubmission.Status.PUBLISHED)
        self.assertEqual(sub.doi, '')  # Never made up.

        self.client.logout()
        detail_resp = self.client.get(reverse('research_public:paper_detail', kwargs={'slug': sub.slug}))
        self.assertEqual(detail_resp.status_code, 200)
        html = detail_resp.content.decode('utf-8')
        self.assertIn('name="citation_title"', html)
        self.assertNotIn('citation_doi', html)
        self.assertIn('6 of 6 checks recorded', html)

        bib_resp = self.client.get(reverse('research_public:paper_bibtex', kwargs={'slug': sub.slug}))
        self.assertEqual(bib_resp.status_code, 200)
        self.assertIn('@article{', bib_resp.content.decode('utf-8'))

        ris_resp = self.client.get(reverse('research_public:paper_ris', kwargs={'slug': sub.slug}))
        self.assertEqual(ris_resp.status_code, 200)
        self.assertIn('TY  - JOUR', ris_resp.content.decode('utf-8'))

        # 6. Refund workflow updates status & audit trail
        ok_ref, _ = issue_paystack_refund(tx, 'Test refund audit', actor=self.editor)
        self.assertTrue(ok_ref)
        tx.refresh_from_db()
        self.assertEqual(tx.status, PaymentTransaction.Status.REFUNDED)
