import hashlib
import uuid

from django.conf import settings
from django.db import models
from django.urls import reverse
from django.utils import timezone

from divisions.visibility import DivisionRecordQuerySet


class DepartmentQuerySet(DivisionRecordQuerySet):
    def public(self):
        return self.in_public_division()


class Department(models.Model):
    division = models.ForeignKey(
        'divisions.Division',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='departments',
        help_text='Leave empty for a department that serves the whole Multition group.',
    )
    name = models.CharField(max_length=120, unique=True)
    code = models.CharField(max_length=24, unique=True)
    manager = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='managed_departments',
    )
    description = models.TextField(blank=True)
    cost_center = models.CharField(max_length=40, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = DepartmentQuerySet.as_manager()

    class Meta:
        ordering = ['name']

    def __str__(self):
        return f'{self.name} ({self.code})'


class Employee(models.Model):
    class EmploymentStatus(models.TextChoices):
        ACTIVE = 'active', 'Active'
        ONBOARDING = 'onboarding', 'Onboarding'
        LEAVE = 'on_leave', 'On Leave'
        CONTRACTOR = 'contractor', 'Contractor / Adviser'
        OFFBOARDED = 'offboarded', 'Offboarded'

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='employee_profile',
    )
    employee_number = models.CharField(max_length=32, unique=True)
    full_name = models.CharField(max_length=150)
    department = models.ForeignKey(
        Department,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='employees',
    )
    title = models.CharField(max_length=120)
    manager = models.ForeignKey(
        'self',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='direct_reports',
    )
    employment_status = models.CharField(
        max_length=24,
        choices=EmploymentStatus.choices,
        default=EmploymentStatus.ONBOARDING,
    )
    skills = models.CharField(max_length=255, blank=True, help_text='Comma-separated skills or domains.')
    phone = models.CharField(max_length=40, blank=True)
    location = models.CharField(max_length=120, blank=True)
    start_date = models.DateField(default=timezone.localdate)
    end_date = models.DateField(null=True, blank=True)
    onboarding_completed = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['full_name']

    def __str__(self):
        return f'{self.full_name} ({self.employee_number})'


class ProjectQuerySet(models.QuerySet):
    def visible_to(self, user):
        """The one rule for lists, single pages and the API."""
        if user.has_workspace_permission('can_manage_projects'):
            return self
        return self.filter(
            models.Q(owner=user) | models.Q(sponsor=user)
            | models.Q(pk__in=ProjectMember.objects.filter(user=user).values('project'))
        )


class Project(models.Model):
    class Status(models.TextChoices):
        PROPOSED = 'proposed', 'Proposed'
        APPROVED = 'approved', 'Approved'
        ACTIVE = 'active', 'Active'
        ON_HOLD = 'on_hold', 'On Hold'
        COMPLETED = 'completed', 'Completed'
        CANCELLED = 'cancelled', 'Cancelled'

    class Priority(models.TextChoices):
        LOW = 'low', 'Low'
        MEDIUM = 'medium', 'Medium'
        HIGH = 'high', 'High'
        CRITICAL = 'critical', 'Critical'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    code = models.CharField(max_length=24, unique=True)
    name = models.CharField(max_length=160)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='owned_projects',
    )
    sponsor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='sponsored_projects',
    )
    department = models.ForeignKey(
        Department,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='projects',
    )
    objective = models.TextField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PROPOSED)
    priority = models.CharField(max_length=16, choices=Priority.choices, default=Priority.MEDIUM)
    start_date = models.DateField(null=True, blank=True)
    target_end_date = models.DateField(null=True, blank=True)
    budget_reference = models.CharField(max_length=80, blank=True)
    risks_summary = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = ProjectQuerySet.as_manager()

    class Meta:
        ordering = ['-updated_at']

    def __str__(self):
        return f'{self.code} - {self.name}'

    def get_absolute_url(self):
        return reverse('workspace:project_detail', kwargs={'pk': self.pk})

    def can_user_view(self, user) -> bool:
        return Project.objects.visible_to(user).filter(pk=self.pk).exists()

    def can_user_manage(self, user) -> bool:
        """Who sets the plan and the team: the owner, the sponsor, a project lead or a project manager."""
        if user.is_superuser or user.has_workspace_permission('can_manage_projects'):
            return True
        if user.id in (self.owner_id, self.sponsor_id):
            return True
        return self.members.filter(user=user, access_scope=ProjectMember.AccessScope.LEAD).exists()

    def can_user_contribute(self, user) -> bool:
        """Who adds and moves tasks: everybody on the project except those who only look on."""
        if self.can_user_manage(user):
            return True
        return self.members.filter(user=user).exclude(access_scope=ProjectMember.AccessScope.VIEWER).exists()


