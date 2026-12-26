import os
import secrets
from datetime import date, timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.utils import timezone

from accounts.models import Role, User, UserRoleAssignment
from divisions.models import Division
from research.models import (
    Dataset,
    EvaluationReport,
    ExperimentRun,
    ModelVersion,
    PartnerOrganization,
    PartnerStudyAccess,
    ResearchStudy,
)
from website.models import CareerRole, NewsArticle, Product
from workspace.models import (
    ActionItem,
    Announcement,
    Applicant,
    BudgetCategory,
    Decision,
    Department,
    Document,
    DocumentVersion,
    Employee,
    ExpenseRecord,
    Meeting,
    Milestone,
    Notification,
    Project,
    ProjectMember,
    Task,
)


ROLES_SPEC = [
    {
        'slug': 'super-administrator',
        'name': 'Super Administrator',
        'description': 'System configuration, access management and all modules; designated administrators only.',
        'can_manage_users': True,
        'can_manage_directory': True,
        'can_manage_projects': True,
        'can_approve_projects': True,
        'can_manage_documents': True,
        'can_approve_documents': True,
        'can_access_restricted_documents': True,
        'can_access_research': True,
        'can_manage_research': True,
        'can_manage_inquiries': True,
        'can_manage_recruitment': True,
        'can_access_finance': True,
        'can_approve_expenses': True,
        'can_access_partner_portal': True,
        'can_view_audit_logs': True,
        'can_restore_backups': True,
    },
    {
        'slug': 'ceo-managing-director',
        'name': 'CEO / Managing Director',
        'description': 'Company-wide overview, strategic projects, approved reports and leadership decisions.',
        'can_manage_directory': True,
        'can_manage_projects': True,
        'can_approve_projects': True,
        'can_approve_documents': True,
        'can_access_restricted_documents': True,
        'can_access_research': True,
        'can_manage_inquiries': True,
        'can_manage_recruitment': True,
        'can_access_finance': True,
        'can_approve_expenses': True,
        'can_view_audit_logs': True,
    },
    {
        'slug': 'cto',
        'name': 'CTO',
        'description': 'Engineering projects, technical documentation, product delivery and technical team access.',
        'can_manage_users': True,
        'can_manage_projects': True,
        'can_approve_projects': True,
        'can_manage_documents': True,
        'can_approve_documents': True,
        'can_access_restricted_documents': True,
        'can_access_research': True,
        'can_manage_research': True,
        'can_view_audit_logs': True,
    },
    {
        'slug': 'medical-director',
        'name': 'Medical Director',
        'description': 'Clinical strategy, research oversight and clinical documentation permitted by policy.',
        'can_approve_projects': True,
        'can_approve_documents': True,
        'can_access_restricted_documents': True,
        'can_access_research': True,
        'can_manage_research': True,
        'can_manage_inquiries': True,
        'can_access_partner_portal': True,
    },
    {
        'slug': 'research-lead',
        'name': 'Research Lead',
        'description': 'Research projects, study records, publications and approved dataset metadata.',
        'can_manage_projects': True,
        'can_manage_documents': True,
        'can_access_research': True,
        'can_manage_research': True,
    },
    {
        'slug': 'ai-engineer-data-scientist',
        'name': 'AI Engineer / Data Scientist',
        'description': 'Assigned technical projects, experiment records, model registry and approved datasets.',
        'can_access_research': True,
    },
    {
        'slug': 'operations-administration',
        'name': 'Operations / Administration',
        'description': 'Employee directory, meetings, recruitment and general operations as authorized.',
        'can_manage_directory': True,
        'can_manage_documents': True,
        'can_manage_inquiries': True,
        'can_manage_recruitment': True,
    },
    {
        'slug': 'finance-officer',
        'name': 'Finance Officer',
        'description': 'Financial records, budgets, expense workflows and relevant reports.',
        'can_access_restricted_documents': True,
        'can_access_finance': True,
        'can_approve_expenses': True,
    },
    {
        'slug': 'employee-intern',
        'name': 'Employee / Intern',
        'description': 'Own profile, assigned tasks, approved project resources and permitted documents.',
    },
    {
        'slug': 'clinical-validation-partner',
        'name': 'Clinical Validation Partner',
        'description': 'Strictly isolated external clinical, ethics, or validation reviewer with scoped access to shared studies only.',
        'can_access_partner_portal': True,
    },
]

