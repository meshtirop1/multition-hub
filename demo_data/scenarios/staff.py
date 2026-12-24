"""
Staff workspace: one account per RBAC role, plus projects, tasks, documents, meetings, expenses,
inquiries and recruitment records spread across every status the workspace pages filter on.
"""

from __future__ import annotations

import hashlib
from datetime import timedelta
from decimal import Decimal

from django.core.files.base import ContentFile
from django.utils import timezone

from demo_data.accounts import DemoAccount

STAFF_ACCOUNTS = [
    DemoAccount(
        "superadmin",
        "platform.admin",
        "Nadia Wekesa",
        "Workspace",
        "Super administrator",
        user_fields={"is_staff": True},
        group_roles=("publishing-administrator",),
    ),
    DemoAccount(
        "ceo", "ceo", "Dr. Paul Odhiambo", "Workspace", "CEO / managing director"
    ),
    DemoAccount("cto", "cto", "Irene Chepkoech", "Workspace", "CTO"),
    DemoAccount(
        "medical_director",
        "medical.director",
        "Dr. Lilian Akinyi",
        "Workspace",
        "Medical director",
    ),
    DemoAccount(
        "research_lead",
        "research.lead",
        "Dr. Victor Omondi",
        "Workspace",
        "Research lead",
    ),
    DemoAccount(
        "ai_engineer",
        "ai.engineer",
        "Kevin Njoroge",
        "Workspace",
        "AI engineer / data scientist",
    ),
    DemoAccount(
        "operations",
        "operations",
        "Sharon Atieno",
        "Workspace",
        "Operations and administration",
    ),
    DemoAccount("finance", "finance", "George Kariuki", "Workspace", "Finance officer"),
    DemoAccount(
        "staff_intern",
        "staff.intern",
        "Brenda Nekesa",
        "Workspace",
        "Employee / intern",
    ),
    DemoAccount(
        "partner",
        "partner.reviewer",
        "Dr. Hassan Mohamed",
        "Partner portal",
        "Clinical validation partner",
    ),
]

ROLE_FOR_KEY = {
    "superadmin": ("super-administrator", "organization"),
    "ceo": ("ceo-managing-director", "organization"),
    "cto": ("cto", "ENG"),
    "medical_director": ("medical-director", "CLIN"),
    "research_lead": ("research-lead", "RES"),
    "ai_engineer": ("ai-engineer-data-scientist", "RES"),
    "operations": ("operations-administration", "OPS"),
    "finance": ("finance-officer", "EXEC"),
    "staff_intern": ("employee-intern", "ENG"),
    "partner": ("clinical-validation-partner", "partner"),
}

EMPLOYEES = {
    # key: (employee number, department, title, status)
    "superadmin": ("MHT-D01", "ENG", "Platform Administrator", "active"),
    "ceo": ("MHT-D02", "EXEC", "Chief Executive Officer", "active"),
    "cto": ("MHT-D03", "ENG", "Chief Technology Officer", "active"),
    "medical_director": ("MHT-D04", "CLIN", "Medical Director", "active"),
    "research_lead": ("MHT-D05", "RES", "Head of Clinical AI Research", "active"),
    "ai_engineer": ("MHT-D06", "RES", "Machine Learning Engineer", "active"),
    "operations": ("MHT-D07", "OPS", "Operations Manager", "on_leave"),
    "finance": ("MHT-D08", "EXEC", "Finance Officer", "active"),
    "staff_intern": ("MHT-D09", "ENG", "Software Engineering Intern", "onboarding"),
}


