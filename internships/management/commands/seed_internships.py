"""Seed realistic Multition Internship programs, USD 10.00 application opportunities, onboarding items, criteria, and certificate template."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.utils import timezone

from divisions.models import Division
from internships.models import (
    CertificateTemplate,
    EvaluationCriterion,
    InternshipCategory,
    InternshipOpportunity,
    InternshipProgram,
    LearningResource,
    OnboardingRequirement,
)
from workspace.models import Department


class Command(BaseCommand):
    help = 'Seed Multition Internship Management System baseline programs, opportunities ($10 USD fee), onboarding checklist, evaluation criteria, and certificate template.'

    def handle(self, *args, **options):
        health = Division.objects.get(slug='health')
        dept_ai, _ = Department.objects.get_or_create(
            code='CLAI',
            defaults={'division': health, 'name': 'Clinical AI & Signal Research', 'description': 'ECG, Diabetes & Medical Imaging AI research.'},
        )
        dept_eng, _ = Department.objects.get_or_create(
            code='ENG',
            defaults={'division': health, 'name': 'Platform & Clinical Software Engineering', 'description': 'Full-stack healthcare platform & edge engineering.'},
        )
        dept_bio, _ = Department.objects.get_or_create(
            code='BIO',
            defaults={'division': health, 'name': 'Computational Biology & Metabolic Research', 'description': 'Glycemic modeling & bioinformatics.'},
        )

        prog_hybrid, _ = InternshipProgram.objects.get_or_create(
            code='MHT-FELLOW-2026',
            defaults={
                'division': health,
                'name': 'Multition Clinical AI & Digital Health Fellowship',
                'department': dept_ai,
                'description': 'Structured hybrid internship combining mentorship, weekly reporting, and real clinical AI deliverables.',
                'default_category': InternshipCategory.HYBRID,
                'attendance_required': True,
                'learning_module_enabled': True,
                'required_reports_count': 2,
                'minimum_evaluation_score': Decimal('70.00'),
                'default_application_fee': Decimal('10.00'),
                'fee_currency': 'USD',
            },
        )
        prog_project, _ = InternshipProgram.objects.get_or_create(
            code='MHT-PROJ-2026',
            defaults={
                'division': health,
                'name': 'Project-Based Applied Engineering Track',
                'department': dept_eng,
                'description': 'Deliverable-driven remote internship evaluated strictly on approved project milestones and code quality.',
                'default_category': InternshipCategory.PROJECT_BASED,
                'attendance_required': False,
                'learning_module_enabled': True,
                'required_reports_count': 1,
                'minimum_evaluation_score': Decimal('70.00'),
                'default_application_fee': Decimal('10.00'),
                'fee_currency': 'USD',
            },
        )

        today = timezone.localdate()
        opportunities_spec = [
            {
                'slug': 'clinical-ai-ecg-research-intern',
                'title': 'Clinical AI & ECG Signal Analysis Intern',
                'program': prog_hybrid,
                'department': dept_ai,
                'category': InternshipCategory.HYBRID,
                'technical_specialization': 'Machine Learning & Biomedical Signal Processing',
                'work_arrangement': InternshipOpportunity.WorkArrangement.HYBRID,
                'location': 'Nairobi, Kenya / Remote',
                'duration_label': '3 Months',
                'available_positions': 4,
                'compensation_type': InternshipOpportunity.CompensationType.STIPEND,
                'compensation_details': 'Monthly research stipend plus conference/publication support.',
                'application_fee_amount': Decimal('10.00'),
                'application_fee_currency': 'USD',
                'description': 'Work alongside clinical AI researchers on real-time ECG arrhythmia detection, model calibration, and validation reporting.',
                'objectives': 'Design reproducible preprocessing pipelines, run benchmark evaluations, and co-author technical validation memos.',
                'responsibilities': 'Prepare datasets, train and evaluate deep learning models, submit weekly progress reports, and present milestone demos.',
                'expected_learning_outcomes': 'End-to-end clinical ML validation, bias auditing, ONNX model packaging, and scientific documentation.',
                'required_skills': 'Python, PyTorch or TensorFlow, NumPy, Signal Processing, Git',
                'academic_qualifications': 'Undergraduate (3rd/4th year) or Graduate student in Computer Science, Biomedical Engineering, Data Science, or Mathematics.',
                'eligibility_requirements': 'Must submit CV, cover letter, and USD 10.00 application processing fee (or approved hardship waiver).',
                'interview_requirements': '30-minute technical & motivation video interview with clinical research panel.',
            },
            {
                'slug': 'django-healthcare-platform-engineering-intern',
                'title': 'Full-Stack Healthcare Platform Engineering Intern (Project-Based)',
                'program': prog_project,
                'department': dept_eng,
                'category': InternshipCategory.PROJECT_BASED,
                'technical_specialization': 'Backend Systems & Clinical Web Engineering',
                'work_arrangement': InternshipOpportunity.WorkArrangement.REMOTE,
                'location': 'Remote (Global / East Africa Time Preferred)',
                'duration_label': 'Milestone-Driven (8-12 Weeks)',
                'available_positions': 5,
                'compensation_type': InternshipOpportunity.CompensationType.STIPEND,
                'compensation_details': 'Milestone completion stipend upon approved deliverables.',
                'application_fee_amount': Decimal('10.00'),
                'application_fee_currency': 'USD',
                'description': 'Deliver production-grade Django modules, secure RBAC workflows, automated test suites, and accessible interfaces for Multition systems.',
                'objectives': 'Complete assigned software architecture milestones with full test coverage and clean security posture.',
                'responsibilities': 'Implement tasks on project boards, submit versioned code archives or GitHub PR links, respond to supervisor code reviews.',
                'expected_learning_outcomes': 'Production Django architecture, security auditing, automated testing, and code review discipline.',
                'required_skills': 'Python, Django, PostgreSQL/SQLite, Semantic HTML/CSS, JavaScript, Git',
                'academic_qualifications': 'Students or recent graduates in Software Engineering, Computer Science, or equivalent portfolio.',
                'eligibility_requirements': 'Active GitHub or technical portfolio and USD 10.00 application processing fee.',
                'interview_requirements': 'Code walkthrough & architecture discussion (online).',
            },
            {
                'slug': 'diabetes-metabolic-analytics-time-intern',
                'title': 'Diabetes & Metabolic Analytics Intern (Time-Based)',
                'program': prog_hybrid,
                'department': dept_bio,
                'category': InternshipCategory.TIME_BASED,
                'technical_specialization': 'Epidemiology, Biostatistics & Glycemic Modeling',
                'work_arrangement': InternshipOpportunity.WorkArrangement.ONSITE,
                'location': 'Nairobi, Kenya',
                'duration_label': '6 Months',
                'available_positions': 3,
                'compensation_type': InternshipOpportunity.CompensationType.PAID,
                'compensation_details': 'Paid monthly internship allowance.',
                'application_fee_amount': Decimal('10.00'),
                'application_fee_currency': 'USD',
                'description': 'Support longitudinal CGM and HbA1c predictive modeling, clinical cohort curation, and regulatory evidence synthesis.',
                'objectives': 'Maintain rigorous weekly biostatistics logs and deliver validated metabolic risk dashboards.',
                'responsibilities': 'Clean anonymized clinical datasets, draft weekly reports, attend supervision check-ins, and support final research evaluation.',
                'expected_learning_outcomes': 'Clinical biostatistics, data governance, longitudinal modeling, and healthcare ethics compliance.',
                'required_skills': 'Python or R, Statistics, Pandas, Data Visualization, Scientific Writing',
                'academic_qualifications': 'Degree candidate or graduate in Biostatistics, Bioinformatics, Public Health, or Medicine.',
                'eligibility_requirements': 'Available for full 6-month structured cohort; USD 10.00 application processing fee.',
                'interview_requirements': 'Structured statistical reasoning and ethics interview.',
            },
        ]

        created_opps = 0
        for spec in opportunities_spec:
            _, created = InternshipOpportunity.objects.get_or_create(
                slug=spec['slug'],
                defaults={
                    **spec,
                    'status': InternshipOpportunity.Status.PUBLISHED,
                    'visibility': InternshipOpportunity.Visibility.PUBLIC,
                    'open_date': today - timedelta(days=5),
                    'close_date': today + timedelta(days=90),
                    'expected_start_date': today + timedelta(days=20),
                    'expected_end_date': today + timedelta(days=110),
                },
            )
            if created:
                created_opps += 1

        onboarding_items = [
            ('confirm-profile', 'Confirm Personal, Contact & Academic Information', OnboardingRequirement.RequirementType.PROFILE_CONFIRM, True, False, 10, 'Verify your full legal name, emergency contact, institution, and time zone are accurate.'),
            ('internship-agreement', 'Review & Accept Official Internship Agreement', OnboardingRequirement.RequirementType.AGREEMENT, True, False, 20, 'I agree to fulfill assigned internship objectives, supervision schedules, and professional standards.'),
            ('confidentiality-nda', 'Review & Sign Confidentiality & Non-Disclosure Agreement', OnboardingRequirement.RequirementType.AGREEMENT, True, False, 30, 'I undertake to protect confidential clinical, research, and proprietary platform data.'),
            ('ip-agreement', 'Review & Sign Intellectual Property Agreement', OnboardingRequirement.RequirementType.AGREEMENT, True, False, 40, 'I acknowledge intellectual property ownership and open-research attribution rules for project deliverables.'),
            ('code-of-conduct', 'Acknowledge Code of Conduct & Data Protection Policy', OnboardingRequirement.RequirementType.AGREEMENT, True, False, 50, 'I agree to uphold ethical research standards, respectful collaboration, and strict information security.'),
            ('identity-verification', 'Upload Identity / Student Verification Document (Confidential)', OnboardingRequirement.RequirementType.IDENTITY_DOCUMENT, False, True, 60, 'Optional or legally required ID/student card. Strictly accessible only to HR/Coordinators/Administrators.'),
            ('orientation-complete', 'Confirm Supervisor, Department & Orientation Completion', OnboardingRequirement.RequirementType.ORIENTATION, True, False, 70, 'Confirm introductory orientation with your assigned supervisor and department.'),
        ]
        for code, title, rtype, mandatory, sensitive, order, desc in onboarding_items:
            OnboardingRequirement.objects.get_or_create(
                code=code,
                program=None,
                defaults={
                    'title': title,
                    'requirement_type': rtype,
                    'is_mandatory': mandatory,
                    'is_sensitive_identity_doc': sensitive,
                    'display_order': order,
                    'description': desc,
                    'agreement_text': desc,
                    'is_active': True,
                },
            )

        criteria = [
            ('Technical Ability & Domain Mastery', 20, 10),
            ('Quality & Rigor of Work Deliverables', 20, 20),
            ('Problem-Solving & Initiative', 15, 30),
            ('Communication & Documentation Quality', 15, 40),
            ('Collaboration & Responsiveness to Feedback', 15, 50),
            ('Consistency, Timeliness & Professionalism', 15, 60),
        ]
        for name, weight, order in criteria:
            EvaluationCriterion.objects.get_or_create(
                name=name,
                program=None,
                defaults={'weight': weight, 'max_score': 100, 'display_order': order, 'is_active': True},
            )

        CertificateTemplate.objects.get_or_create(
            name='Multition Official A4 Landscape Certificate',
            defaults={
                'organization_name': 'Multition Health Tech',
                'organization_subtitle': 'Clinical AI Research, Digital Health & Engineering Internship Program',
                'primary_color_hex': '#102D43',
                'accent_color_hex': '#159A9C',
                'gold_color_hex': '#B8933F',
                'director_name': 'Tirop Meshack',
                'director_title': 'Director, Multition Health Tech',
                'default_supervisor_title': 'Internship Supervisor',
                'is_default': True,
                'is_active': True,
            },
        )

        LearningResource.objects.get_or_create(
            title='Multition Clinical AI Governance, Security & Engineering Handbook',
            defaults={
                'program': prog_hybrid,
                'resource_type': LearningResource.ResourceType.DOCUMENT,
                'description': 'Mandatory orientation handbook covering secure coding, research ethics, HIPAA/DPA privacy, and deliverable review standards.',
                'skill_tag': 'Clinical AI Governance',
                'is_mandatory': True,
            },
        )

        self.stdout.write(
            self.style.SUCCESS(
                f'Seeded Multition IMS: {InternshipProgram.objects.count()} programs, '
                f'{InternshipOpportunity.objects.count()} opportunities ({created_opps} new, USD 10.00 fee), '
                f'{OnboardingRequirement.objects.count()} onboarding items, '
                f'{EvaluationCriterion.objects.count()} evaluation criteria.'
            )
        )