PRODUCTS_SPEC = [
    {
        'slug': 'multition-cardioai',
        'name': 'Multition CardioAI',
        'tagline': 'Research into reading ECG signals, one clearly defined heart rhythm question at a time.',
        'technology_area': 'Heart signals',
        'maturity_stage': Product.MaturityStage.CONCEPT,
        'claim_boundary': (
            'This is a research idea. It has not been tested for medical use and is not approved for diagnosis.'
        ),
        'problem_statement': (
            'Many hospitals wait a long time for a specialist to read an ECG. We study whether a narrow model can '
            'help a clinician with that work.'
        ),
        'intended_users': 'Researchers today. Health professionals only after full testing and approval.',
        'intended_use': 'Planning studies on ECG recordings that already exist, and comparing methods.',
        'explicit_exclusions': (
            'Diagnosis without a clinician, emergencies, checking your own health, or deciding on a treatment.'
        ),
        'inputs_spec': (
            'ECG recordings without any name or number of a patient, with the recording speed and the leads '
            'written down.'
        ),
        'processing_summary': (
            'The signal is cleaned and checked, then a model sorts it. The same patient is never in both the '
            'training data and the test data.'
        ),
        'outputs_spec': 'A probability for each rhythm and how sure the model is. Never a diagnosis.',
        'human_oversight': 'A researcher or clinician must read every result. The software takes no medical action.',
        'evidence_summary': 'None yet. We publish no performance figures before a test at an independent site.',
        'known_limitations': (
            'We do not know yet how it performs with other ECG machines, noisy signals or different groups of '
            'patients.'
        ),
        'privacy_security_summary': 'Research uses licensed data without names, under a written agreement on its use.',
        'regulatory_status': 'None. It is not approved as a medical device.',
        'is_featured': True,
        'display_order': 1,
    },
    {
        'slug': 'multition-imagingai',
        'name': 'Multition ImagingAI',
        'tagline': 'Research into medical pictures, one kind of scan and one question at a time.',
        'technology_area': 'Medical pictures',
        'maturity_stage': Product.MaturityStage.CONCEPT,
        'claim_boundary': (
            'This is a research idea. It has not been tested for medical use and is not approved for diagnosis.'
        ),
        'problem_statement': (
            'There are more scans to read than specialists to read them. We study whether a model with one narrow '
            'task can help.'
        ),
        'intended_users': 'Researchers in medical imaging and radiology departments of universities.',
        'intended_use': 'Studying one kind of scan and one task, with the approval of an ethics committee.',
        'explicit_exclusions': (
            'Replacing a radiologist, writing a report alone, or reading scans of patients without permission.'
        ),
        'inputs_spec': (
            'Scans without any name or number of a patient, with the machine and the settings written down and '
            'labels checked by an expert.'
        ),
        'processing_summary': (
            'Scans are brought to the same size and scale, then a model marks an area or sorts the scan. The same '
            'patient is never in both the training data and the test data.'
        ),
        'outputs_spec': 'Marked areas and a test report for an expert to look at.',
        'human_oversight': 'An imaging specialist must look at every result.',
        'evidence_summary': (
            'None yet. Permission to use data, ethics approval and a first test come before any figures.'
        ),
        'known_limitations': (
            'A model can fail on scans from another machine, another hospital or another group of patients.'
        ),
        'privacy_security_summary': (
            'Patient details must be removed from the files first. Only named people get access, and access is '
            'recorded.'
        ),
        'regulatory_status': 'None. Medical use would need approval as a medical device.',
        'is_featured': False,
        'display_order': 2,
    },
    {
        'slug': 'multition-metabolicai',
        'name': 'Multition MetabolicAI',
        'tagline': 'Research into blood sugar and other long-term measurements, and what they say about risk.',
        'technology_area': 'Long-term health data',
        'maturity_stage': Product.MaturityStage.CONCEPT,
        'claim_boundary': (
            'This is a research idea. It has not been tested for medical use and must not be used to judge the '
            'risk of a patient.'
        ),
        'problem_statement': (
            'Diabetes and related conditions build up over years. We study how measurements over time could show '
            'the risk earlier.'
        ),
        'intended_users': 'Researchers in public health and clinical research teams.',
        'intended_use': 'Studying groups of people in data that already exists, and improving the method.',
        'explicit_exclusions': 'Choosing a treatment, deciding about insurance, or giving a person a risk score.',
        'inputs_spec': 'Laboratory values and clinical notes over time, without names, with missing values marked.',
        'processing_summary': (
            'The model may only use what was known at the time. Results are checked for each group of people.'
        ),
        'outputs_spec': 'Estimated risk over time, with a range, and results for each group.',
        'human_oversight': 'A specialist must interpret the results. A score is not a diagnosis.',
        'evidence_summary': 'None yet. Permission to use data and ethics approval come first.',
        'known_limitations': 'Missing laboratory values, or data from people unlike yours, can make the results wrong.',
        'privacy_security_summary': (
            'We plan to use as little data as possible and to remove names, in line with the Data Protection Act '
            'of Kenya.'
        ),
        'regulatory_status': 'None. We will check which rules apply before any medical use.',
        'is_featured': False,
        'display_order': 3,
    },
    {
        'slug': 'multition-bioai',
        'name': 'Multition BioAI',
        'tagline': 'Research tools for genes and other biological data, built so that others can repeat the work.',
        'technology_area': 'Biology and genes',
        'maturity_stage': Product.MaturityStage.CONCEPT,
        'claim_boundary': 'This is a research idea. It is not tested for genetic advice or diagnosis.',
        'problem_statement': (
            'Research on genes needs exact records of data and methods, and African populations are missing from '
            'much of the data in use today.'
        ),
        'intended_users': 'Laboratories and research groups at universities.',
        'intended_use': 'Answering one defined biological question with data that may be used for it.',
        'explicit_exclusions': 'Genetic advice, diagnosis, or reports sold to private persons.',
        'inputs_spec': 'Biological data with a licence and the consent of the people it comes from.',
        'processing_summary': (
            'Every step runs with fixed versions of the software, so the same data gives the same result.'
        ),
        'outputs_spec': 'A summary of the analysis and ideas for further experiments.',
        'human_oversight': 'A scientist in the field must interpret the results and confirm them by experiment.',
        'evidence_summary': 'None yet. We have not chosen the question and the data.',
        'known_limitations': (
            'Differences between laboratories, and gaps in reference data, can lead to wrong conclusions.'
        ),
        'privacy_security_summary': (
            'Genetic data is highly sensitive. It must be kept apart from all other company data.'
        ),
        'regulatory_status': 'None. Medical use would need its own approval.',
        'is_featured': False,
        'display_order': 4,
    },
]

