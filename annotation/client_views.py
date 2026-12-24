"""
The page of the client, inside the client space of the partner portal: the label guide, the progress and the results.

A client never sees who labels, how good somebody is, or that some items are checks.
"""

from __future__ import annotations

from django.core.paginator import Paginator
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_safe

from accounts.access import allowed, can
from annotation import forms, guides
from annotation.access_rules import AGREE_GUIDE, FOLLOW, find
from annotation.desk_views import download_result
from annotation.models import AnnotationProject, LabelGuide, Result
from annotation.progress import batches_with_counts, for_client
from services.client_views import client_page
from services.pages import Step, run_step, target_of

PER_PAGE = 10


def _guides(request, project):
    """The versions this person may read: those that were sent."""
    return allowed(request.user, FOLLOW, LabelGuide.objects.filter(project=project)).select_related('project')


def _agree(request, project, form, target):
    guides.agree(
        target_of(_guides(request, project), target), full_name=form.cleaned_data['full_name'], by=request.user,
        request=request,
    )
    return 'Thank you. The work follows this version from now on.'


def _ask_for_changes(request, project, form, target):
    guides.ask_for_changes(
        target_of(_guides(request, project), target), note=form.cleaned_data['note'], by=request.user, request=request
    )
    return 'We received what should change, and will send you a new version.'


STEPS = {
    'agree': Step(_agree, forms.AgreeForm),
    'ask-changes': Step(_ask_for_changes, forms.ChangesForm),
}


def _projects():
    return AnnotationProject.objects.select_related('engagement__request__organization')


@client_page
def project_view(request, pk):
    project = find(request, (FOLLOW,), _projects(), pk=pk)
    address = reverse('partner_portal:service_labels', args=[project.pk])
    shown_again = {}
    if request.method == 'POST':
        response, shown_again = run_step(request, STEPS, project, back=address)
        if response is not None:
            return response
    versions = _guides(request, project).prefetch_related('classes')
    status = LabelGuide.Status
    rows = Paginator(batches_with_counts(project), PER_PAGE).get_page(request.GET.get('batches'))
    delivered = allowed(request.user, FOLLOW, Result.objects.filter(project=project)).select_related(
        'batch', 'delivery__milestone'
    )
    return render(request, 'annotation/client/project.html', {
        'project': project, 'record': project.engagement.request, 'forms': shown_again,
        'waiting': versions.filter(status=status.WAITING).first(),
        'agreed': versions.filter(status=status.AGREED).first(),
        'earlier': Paginator(
            versions.exclude(status__in=(status.WAITING, status.AGREED)), PER_PAGE
        ).get_page(request.GET.get('guides')),
        'may_agree': can(request.user, AGREE_GUIDE, project),
        'agree_form': forms.AgreeForm(initial={'full_name': request.user.full_name}),
        'changes_form': forms.ChangesForm(),
        'batches': rows, 'progress': [for_client(row) for row in rows],
        'results': Paginator(delivered, PER_PAGE).get_page(request.GET.get('results')),
    })


@client_page
@require_safe
def result_view(request, pk):
    result = find(request, (FOLLOW,), Result.objects.select_related('project__engagement__request'), pk=pk)
    return download_result(
        request, result, back=reverse('partner_portal:service_labels', args=[result.project_id])
    )
