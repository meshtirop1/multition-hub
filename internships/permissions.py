"""Backend role-based access control (RBAC) helpers for the Internship Management System (IMS)."""

from __future__ import annotations

from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Q

from internships.models import (
    InternProject,
    InternshipApplication,
    InternshipEnrollment,
    InternshipOpportunity,
    InternshipProfile,
    InternTask,
    WorkSubmission,
)


def hidden_audit_events(person) -> Q:
    """Events of applications that wait for their fee. Only finance knows about those."""
    if person.has_workspace_permission('can_access_finance'):
        return Q(pk__in=[])
    waiting = InternshipApplication.objects.exclude(
        pk__in=InternshipApplication.objects.received().order_by().values('pk')
    )
    numbers = list(waiting.order_by().values_list('application_number', flat=True))
    if not numbers:
        return Q(pk__in=[])
    targets = [f'internship_application:{number}' for number in numbers]
    return (Q(action__startswith='internships.') | Q(action__startswith='payments.')) & (
        Q(resource_id__in=numbers) | Q(metadata__record__in=numbers) | Q(metadata__target__in=targets)
    )


def get_or_create_ims_profile(user) -> InternshipProfile:
    profile, _ = InternshipProfile.objects.get_or_create(user=user)
    return profile


def is_ims_admin_or_director(user) -> bool:
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser or user.is_staff or user.has_workspace_permission('can_manage_users'):
        return True
    profile = getattr(user, 'internship_profile', None)
    return bool(profile and profile.is_director)


def is_ims_coordinator(user) -> bool:
    if is_ims_admin_or_director(user):
        return True
    if not user or not user.is_authenticated:
        return False
    profile = getattr(user, 'internship_profile', None)
    return bool(profile and profile.is_coordinator)


def is_ims_recruitment_officer(user) -> bool:
    if is_ims_coordinator(user):
        return True
    if not user or not user.is_authenticated:
        return False
    profile = getattr(user, 'internship_profile', None)
    return bool(profile and profile.is_recruitment_officer)


def is_ims_supervisor(user) -> bool:
    if is_ims_coordinator(user):
        return True
    if not user or not user.is_authenticated:
        return False
    profile = getattr(user, 'internship_profile', None)
    if profile and profile.is_supervisor:
        return True
    return InternshipEnrollment.objects.filter(supervisor=user).exists() or InternProject.objects.filter(supervisor=user).exists()


def is_ims_mentor(user) -> bool:
    if not user or not user.is_authenticated:
        return False
    profile = getattr(user, 'internship_profile', None)
    if profile and profile.is_mentor:
        return True
    return InternshipEnrollment.objects.filter(mentor=user).exists() or InternProject.objects.filter(mentor=user).exists()


def is_ims_supervisor_or_mentor(user) -> bool:
    return is_ims_supervisor(user) or is_ims_mentor(user)


def can_open_opportunity(user, opportunity: InternshipOpportunity) -> bool:
    """
    Whether a direct link to a position works. A position of a division that is not public stays open to the
    people it already concerns: its recruiters and supervisor, and those who applied or were accepted.
    """
    if is_ims_recruitment_officer(user):
        return True
    if opportunity.status in (InternshipOpportunity.Status.DRAFT, InternshipOpportunity.Status.ARCHIVED):
        return False
    if opportunity.is_in_public_division and opportunity.status != InternshipOpportunity.Status.CANCELLED:
        return True
    if not user or not user.is_authenticated:
        return False
    return (
        user.pk in (opportunity.assigned_recruitment_officer_id, opportunity.default_supervisor_id)
        or opportunity.applications.filter(applicant=user).exists()
        or opportunity.enrollments.filter(intern=user).exists()
    )


def can_view_application(user, application: InternshipApplication) -> bool:
    if not user or not user.is_authenticated:
        return False
    if application.applicant_id == user.pk:
        return True
    if not application.is_received:
        return False
    if is_ims_recruitment_officer(user):
        return True
    if application.opportunity.assigned_recruitment_officer_id == user.pk:
        return True
    if application.interviews.filter(panel_members=user).exists():
        return True
    return False


def can_manage_enrollment_as_supervisor(user, enrollment: InternshipEnrollment) -> bool:
    if not user or not user.is_authenticated:
        return False
    if is_ims_coordinator(user):
        return True
    return enrollment.supervisor_id == user.pk


def can_view_enrollment(user, enrollment: InternshipEnrollment) -> bool:
    if not user or not user.is_authenticated:
        return False
    if enrollment.intern_id == user.pk:
        return True
    if is_ims_coordinator(user):
        return True
    if enrollment.supervisor_id == user.pk or enrollment.mentor_id == user.pk:
        return True
    return False


def can_access_sensitive_identity_doc(user, enrollment: InternshipEnrollment) -> bool:
    """Section 7: Do NOT expose sensitive identity documents to supervisors or other interns."""
    if not user or not user.is_authenticated:
        return False
    if enrollment.intern_id == user.pk:
        return True
    return is_ims_coordinator(user)


def can_access_project(user, project: InternProject) -> bool:
    if not user or not user.is_authenticated:
        return False
    if is_ims_coordinator(user):
        return True
    if project.supervisor_id == user.pk or project.mentor_id == user.pk:
        return True
    return project.members.filter(enrollment__intern=user).exists()


def can_manage_project(user, project: InternProject) -> bool:
    if not user or not user.is_authenticated:
        return False
    if is_ims_coordinator(user):
        return True
    return project.supervisor_id == user.pk


def can_review_submission(user, submission: WorkSubmission) -> bool:
    if not user or not user.is_authenticated:
        return False
    if is_ims_coordinator(user):
        return True
    if submission.project.supervisor_id == user.pk or submission.enrollment.supervisor_id == user.pk:
        return True
    if submission.project.mentor_id == user.pk or submission.enrollment.mentor_id == user.pk:
        return True
    return False


def can_view_submission(user, submission: WorkSubmission) -> bool:
    if not user or not user.is_authenticated:
        return False
    if submission.enrollment.intern_id == user.pk:
        return True
    return can_review_submission(user, submission)


def can_view_task(user, task: InternTask) -> bool:
    if not user or not user.is_authenticated:
        return False
    if task.assigned_enrollment.intern_id == user.pk:
        return True
    return can_access_project(user, task.project)


def require_ims_role(check_fn, denied_message: str):
    def decorator(view_func):
        @login_required(login_url='/internships/login/')
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            if not check_fn(request.user):
                raise PermissionDenied(denied_message)
            return view_func(request, *args, **kwargs)

        return _wrapped

    return decorator