DEPARTMENTS_SPEC = [
    {'code': 'EXEC', 'name': 'Executive & Governance', 'description': 'Company strategy, governance, partnerships, and leadership decisions.'},
    {'code': 'ENG', 'name': 'Software Engineering', 'description': 'Core web platform, Workspace, APIs, infrastructure, and security engineering.'},
    {'code': 'RES', 'name': 'AI & Biomedical Research', 'description': 'Study design, dataset provenance, model training, and evaluation.'},
    {'code': 'CLIN', 'name': 'Clinical & Medical Affairs', 'description': 'Clinical relevance, intended-use review, patient safety, and ethics oversight.'},
    {'code': 'OPS', 'name': 'Operations & Compliance', 'description': 'Directory, recruitment, privacy governance, finance, and legal coordination.'},
]

ARTICLES_SPEC = [
    {
        'slug': 'establishing-multition-health-tech-foundations',
        'title': 'What we are building first',
        'category': NewsArticle.Category.ANNOUNCEMENT,
        'summary': 'Before any product, we are building a public website, a workspace for our team and a platform for research.',
        'body': (
            'We do not want to promise more than we can show. So we start with three separate systems.\n\n'
            'This website says what we do and how far each product has come. Our internal workspace holds '
            'projects, documents and a record of who did what. Our research platform keeps the data, the '
            'experiments and the test reports behind each model.\n\n'
            'Next, we want to talk to hospitals and research groups and choose one narrow problem to work on. '
            'If you have one in mind, write to us.'
        ),
        'author_name': 'Multition Health Tech',
        'published_at': date(2026, 11, 23),
    },
    {
        'slug': 'evidence-before-claims-our-ai-maturity-framework',
        'title': 'Evidence before claims: how we label our products',
        'category': NewsArticle.Category.GOVERNANCE,
        'summary': 'Every product page says how far the product has come, what it must not be used for and who makes the decision.',
        'body': (
            'Trust in medical technology starts with honesty about what a system can and cannot do today.\n\n'
            'Each of our products has one of six stages: concept, research prototype, internal validation, '
            'external validation, controlled pilot or authorized deployment. All our medical products started '
            'as concepts, and the product page shows the stage of today.\n\n'
            'Before a prototype moves on, we write down what the model is for, where its data comes from, how '
            'it was tested and where it fails. A qualified health professional always makes the medical decision.'
        ),
        'author_name': 'Multition Health Tech',
        'published_at': date(2026, 11, 23),
    },
]