class ProjectMember(models.Model):
    class AccessScope(models.TextChoices):
        VIEWER = 'viewer', 'Viewer'
        CONTRIBUTOR = 'contributor', 'Contributor'
        LEAD = 'lead', 'Project Lead'

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name='members')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='project_memberships')
    project_role = models.CharField(max_length=80, default='Team Member')
    access_scope = models.CharField(max_length=20, choices=AccessScope.choices, default=AccessScope.CONTRIBUTOR)
    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('project', 'user')
        ordering = ['project_role', 'user__full_name']

    def __str__(self):
        return f'{self.user} on {self.project.code} ({self.project_role})'


class Milestone(models.Model):
    class Status(models.TextChoices):
        PLANNED = 'planned', 'Planned'
        IN_PROGRESS = 'in_progress', 'In Progress'
        COMPLETED = 'completed', 'Completed'
        DELAYED = 'delayed', 'Delayed'

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name='milestones')
    title = models.CharField(max_length=160)
    description = models.TextField(blank=True)
    target_date = models.DateField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PLANNED)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['target_date']

    def __str__(self):
        return f'{self.project.code}: {self.title}'


class Task(models.Model):
    class Status(models.TextChoices):
        TODO = 'todo', 'To Do'
        IN_PROGRESS = 'in_progress', 'In Progress'
        IN_REVIEW = 'in_review', 'In Review'
        BLOCKED = 'blocked', 'Blocked'
        DONE = 'done', 'Done'

    class Priority(models.TextChoices):
        LOW = 'low', 'Low'
        MEDIUM = 'medium', 'Medium'
        HIGH = 'high', 'High'
        URGENT = 'urgent', 'Urgent'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name='tasks')
    milestone = models.ForeignKey(
        Milestone,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='tasks',
    )
    title = models.CharField(max_length=180)
    description = models.TextField(blank=True)
    assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='assigned_tasks',
    )
    creator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_tasks',
    )
    priority = models.CharField(max_length=16, choices=Priority.choices, default=Priority.MEDIUM)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.TODO)
    due_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['due_date', '-priority', '-updated_at']

    def __str__(self):
        return f'[{self.project.code}] {self.title}'

    def get_absolute_url(self):
        return reverse('workspace:task_detail', kwargs={'pk': self.pk})

    def can_user_edit(self, user) -> bool:
        return self.assignee_id == user.id or self.project.can_user_contribute(user)


class TaskComment(models.Model):
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name='comments')
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    body = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at']

    def __str__(self):
        return f'Comment on {self.task_id}'


class DocumentQuerySet(models.QuerySet):
    def visible_to(self, user):
        """The one rule for lists, single pages and the API."""
        kinds = Document.Classification
        hidden = models.Q(pk__in=[])
        if not user.has_workspace_permission('can_access_restricted_documents'):
            hidden |= models.Q(classification__in=[kinds.RESTRICTED, kinds.REGULATED])
        if not user.has_workspace_permission('can_manage_documents'):
            # A confidential document of a project is for the people of that project.
            hidden |= models.Q(classification=kinds.CONFIDENTIAL, project__isnull=False) & ~models.Q(
                project__in=Project.objects.visible_to(user)
            )
        return self.filter(models.Q(owner=user) | ~hidden)


class Document(models.Model):
    """Controlled internal document record with classification & retention (Section 10.1 & 10.3)."""

    class Classification(models.TextChoices):
        PUBLIC = 'public', 'Public'
        INTERNAL = 'internal', 'Internal'
        CONFIDENTIAL = 'confidential', 'Confidential'
        RESTRICTED = 'restricted', 'Restricted'
        REGULATED = 'regulated', 'Regulated / Sensitive'

    class Status(models.TextChoices):
        DRAFT = 'draft', 'Draft'
        IN_REVIEW = 'in_review', 'In Review'
        APPROVED = 'approved', 'Approved'
        ARCHIVED = 'archived', 'Archived'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    title = models.CharField(max_length=180)
    folder = models.CharField(max_length=120, default='General')
    category = models.CharField(max_length=80, default='Policy & Governance')
    description = models.TextField(blank=True)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='owned_documents',
    )
    project = models.ForeignKey(
        Project,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='documents',
    )
    classification = models.CharField(
        max_length=20,
        choices=Classification.choices,
        default=Classification.INTERNAL,
    )
    retention_months = models.PositiveSmallIntegerField(default=36)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = DocumentQuerySet.as_manager()

    class Meta:
        ordering = ['-updated_at']

    def __str__(self):
        return f'{self.title} [{self.get_classification_display()}]'

    def get_absolute_url(self):
        return reverse('workspace:document_detail', kwargs={'pk': self.pk})

    @property
    def latest_version(self):
        return self.versions.order_by('-version_number').first()

    def can_user_access(self, user) -> bool:
        return Document.objects.visible_to(user).filter(pk=self.pk).exists()