def seed(ctx):
    from accounts.models import Role, UserRoleAssignment
    from website.models import CareerRole, Inquiry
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
        Project,
        ProjectMember,
        Task,
        TaskComment,
        notify_user,
    )

    u = ctx.users
    now = timezone.now()
    today = timezone.localdate()
    depts = {d.code: d for d in Department.objects.all()}

    # Roles and the employee directory.
    for key, (slug, scope) in ROLE_FOR_KEY.items():
        role = Role.objects.get(slug=slug)
        if not UserRoleAssignment.objects.filter(
            user=u[key], role=role, revoked_at__isnull=True
        ).exists():
            UserRoleAssignment.objects.create(
                user=u[key], role=role, scope=scope, assigned_by=u["superadmin"]
            )
    # A revoked assignment shows role history in the directory.
    former = Role.objects.get(slug="research-lead")
    if not UserRoleAssignment.objects.filter(
        user=u["ai_engineer"], role=former
    ).exists():
        UserRoleAssignment.objects.create(
            user=u["ai_engineer"],
            role=former,
            scope="RES",
            assigned_by=u["superadmin"],
            revoked_at=now - timedelta(days=40),
        )
    for key, (number, dept, title, status) in EMPLOYEES.items():
        Employee.objects.update_or_create(
            user=u[key],
            defaults={
                "employee_number": number,
                "full_name": u[key].full_name,
                "department": depts.get(dept),
                "title": title,
                "employment_status": status,
                "location": "Nairobi, Kenya",
                "onboarding_completed": status != "onboarding",
            },
        )
    ceo_employee = Employee.objects.get(user=u["ceo"])
    Employee.objects.filter(
        user__in=[u[k] for k in EMPLOYEES if k not in {"ceo", "superadmin"}],
        manager__isnull=True,
    ).update(manager=ceo_employee)
    for code, key in (
        ("EXEC", "ceo"),
        ("ENG", "cto"),
        ("RES", "research_lead"),
        ("CLIN", "medical_director"),
        ("OPS", "operations"),
    ):
        if code in depts and depts[code].manager_id is None:
            depts[code].manager = u[key]
            depts[code].save(update_fields=["manager"])
    ctx.log("workspace roles and directory")

    # Projects in every status, each with members, milestones and tasks across the board.
    projects = [
        (
            "DEMO-ECG-PILOT",
            "CardioAI ward pilot readiness",
            "active",
            "critical",
            "research_lead",
            "RES",
        ),
        (
            "DEMO-CGM-VALID",
            "MetabolicAI external validation",
            "approved",
            "high",
            "medical_director",
            "CLIN",
        ),
        (
            "DEMO-SEC-HARDEN",
            "Platform security hardening",
            "active",
            "high",
            "cto",
            "ENG",
        ),
        (
            "DEMO-BRAND",
            "Brand and website refresh",
            "completed",
            "medium",
            "operations",
            "OPS",
        ),
        (
            "DEMO-CXR-EXPLORE",
            "Chest X-ray triage feasibility",
            "proposed",
            "low",
            "ai_engineer",
            "RES",
        ),
        (
            "DEMO-FIN-SYSTEM",
            "Finance system migration",
            "on_hold",
            "medium",
            "finance",
            "EXEC",
        ),
        (
            "DEMO-WEARABLE",
            "Wearable ECG patch partnership",
            "cancelled",
            "low",
            "ceo",
            "EXEC",
        ),
    ]
    task_plan = [
        ("Draft data management plan", "done", "high"),
        ("Run subgroup performance audit", "in_review", "urgent"),
        ("Integrate ward HL7 feed", "in_progress", "high"),
        ("Collect site ethics approvals", "blocked", "urgent"),
        ("Write clinician training guide", "todo", "medium"),
        ("Archive superseded protocol", "todo", "low"),
    ]
    for code, name, status, priority, owner_key, dept in projects:
        project, created = Project.objects.get_or_create(
            code=code,
            defaults={
                "name": name,
                "owner": u[owner_key],
                "sponsor": u["ceo"],
                "department": depts.get(dept),
                "status": status,
                "priority": priority,
                "objective": f"{name}: deliver a documented, reviewable outcome with clear clinical and operational owners.",
                "start_date": today - timedelta(days=60),
                "target_end_date": today + timedelta(days=90),
            },
        )
        if not created:
            continue
        for member_key, scope in (
            (owner_key, "lead"),
            ("ai_engineer", "contributor"),
            ("staff_intern", "viewer"),
        ):
            ProjectMember.objects.get_or_create(
                project=project, user=u[member_key], defaults={"access_scope": scope}
            )
        ms_done = Milestone.objects.create(
            project=project,
            title="Scope and protocol signed off",
            target_date=today - timedelta(days=20),
            status="completed",
            completed_at=now - timedelta(days=21),
        )
        Milestone.objects.create(
            project=project,
            title="Validation evidence pack",
            target_date=today + timedelta(days=30),
            status="in_progress",
        )
        Milestone.objects.create(
            project=project,
            title="Go-live review",
            target_date=today - timedelta(days=2),
            status="delayed",
        )
        if status in {"active", "approved"}:
            for i, (title, t_status, t_priority) in enumerate(task_plan):
                task = Task.objects.create(
                    project=project,
                    milestone=ms_done if t_status == "done" else None,
                    title=title,
                    status=t_status,
                    priority=t_priority,
                    assignee=u[("ai_engineer", "staff_intern", owner_key)[i % 3]],
                    creator=u[owner_key],
                    due_date=today + timedelta(days=(i * 4) - 6),
                    description=f"{title} for {name}.",
                )
                if t_status in {"blocked", "in_review"}:
                    TaskComment.objects.create(
                        task=task,
                        author=u[owner_key],
                        body="Flagged at the weekly review; please update before Friday.",
                    )
                    TaskComment.objects.create(
                        task=task,
                        author=u["ai_engineer"],
                        body="Waiting on the site coordinator; will update tomorrow.",
                    )
    ctx.log("projects, milestones and tasks")

    # Documents in every status and classification, with real files so checksums and downloads work.
    documents = [
        (
            "Clinical AI Validation Protocol v2",
            "confidential",
            "approved",
            "research_lead",
            "Clinical Governance",
        ),
        (
            "Information Security Policy",
            "internal",
            "approved",
            "cto",
            "Policy & Governance",
        ),
        (
            "Ward Pilot Data Sharing Agreement",
            "restricted",
            "in_review",
            "medical_director",
            "Legal & Contracts",
        ),
        ("Board Pack Q4 2026", "regulated", "draft", "ceo", "Board & Strategy"),
        ("Brand Guidelines 2025", "public", "archived", "operations", "Brand"),
    ]
    for title, classification, status, owner_key, category in documents:
        doc, created = Document.objects.get_or_create(
            title=title,
            defaults={
                "classification": classification,
                "status": status,
                "owner": u[owner_key],
                "category": category,
                "description": f"{title} maintained by {u[owner_key].full_name}.",
            },
        )
        if not created:
            continue
        for number in (1, 2) if status in {"approved", "archived"} else (1,):
            body = f"{title}\nVersion {number}\nMultition Health Tech demo document.\n".encode()
            version = DocumentVersion(
                document=doc,
                version_number=number,
                change_notes=f"Version {number}",
                uploaded_by=u[owner_key],
            )
            version.file.save(
                f"{title.lower().replace(' ', '-')}-v{number}.txt",
                ContentFile(body),
                save=False,
            )
            if not version.sha256_checksum:
                version.sha256_checksum = hashlib.sha256(body).hexdigest()
            if status in {"approved", "archived"} and number == 2:
                version.approved_by = u["ceo"]
                version.approved_at = now - timedelta(days=5)
            version.save()
    ctx.log("controlled documents")

    # Meetings with decisions and action items (open, done, overdue).
    meeting, created = Meeting.objects.get_or_create(
        title="CardioAI pilot steering committee",
        defaults={
            "chair": u["medical_director"],
            "cadence": "biweekly",
            "scheduled_for": now - timedelta(days=3),
            "agenda": "Pilot readiness, subgroup audit, site ethics.",
            "notes": "Pilot remains on track pending ethics approval at site 2.",
        },
    )
    if created:
        meeting.participants.add(u["research_lead"], u["ai_engineer"], u["ceo"])
        Decision.objects.create(
            meeting=meeting,
            title="Proceed to silent-mode pilot at site 1",
            status="approved",
        )
        Decision.objects.create(
            meeting=meeting, title="Add paediatric cohort", status="proposed"
        )
        Decision.objects.create(
            meeting=meeting, title="Use vendor B for ECG gateways", status="superseded"
        )
        ActionItem.objects.create(
            meeting=meeting,
            description="Share subgroup audit with ethics board",
            owner=u["research_lead"],
            due_date=today + timedelta(days=5),
        )
        ActionItem.objects.create(
            meeting=meeting,
            description="Confirm gateway procurement",
            owner=u["operations"],
            due_date=today - timedelta(days=4),
        )
        ActionItem.objects.create(
            meeting=meeting,
            description="Circulate minutes",
            owner=u["staff_intern"],
            due_date=today - timedelta(days=2),
            is_completed=True,
            completed_at=now - timedelta(days=2),
        )
    Meeting.objects.get_or_create(
        title="Quarterly board meeting",
        defaults={
            "chair": u["ceo"],
            "cadence": "quarterly",
            "scheduled_for": now + timedelta(days=12),
            "agenda": "Budget, hiring, pilots.",
        },
    )

    # Expenses in every status, approved by someone allowed to approve.
    for i, (title, amount, status, cat) in enumerate(
        [
            ("GPU compute for model retraining", "84000.00", "submitted", "GPU"),
            ("Ethics board submission fees", "25000.00", "approved", "CLIN"),
            (
                "Conference travel (rejected: outside policy)",
                "120000.00",
                "rejected",
                "COMM",
            ),
            ("Annual cloud hosting", "310000.00", "paid", "CLOUD"),
            ("Penetration test", "150000.00", "approved", "SEC"),
        ]
    ):
        category = (
            BudgetCategory.objects.filter(code=cat).first()
            or BudgetCategory.objects.first()
        )
        if ExpenseRecord.objects.filter(title=title).exists():
            continue
        decided = status != "submitted"
        ExpenseRecord.objects.create(
            category=category,
            title=title,
            amount=Decimal(amount),
            status=status,
            submitted_by=u[
                ("research_lead", "medical_director", "ceo", "cto", "cto")[i]
            ],
            approved_by=u["finance"] if decided else None,
            approved_at=now - timedelta(days=i + 1) if decided else None,
            vendor=(
                "Lambda Cloud",
                "KNH-UoN ERC",
                "Travel desk",
                "AWS",
                "Secure Africa Ltd",
            )[i],
        )
    for code, planned in (
        ("GPU", "1200000"),
        ("CLOUD", "900000"),
        ("CLIN", "400000"),
        ("SEC", "600000"),
        ("COMM", "250000"),
    ):
        BudgetCategory.objects.filter(code=code, planned_annual_amount=0).update(
            planned_annual_amount=Decimal(planned)
        )
    ctx.log("meetings and expenses")

    # Public inquiries in every status and type; careers and applicants at every stage.
    for name, kind, status, subject in [
        (
            "Dr. Ann Mutiso",
            "pilot",
            "new",
            "CardioAI pilot at a county referral hospital",
        ),
        (
            "Oluwaseun Adeyemi",
            "partnership",
            "triaged",
            "Distribution partnership for West Africa",
        ),
        (
            "Prof. Mary Nduta",
            "research",
            "responded",
            "Joint grant application on glucose variability",
        ),
        ("Peter Langat", "careers", "archived", "Open applications for data engineers"),
        ("Jane Wairimu", "privacy", "new", "Request a copy of my data"),
        ("Ali Hassan", "general", "triaged", "Media interview request"),
    ]:
        Inquiry.objects.get_or_create(
            email=f"{name.split()[-1].lower()}@example.org",
            subject=subject,
            defaults={
                "full_name": name,
                "inquiry_type": kind,
                "status": status,
                "consent_given": True,
                "message": f"{subject}. Please get in touch to discuss next steps.",
                "organization": "Example Organisation",
            },
        )
    role, _ = CareerRole.objects.get_or_create(
        slug="senior-ml-engineer-clinical-ai",
        defaults={
            "title": "Senior ML Engineer, Clinical AI",
            "department": "Engineering",
            "employment_type": "full_time",
            "summary": "Own model validation pipelines for regulated clinical AI products.",
            "responsibilities": "Build evaluation pipelines; lead subgroup audits; mentor engineers.",
            "requirements": "Five years of ML engineering; experience with medical data and reproducible research.",
        },
    )
    for name, stage in [
        ("Caroline Waweru", "applied"),
        ("Ibrahim Noor", "screening"),
        ("Esther Chelimo", "interview"),
        ("Martin Ochieng", "final_review"),
        ("Diana Mwende", "offer"),
        ("Felix Barasa", "hired"),
        ("Gloria Njeri", "archived"),
    ]:
        Applicant.objects.get_or_create(
            email=f"{name.split()[0].lower()}.{name.split()[-1].lower()}@example.org",
            defaults={
                "full_name": name,
                "role": role,
                "stage": stage,
                "retention_until": today + timedelta(days=365),
                "evaluation_notes": f"{stage.replace('_', ' ').title()} stage notes.",
            },
        )
    Announcement.objects.get_or_create(
        title="Silent-mode pilot starts at site 1",
        defaults={
            "body": "The CardioAI silent-mode pilot begins on Monday. Clinical staff will not see model output during this phase.",
            "author": u["medical_director"],
            "is_pinned": True,
        },
    )
    for key, title, category in [
        ("finance", "Expense awaiting your approval", "finance"),
        ("research_lead", "Task moved to review", "task"),
        ("cto", "Document needs approval", "approval"),
        ("operations", "New pilot inquiry", "recruitment"),
    ]:
        if not u[key].notifications.filter(title=title).exists():
            notify_user(
                u[key],
                title=title,
                body=f"{title}. Open the workspace to act on it.",
                category=category,
            )
    ctx.record(
        "Workspace",
        "7 projects (every status), tasks across the board, 5 documents, meetings, 5 expenses, 6 inquiries, 7 applicants",
    )