BUDGET_CATEGORIES_SPEC = [
    {
        'code': 'FIN-SETUP',
        'name': 'Legal Setup, Registration & Governance',
        'fiscal_year': 2026,
        'planned_annual_amount': Decimal('0.00'),
        'currency': 'KES',
        'description': 'Company incorporation, domain registration, legal/privacy counsel, and regulatory advisory (Section 16).',
    },
    {
        'code': 'FIN-BRAND',
        'name': 'Brand Identity & Design Assets',
        'fiscal_year': 2026,
        'planned_annual_amount': Decimal('0.00'),
        'currency': 'KES',
        'description': 'Design systems, brand collateral, accessibility audits, and visual communication assets.',
    },
    {
        'code': 'FIN-DEV',
        'name': 'Core Software Engineering & Tooling',
        'fiscal_year': 2026,
        'planned_annual_amount': Decimal('0.00'),
        'currency': 'KES',
        'description': 'Development tools, source control, CI/CD, and engineering contractor support.',
    },
    {
        'code': 'FIN-CLOUD',
        'name': 'Cloud Hosting, Storage & Backups',
        'fiscal_year': 2026,
        'planned_annual_amount': Decimal('0.00'),
        'currency': 'KES',
        'description': 'Managed PostgreSQL, encrypted object storage, TLS/CDN, staging and production servers.',
    },
    {
        'code': 'FIN-GPU',
        'name': 'AI Research Compute & GPU Workloads',
        'fiscal_year': 2026,
        'planned_annual_amount': Decimal('0.00'),
        'currency': 'KES',
        'description': 'On-demand GPU training and evaluation compute for approved research protocols.',
    },
    {
        'code': 'FIN-DATA',
        'name': 'Dataset Licensing, Acquisition & Curation',
        'fiscal_year': 2026,
        'planned_annual_amount': Decimal('0.00'),
        'currency': 'KES',
        'description': 'Licensed benchmark datasets, annotation tooling, and data quality verification.',
    },
    {
        'code': 'FIN-CLIN',
        'name': 'Clinical Validation & Ethics Review',
        'fiscal_year': 2026,
        'planned_annual_amount': Decimal('0.00'),
        'currency': 'KES',
        'description': 'IRB/ethics submissions, clinical advisory workshops, and external validation studies.',
    },
    {
        'code': 'FIN-SEC',
        'name': 'Security, Monitoring & Penetration Testing',
        'fiscal_year': 2026,
        'planned_annual_amount': Decimal('0.00'),
        'currency': 'KES',
        'description': 'Vulnerability scanning, external security reviews, logging, and incident readiness.',
    },
    {
        'code': 'FIN-OPS',
        'name': 'People Operations, Recruitment & Administration',
        'fiscal_year': 2026,
        'planned_annual_amount': Decimal('0.00'),
        'currency': 'KES',
        'description': 'Staff onboarding, workspace software licenses, accounting, and general office administration.',
    },
    {
        'code': 'FIN-COMM',
        'name': 'Scientific Publications & Partnerships',
        'fiscal_year': 2026,
        'planned_annual_amount': Decimal('0.00'),
        'currency': 'KES',
        'description': 'Open-access publication fees, institutional workshops, and scientific conferences.',
    },
]