def document_upload_path(instance, filename):
    return f'workspace_documents/{instance.document_id}/v{instance.version_number}_{filename}'


class DocumentVersion(models.Model):
    document = models.ForeignKey(Document, on_delete=models.CASCADE, related_name='versions')
    version_number = models.PositiveIntegerField(default=1)
    file = models.FileField(upload_to=document_upload_path, blank=True, null=True)
    storage_reference = models.CharField(
        max_length=255,
        blank=True,
        help_text='Optional external object storage key or URI if stored outside local media.',
    )
    sha256_checksum = models.CharField(max_length=64, blank=True)
    change_notes = models.TextField(blank=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='uploaded_document_versions',
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='approved_document_versions',
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('document', 'version_number')
        ordering = ['-version_number']

    def __str__(self):
        return f'{self.document.title} v{self.version_number}'

    def save(self, *args, **kwargs):
        if self.file and not self.sha256_checksum:
            hasher = hashlib.sha256()
            for chunk in self.file.chunks():
                hasher.update(chunk)
            self.sha256_checksum = hasher.hexdigest()
        super().save(*args, **kwargs)


class Announcement(models.Model):
    title = models.CharField(max_length=160)
    body = models.TextField()
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    is_pinned = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-is_pinned', '-created_at']

    def __str__(self):
        return self.title


# =============================================================================
# Phase 2 & 3 Workspace Modules (Sections 6.1, 13.3, 16, 20.2)
# =============================================================================


class Notification(models.Model):
    """In-app workspace notification for assignments, approvals, and deadlines (WS-07)."""

    class Category(models.TextChoices):
        TASK = 'task', 'Task Assignment'
        APPROVAL = 'approval', 'Approval Update'
        MEETING = 'meeting', 'Meeting & Action Item'
        RECRUITMENT = 'recruitment', 'Recruitment'
        FINANCE = 'finance', 'Finance'
        SYSTEM = 'system', 'System'

    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='notifications',
    )
    category = models.CharField(max_length=24, choices=Category.choices, default=Category.SYSTEM)
    title = models.CharField(max_length=180)
    body = models.TextField(blank=True)
    link_url = models.CharField(max_length=255, blank=True)
    is_read = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['is_read', '-created_at']

    def __str__(self):
        return f'[{self.category}] {self.title} -> {self.recipient}'


def notify_user(recipient, *, title: str, body: str = '', category: str = Notification.Category.SYSTEM, link_url: str = ''):
    if recipient is None:
        return None
    return Notification.objects.create(
        recipient=recipient,
        category=category,
        title=title,
        body=body,
        link_url=link_url,
    )


class Meeting(models.Model):
    """Meeting agenda, notes, decisions and action items aligned with Section 13.3 cadence (WS-08)."""

    class Cadence(models.TextChoices):
        WEEKLY = 'weekly', 'Weekly Engineering & Research'
        BIWEEKLY = 'biweekly', 'Biweekly Product Review'
        MONTHLY = 'monthly', 'Monthly Leadership Review'
        QUARTERLY = 'quarterly', 'Quarterly Strategy & Portfolio'
        RELEASE = 'release', 'Per-Release Review'
        AD_HOC = 'ad_hoc', 'Ad-hoc / Working Session'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    title = models.CharField(max_length=180)
    cadence = models.CharField(max_length=20, choices=Cadence.choices, default=Cadence.WEEKLY)
    scheduled_for = models.DateTimeField(default=timezone.now)
    chair = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='chaired_meetings',
    )
    participants = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        blank=True,
        related_name='meetings_attended',
    )
    project = models.ForeignKey(
        Project,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='meetings',
    )
    agenda = models.TextField(blank=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-scheduled_for']

    def __str__(self):
        return f'{self.title} ({self.scheduled_for:%Y-%m-%d})'

    def get_absolute_url(self):
        return reverse('workspace:meeting_detail', kwargs={'pk': self.pk})


class Decision(models.Model):
    """Formal recorded governance or technical decision with owner and rationale."""

    class Status(models.TextChoices):
        PROPOSED = 'proposed', 'Proposed'
        APPROVED = 'approved', 'Approved'
        SUPERSEDED = 'superseded', 'Superseded'

    meeting = models.ForeignKey(Meeting, on_delete=models.CASCADE, related_name='decisions')
    title = models.CharField(max_length=200)
    rationale = models.TextField(blank=True)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='owned_decisions',
    )
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.APPROVED)
    decided_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-decided_at']

    def __str__(self):
        return self.title


