"""
Phase 4 Clinical Partner & Pilot Validation Portal views.
Strictly scoped to studies explicitly granted to the authenticated external partner.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from accounts.audit import log_audit_event
from accounts.models import AuditEvent
from research.forms import PartnerReviewNoteForm
from research.models import Dataset, ModelVersion, PartnerReviewNote, PartnerStudyAccess, ResearchStudy
from research.views import build_model_card_payload
from services.access_rules import is_client
from workspace.models import Notification, notify_user


def _can_use_partner_portal(user) -> bool:
    return (
        user.is_superuser
        or is_client(user)
        or user.has_workspace_permission('can_access_partner_portal')
        or user.has_workspace_permission('can_manage_research')
    )


def get_active_partner_grants(user):
    today = timezone.localdate()
    qs = PartnerStudyAccess.objects.select_related('organization', 'study', 'study__principal_investigator').filter(
        is_active=True,
        organization__is_active=True,
    ).filter(Q(expires_at__isnull=True) | Q(expires_at__gte=today))
    if user.is_superuser or user.has_workspace_permission('can_manage_research'):
        return qs
    return qs.filter(partner_user=user)


def models_of_study(study):
    """The model versions a partner of this study may see and write a review about."""
    return ModelVersion.objects.select_related('training_run').filter(training_run__study=study).distinct()


def _require_partner_portal(request):
    if not _can_use_partner_portal(request.user):
        log_audit_event(
            action='permission.denied.can_access_partner_portal',
            resource_type='partner_portal',
            outcome=AuditEvent.Outcome.DENIED,
            request=request,
        )
        raise PermissionDenied('You do not have access to the Clinical Partner Portal.')


@login_required
def partner_dashboard_view(request):
    _require_partner_portal(request)
    grants = get_active_partner_grants(request.user)
    study_ids = list(grants.values_list('study_id', flat=True))
    if not study_ids and is_client(request.user) and request.user.is_partner_only:
        # Nobody shared a study with this client, so the page of their requests is the useful one.
        return redirect('partner_portal:service_requests')
    models = (
        ModelVersion.objects.select_related('training_run', 'training_run__study')
        .filter(training_run__study_id__in=study_ids)
        .distinct()
    )
    my_reviews = PartnerReviewNote.objects.select_related('study', 'model_version', 'organization').filter(
        study_id__in=study_ids
    )
    if request.user.is_partner_only:
        my_reviews = my_reviews.filter(author=request.user)

    return render(
        request,
        'partner_portal/dashboard.html',
        {
            'grants': grants,
            'models': models,
            'reviews': my_reviews[:20],
        },
    )


@login_required
def partner_study_detail_view(request, pk):
    _require_partner_portal(request)
    study = get_object_or_404(ResearchStudy.objects.select_related('principal_investigator'), pk=pk)
    grant = get_active_partner_grants(request.user).filter(study=study).first()
    if not grant:
        log_audit_event(
            action='partner.study.access_denied',
            resource_type='research_study',
            resource_id=str(study.id),
            outcome=AuditEvent.Outcome.DENIED,
            request=request,
        )
        raise PermissionDenied('This research study is not shared with your partner account.')

    study_models = models_of_study(study)
    study_datasets = Dataset.objects.filter(experiments__study=study).distinct()
    form = PartnerReviewNoteForm(request.POST or None)
    form.fields['model_version'].queryset = study_models

    if request.method == 'POST' and form.is_valid():
        note = form.save(commit=False)
        note.study = study
        note.organization = grant.organization
        note.author = request.user
        note.save()
        log_audit_event(
            action='partner.review_note.submitted',
            resource_type='research_study',
            resource_id=str(study.id),
            request=request,
            metadata={'category': note.category, 'severity': note.severity},
        )
        if study.principal_investigator and study.principal_investigator != request.user:
            notify_user(
                study.principal_investigator,
                title=f'Partner review [{note.get_severity_display()}]: {study.study_id}',
                body=f'{grant.organization.name}: {note.summary}',
                category=Notification.Category.SYSTEM,
                link_url=study.get_absolute_url(),
            )
        messages.success(request, 'Clinical / ethics review note submitted and logged.')
        return redirect('partner_portal:study_detail', pk=study.pk)

    reviews = study.partner_reviews.select_related('author', 'organization', 'model_version').all()
    if request.user.is_partner_only:
        reviews = reviews.filter(organization=grant.organization)

    return render(
        request,
        'partner_portal/study_detail.html',
        {
            'study': study,
            'grant': grant,
            'study_models': study_models,
            'study_datasets': study_datasets,
            'reviews': reviews,
            'form': form,
        },
    )


@login_required
def partner_model_detail_view(request, pk):
    _require_partner_portal(request)
    model_version = get_object_or_404(
        ModelVersion.objects.select_related('owner', 'training_run', 'training_run__study', 'training_run__dataset'),
        pk=pk,
    )
    study = model_version.training_run.study if model_version.training_run else None
    grant = get_active_partner_grants(request.user).filter(study=study).first() if study else None
    if not grant:
        log_audit_event(
            action='partner.model.access_denied',
            resource_type='model_version',
            resource_id=str(model_version.id),
            outcome=AuditEvent.Outcome.DENIED,
            request=request,
        )
        raise PermissionDenied('This model card is not shared with your partner account.')

    reports = model_version.evaluation_reports.select_related('reviewer').all()
    reviews = model_version.partner_reviews.select_related('author', 'organization').all()
    if request.user.is_partner_only:
        reviews = reviews.filter(organization=grant.organization)

    return render(
        request,
        'partner_portal/model_detail.html',
        {
            'model_version': model_version,
            'study': study,
            'grant': grant,
            'reports': reports,
            'reviews': reviews,
        },
    )


@login_required
def partner_model_export_json_view(request, pk):
    _require_partner_portal(request)
    model_version = get_object_or_404(
        ModelVersion.objects.select_related('owner', 'training_run', 'training_run__study', 'training_run__dataset'),
        pk=pk,
    )
    study = model_version.training_run.study if model_version.training_run else None
    grant = get_active_partner_grants(request.user).filter(study=study).first() if study else None
    if not grant:
        raise PermissionDenied('This model card is not shared with your partner account.')

    log_audit_event(
        action='partner.model_card.exported_json',
        resource_type='model_version',
        resource_id=str(model_version.id),
        request=request,
        metadata={'organization': grant.organization.name},
    )
    payload = build_model_card_payload(model_version)
    response = JsonResponse(payload, json_dumps_params={'indent': 2})
    response['Content-Disposition'] = (
        f'attachment; filename="{model_version.model_id}_v{model_version.version}_partner_card.json"'
    )
    return response