class Command(BaseCommand):
    help = 'Seed Multition Health Tech RBAC roles, proposed products, departments, and optional local demo data.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--demo',
            action='store_true',
            help='Also create synthetic local development demo users, projects, tasks, and research records.',
        )
        parser.add_argument(
            '--password',
            help='Password for new demo users (default: DEMO_SEED_PASSWORD or a random one, printed once).',
        )

    def handle(self, *args, **options):
        roles = {}
        for spec in ROLES_SPEC:
            role, _ = Role.objects.update_or_create(slug=spec['slug'], defaults=spec)
            roles[role.slug] = role
        self.stdout.write(self.style.SUCCESS(f'Seeded {len(roles)} RBAC roles.'))

        # Only new rows are filed under Health, so running this again keeps a later choice made in the admin.
        health = Division.objects.get(slug='health')
        for prod_spec in PRODUCTS_SPEC:
            Product.objects.update_or_create(
                slug=prod_spec['slug'], defaults=prod_spec, create_defaults={**prod_spec, 'division': health}
            )
        self.stdout.write(self.style.SUCCESS(f'Seeded {len(PRODUCTS_SPEC)} proposed AI product specifications.'))

        departments = {}
        for dept_spec in DEPARTMENTS_SPEC:
            dept, _ = Department.objects.update_or_create(
                code=dept_spec['code'], defaults=dept_spec, create_defaults={**dept_spec, 'division': health}
            )
            departments[dept.code] = dept
        self.stdout.write(self.style.SUCCESS(f'Seeded {len(departments)} departments.'))

        for art_spec in ARTICLES_SPEC:
            NewsArticle.objects.update_or_create(
                slug=art_spec['slug'], defaults=art_spec, create_defaults={**art_spec, 'division': health}
            )
        self.stdout.write(self.style.SUCCESS(f'Seeded {len(ARTICLES_SPEC)} published editorial updates.'))

        budget_categories = {}
        for cat_spec in BUDGET_CATEGORIES_SPEC:
            cat, _ = BudgetCategory.objects.update_or_create(code=cat_spec['code'], defaults=cat_spec)
            budget_categories[cat.code] = cat
        self.stdout.write(self.style.SUCCESS(f'Seeded {len(budget_categories)} Section 16 budget categories.'))

        from website.cms import seed_website_cms

        created_pages, created_sections = seed_website_cms()
        self.stdout.write(
            self.style.SUCCESS(
                f'Verified admin-editable CMS pages ({created_pages} new pages, {created_sections} new sections).'
            )
        )

        from website.public_texts import apply_new_texts

        self.stdout.write(self.style.SUCCESS(f'Gave {len(apply_new_texts())} public texts their new default.'))

        if options['demo']:
            self._seed_demo_data(roles, departments, budget_categories, options['password'])

    def _seed_demo_data(self, roles, departments, budget_categories, password=None):
        password = password or os.environ.get('DEMO_SEED_PASSWORD')
        generated = not password
        password = password or f'Demo-{secrets.token_urlsafe(9)}'
        admin_user, created = User.objects.get_or_create(
            email='admin@multitionhealth.com',
            defaults={
                'full_name': 'Multition Dev Admin',
                'is_staff': True,
                'is_superuser': True,
                'is_active': True,
                'mfa_enabled': True,
            },
        )
        if created:
            admin_user.set_password(password)
            admin_user.save()

        research_user, r_created = User.objects.get_or_create(
            email='research@multitionhealth.com',
            defaults={
                'full_name': 'Dr. Demo Research Lead',
                'is_staff': False,
                'is_superuser': False,
                'is_active': True,
                'mfa_enabled': False,
            },
        )
        if r_created:
            research_user.set_password(password)
            research_user.save()

        UserRoleAssignment.objects.get_or_create(
            user=admin_user,
            role=roles['super-administrator'],
            revoked_at__isnull=True,
            defaults={'scope': 'organization', 'assigned_by': admin_user},
        )
        UserRoleAssignment.objects.get_or_create(
            user=research_user,
            role=roles['research-lead'],
            revoked_at__isnull=True,
            defaults={'scope': 'RES', 'assigned_by': admin_user},
        )

        Employee.objects.get_or_create(
            user=admin_user,
            defaults={
                'employee_number': 'MHT-001',
                'full_name': admin_user.full_name,
                'department': departments['ENG'],
                'title': 'Platform Administrator (Local Demo)',
                'employment_status': Employee.EmploymentStatus.ACTIVE,
                'skills': 'Django, Architecture, Security, Governance',
                'location': 'Nairobi, Kenya',
                'onboarding_completed': True,
            },
        )
        Employee.objects.get_or_create(
            user=research_user,
            defaults={
                'employee_number': 'MHT-002',
                'full_name': research_user.full_name,
                'department': departments['RES'],
                'title': 'Research Lead (Local Demo)',
                'employment_status': Employee.EmploymentStatus.ACTIVE,
                'skills': 'Clinical AI, Evaluation, Signal Processing, Reproducibility',
                'location': 'Nairobi, Kenya',
                'onboarding_completed': True,
            },
        )

        today = timezone.localdate()
        project, _ = Project.objects.get_or_create(
            code='PRJ-FOUND-01',
            defaults={
                'name': 'Phase 1-2 Launch: Corporate Website & Workspace MVP',
                'owner': admin_user,
                'sponsor': admin_user,
                'department': departments['ENG'],
                'objective': (
                    'Complete founder review of company facts, legal notices, accessibility checks, '
                    'and pilot testing of Multition Workspace MVP.'
                ),
                'status': Project.Status.ACTIVE,
                'priority': Project.Priority.HIGH,
                'start_date': today,
                'target_end_date': today + timedelta(days=30),
                'budget_reference': 'BUD-2026-INIT',
                'risks_summary': 'Requires founder sign-off on legal entity details, domain registration, and privacy review.',
            },
        )
        ProjectMember.objects.get_or_create(
            project=project,
            user=admin_user,
            defaults={'project_role': 'Technical Lead', 'access_scope': ProjectMember.AccessScope.LEAD},
        )
        ProjectMember.objects.get_or_create(
            project=project,
            user=research_user,
            defaults={'project_role': 'Research Reviewer', 'access_scope': ProjectMember.AccessScope.CONTRIBUTOR},
        )

        ms1, _ = Milestone.objects.get_or_create(
            project=project,
            title='Founder Legal & Brand Facts Confirmed',
            defaults={'target_date': today + timedelta(days=10), 'status': Milestone.Status.IN_PROGRESS},
        )
        Milestone.objects.get_or_create(
            project=project,
            title='Workspace Pilot Sign-Off & Security Review',
            defaults={'target_date': today + timedelta(days=25), 'status': Milestone.Status.PLANNED},
        )

        Task.objects.get_or_create(
            project=project,
            title='Confirm registered entity name, official email, and domain ownership',
            defaults={
                'milestone': ms1,
                'assignee': admin_user,
                'creator': admin_user,
                'priority': Task.Priority.HIGH,
                'status': Task.Status.IN_PROGRESS,
                'due_date': today + timedelta(days=7),
                'description': 'Section 2.4 & Section 19 founder checklist before production launch.',
            },
        )
        Task.objects.get_or_create(
            project=project,
            title='Select initial priority AI product use case & dataset governance pathway',
            defaults={
                'milestone': ms1,
                'assignee': research_user,
                'creator': admin_user,
                'priority': Task.Priority.HIGH,
                'status': Task.Status.TODO,
                'due_date': today + timedelta(days=14),
                'description': 'Evaluate CardioAI, ImagingAI, MetabolicAI, and BioAI against data access and clinical partnership readiness.',
            },
        )

        doc, doc_created = Document.objects.get_or_create(
            title='Data Classification, Retention & Deletion Policy (Draft)',
            defaults={
                'folder': 'Governance / Privacy',
                'category': 'Policy',
                'owner': admin_user,
                'project': project,
                'classification': Document.Classification.INTERNAL,
                'retention_months': 36,
                'status': Document.Status.IN_REVIEW,
                'description': 'Defines Public, Internal, Confidential, Restricted, and Regulated data handling rules.',
            },
        )
        if doc_created:
            DocumentVersion.objects.create(
                document=doc,
                version_number=1,
                storage_reference='docs/data-classification-policy.md',
                change_notes='Initial baseline policy draft aligned with Section 10.3 & 11.5.',
                uploaded_by=admin_user,
            )

        Announcement.objects.get_or_create(
            title='Welcome to Multition Workspace (Local Development Build)',
            defaults={
                'body': (
                    'This local workspace includes synthetic test records only (Section 12.2). '
                    'Complete the Founder Decisions checklist before deploying to production.'
                ),
                'author': admin_user,
                'is_pinned': True,
            },
        )

        study, _ = ResearchStudy.objects.get_or_create(
            study_id='STD-CARDIO-000-SYNTH',
            defaults={
                'division': Division.objects.get(slug='health'),
                'title': 'Synthetic Reproducibility Pipeline Verification Study',
                'product_line': 'Multition CardioAI',
                'objective': 'Verify end-to-end study registry, dataset metadata, experiment tracking, and model card governance using non-clinical synthetic test data.',
                'hypothesis': 'Reproducible logging captures dataset version, commit SHA, random seed, and task metrics accurately.',
                'principal_investigator': research_user,
                'protocol_reference': 'PROT-SYNTH-2026-00',
                'ethics_approval_ref': 'N/A (Synthetic Verification)',
                'status': ResearchStudy.Status.ACTIVE,
                'is_public': False,
                'start_date': today,
            },
        )

        dataset, _ = Dataset.objects.get_or_create(
            dataset_id='DS-SYNTH-ECG-000',
            defaults={
                'name': 'Synthetic Multi-Lead Signal Fixture (Non-Clinical)',
                'source': 'Internal synthetic waveform generator',
                'modality': 'Synthetic 12-lead ECG (Test Fixture)',
                'record_count': 1000,
                'size_description': '1,000 synthetic waveforms / 24 MB',
                'license_terms': 'Internal Multition Test Asset',
                'permission_status': 'Approved for local development & CI testing only',
                'access_class': Dataset.AccessClass.PUBLIC_BENCHMARK,
                'storage_reference': 'local://synthetic/ecg_fixture_v1',
                'deidentified_confirmed': True,
                'irb_ethics_verified': True,
                'dua_signed': True,
                'patient_split_enforced': True,
                'subgroup_representation_documented': True,
                'bias_risks_notes': 'Synthetic fixture only; real clinical cohort validation required prior to any medical claim.',
                'data_owner': research_user,
                'quality_notes': 'Synthetic data strictly for verifying pipeline mechanics; zero clinical validity.',
            },
        )

        exp, _ = ExperimentRun.objects.get_or_create(
            run_id='EXP-SYNTH-2026-001',
            defaults={
                'study': study,
                'dataset': dataset,
                'dataset_version': 'v1.0-synth',
                'code_commit': '0000000-local-bootstrap',
                'random_seed': 42,
                'split_strategy': 'Subject-level 70/15/15 stratified split',
                'environment_spec': 'Python 3.12 / Synthetic Fixture',
                'configuration': {'model': 'baseline_linear', 'seed': 42, 'batch_size': 32},
                'metrics': {'note': 'synthetic pipeline test only', 'roc_auc': 0.0, 'sensitivity': 0.0, 'specificity': 0.0},
                'status': ExperimentRun.Status.COMPLETED,
                'created_by': research_user,
            },
        )

        model_ver, _ = ModelVersion.objects.get_or_create(
            model_id='cardioai-pipeline-check',
            version='0.0.1-synth',
            defaults={
                'product_line': 'Multition CardioAI',
                'architecture': 'Pipeline Verification Stub (Non-Clinical)',
                'training_run': exp,
                'artifact_reference': 'local://artifacts/pipeline_stub_v001.bin',
                'artifact_checksum': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
                'intended_use': 'Verifies end-to-end Model Registry and Model Card documentation workflow.',
                'prohibited_use': 'Strictly non-clinical synthetic stub. Prohibited for any real patient or clinical use.',
                'known_limitations': 'Trained on synthetic verification data only; not a real diagnostic or analytical model.',
                'owner': research_user,
                'release_state': ModelVersion.ReleaseState.DRAFT,
            },
        )

        EvaluationReport.objects.get_or_create(
            model_version=model_ver,
            test_protocol='Synthetic Pipeline Smoke Test (Non-Clinical)',
            defaults={
                'cohort_description': '150 synthetic test waveforms (zero real patient data).',
                'roc_auc': Decimal('0.5000'),
                'pr_auc': Decimal('0.5000'),
                'sensitivity': Decimal('0.5000'),
                'specificity': Decimal('0.5000'),
                'f1_score': Decimal('0.5000'),
                'brier_score': Decimal('0.2500'),
                'ece_calibration': Decimal('0.0500'),
                'subgroup_audit_passed': True,
                'calibration_notes': 'Synthetic baseline placeholder verifying structured evaluation schema.',
                'confidence_intervals': 'Synthetic smoke test only, not a clinical confidence interval.',
                'subgroup_results': 'Synthetic strata checked for schema completeness only.',
                'failure_analysis': 'Expected random baseline on synthetic test fixture.',
                'limitations': 'Strictly non-clinical verification fixture; zero diagnostic validity.',
            },
        )

        # Phase 4 Demo External Clinical Validation Partner (strictly isolated)
        partner_user, p_created = User.objects.get_or_create(
            email='partner@demo-hospital.org',
            defaults={
                'full_name': 'Dr. Demo External Reviewer',
                'is_staff': False,
                'is_superuser': False,
                'is_active': True,
                'mfa_enabled': False,
            },
        )
        if p_created:
            partner_user.set_password(password)
            partner_user.save()

        UserRoleAssignment.objects.get_or_create(
            user=partner_user,
            role=roles['clinical-validation-partner'],
            revoked_at__isnull=True,
            defaults={'scope': 'STD-CARDIO-000-SYNTH', 'assigned_by': admin_user},
        )

        partner_org, _ = PartnerOrganization.objects.get_or_create(
            name='Demo Clinical Validation Unit (Synthetic)',
            defaults={
                'institution_type': PartnerOrganization.InstitutionType.HOSPITAL,
                'country': 'Kenya',
                'dua_reference': 'DUA-DEMO-2026-00',
                'ethics_reference': 'IRB-DEMO-SYNTH',
                'is_active': True,
            },
        )

        PartnerStudyAccess.objects.get_or_create(
            partner_user=partner_user,
            study=study,
            defaults={
                'organization': partner_org,
                'access_role': PartnerStudyAccess.AccessRole.REVIEWER,
                'nda_confirmed': True,
                'is_active': True,
                'granted_by': admin_user,
            },
        )

        # Synthetic demo operational records (WS-07, WS-08, WS-10)
        meeting, meeting_created = Meeting.objects.get_or_create(
            title='Founder Kick-Off & Architecture Review (Demo)',
            defaults={
                'cadence': Meeting.Cadence.MONTHLY,
                'scheduled_for': timezone.now(),
                'chair': admin_user,
                'project': project,
                'agenda': '1. Confirm public claim boundaries\n2. Review Workspace RBAC and audit logging\n3. Plan first research study dataset pathway',
                'notes': 'All four proposed products remain clearly labeled Concept / Research Direction until validated.',
            },
        )
        if meeting_created:
            meeting.participants.add(admin_user, research_user)
            Decision.objects.create(
                meeting=meeting,
                title='Enforce Evidence-Before-Claims policy across public site and API',
                rationale='Prevents unverified clinical claims and ensures transparency with clinicians and regulators.',
                owner=admin_user,
                status=Decision.Status.APPROVED,
            )
            ActionItem.objects.create(
                meeting=meeting,
                description='Complete Section 19 founder checklist before production deployment',
                owner=admin_user,
                due_date=today + timedelta(days=10),
            )

        demo_role, _ = CareerRole.objects.get_or_create(
            slug='clinical-ai-research-intern-demo',
            defaults={
                'title': 'Clinical AI Research Intern (Draft, Not Open)',
                'department': 'AI & Biomedical Research',
                'location': 'Nairobi, Kenya (Hybrid)',
                'employment_type': 'Internship',
                'summary': 'Internal draft template for testing the Workspace recruitment pipeline (kept closed on public site).',
                'responsibilities': 'Assist with reproducible experiment logging, dataset provenance checks, and evaluation reporting.',
                'requirements': 'Background in biomedical engineering, computer science, or health data science.',
                'is_open': False,
            },
        )

        Applicant.objects.get_or_create(
            email='demo.candidate@example.org',
            defaults={
                'role': demo_role,
                'full_name': 'Demo Candidate (Synthetic Record)',
                'stage': Applicant.Stage.SCREENING,
                'evaluation_notes': 'Synthetic recruitment pipeline record for local development testing only.',
                'retention_until': today + timedelta(days=180),
            },
        )

        ExpenseRecord.objects.get_or_create(
            title='Local Staging Cloud & Domain Provisioning (Synthetic Demo)',
            defaults={
                'category': budget_categories['FIN-CLOUD'],
                'project': project,
                'vendor': 'Demo Cloud Infrastructure',
                'amount': Decimal('15000.00'),
                'currency': 'KES',
                'incurred_date': today,
                'status': ExpenseRecord.Status.SUBMITTED,
                'submitted_by': admin_user,
                'notes': 'Synthetic expense record for verifying approval and audit workflows.',
            },
        )

        Notification.objects.get_or_create(
            recipient=admin_user,
            title='Multition Research Institute Platform (M1-M14) Ready',
            defaults={
                'category': Notification.Category.SYSTEM,
                'body': 'LIMS/ELN, Pipelines, Lineage Visuals, Grounded Assistant, Peer Review Desk, Approved Papers Library & Paystack USD Ledger are active.',
                'link_url': '/workspace/research/',
            },
        )

        from research.seed_institute import seed_research_institute_demo
        from deployments.seed_deployments import seed_deployments_demo

        seed_research_institute_demo(admin_user, research_user, study, dataset, exp, model_ver)
        seed_deployments_demo()

        self.stdout.write(
            self.style.SUCCESS(
                'Seeded local demo data (including Research Institute M1-M14 & Clinical AI Licensing/OEMs)! Login at /workspace/login/ with '
                'admin@multitionhealth.com, research@multitionhealth.com, or partner@demo-hospital.org.'
            )
        )
        if generated and (created or r_created or p_created):
            self.stdout.write(self.style.WARNING(f'Password for the demo users created now: {password} (shown only once)'))