class ActionItem(models.Model):
    """Follow-up action item emerging from a recorded meeting."""

    meeting = models.ForeignKey(Meeting, on_delete=models.CASCADE, related_name='action_items')
    description = models.CharField(max_length=240)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='meeting_action_items',
    )
    due_date = models.DateField(null=True, blank=True)
    is_completed = models.BooleanField(default=False)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['is_completed', 'due_date']

    def __str__(self):
        return self.description


class Applicant(models.Model):
    """Recruitment pipeline candidate record with retention controls (Section 6.1 & WS-10)."""

    class Stage(models.TextChoices):
        APPLIED = 'applied', 'Applied'
        SCREENING = 'screening', 'Initial Screening'
        INTERVIEW = 'interview', 'Technical / Clinical Interview'
        FINAL_REVIEW = 'final_review', 'Final Leadership Review'
        OFFER = 'offer', 'Offer Extended'
        HIRED = 'hired', 'Hired'
        ARCHIVED = 'archived', 'Archived / Not Selected'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    role = models.ForeignKey(
        'website.CareerRole',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='applicants',
    )
    full_name = models.CharField(max_length=150)
    email = models.EmailField()
    phone = models.CharField(max_length=40, blank=True)
    portfolio_url = models.URLField(blank=True)
    stage = models.CharField(max_length=24, choices=Stage.choices, default=Stage.APPLIED)
    evaluation_notes = models.TextField(blank=True)
    retention_until = models.DateField(
        null=True,
        blank=True,
        help_text='Data protection retention expiry date for applicant records.',
    )
    source_inquiry = models.ForeignKey(
        'website.Inquiry',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='applicant_records',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at']

    def __str__(self):
        return f'{self.full_name} ({self.get_stage_display()})'

    def get_absolute_url(self):
        return reverse('workspace:applicant_detail', kwargs={'pk': self.pk})


class BudgetCategory(models.Model):
    """Operating or project budget category aligned with Section 16 (WS-10)."""

    code = models.CharField(max_length=24, unique=True)
    name = models.CharField(max_length=120)
    fiscal_year = models.PositiveSmallIntegerField(default=2026)
    planned_annual_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    currency = models.CharField(max_length=8, default='KES')
    description = models.TextField(blank=True)

    class Meta:
        verbose_name_plural = 'Budget categories'
        ordering = ['code']

    def __str__(self):
        return f'{self.code} - {self.name} ({self.fiscal_year})'

    @property
    def approved_spend(self):
        total = self.expenses.filter(
            status__in=[ExpenseRecord.Status.APPROVED, ExpenseRecord.Status.PAID]
        ).aggregate(total=models.Sum('amount'))['total']
        return total or 0

    @property
    def utilization_percent(self):
        if not self.planned_annual_amount or self.planned_annual_amount <= 0:
            return 0
        return min(100, round((float(self.approved_spend) / float(self.planned_annual_amount)) * 100, 1))


class ExpenseRecord(models.Model):
    """Restricted company expense record with approval workflow (Section 6.1 & 16)."""

    class Status(models.TextChoices):
        SUBMITTED = 'submitted', 'Submitted'
        APPROVED = 'approved', 'Approved'
        REJECTED = 'rejected', 'Rejected'
        PAID = 'paid', 'Paid'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    category = models.ForeignKey(BudgetCategory, on_delete=models.PROTECT, related_name='expenses')
    project = models.ForeignKey(
        Project,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='expenses',
    )
    title = models.CharField(max_length=180)
    vendor = models.CharField(max_length=140, blank=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=8, default='KES')
    incurred_date = models.DateField(default=timezone.localdate)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.SUBMITTED)
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='submitted_expenses',
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='approved_expenses',
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-incurred_date', '-created_at']

    def __str__(self):
        return f'{self.title} ({self.currency} {self.amount})'

    def needs_someone_else(self, person) -> bool:
        """Whether this person sent the expense, so that somebody else has to approve it. Superusers are no exception."""
        from payments.fee_rules import same_person

        return same_person(self.submitted_by, person)

    @property
    def second_person_approved(self) -> bool:
        return self.approved_by is not None and not self.needs_someone_else(self.approved_by)

