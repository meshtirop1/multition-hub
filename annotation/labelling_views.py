"""
The pages of an annotator: the work, the screen, the label guide and the own numbers.

They are served twice with the same views, in the workspace and in the internship portal. Each address has the
session of its own portal, and only the frame around the page differs.

An annotator gets what ``annotation.work`` hands out and nothing else. The page of the screen knows no item. Every
item comes as the same JSON, whether its answer is known or not.
"""

from __future__ import annotations

from django.core.exceptions import PermissionDenied
from django.http import JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_POST, require_safe

from accounts.access import allowed
from accounts.portals import INTERNSHIPS
from annotation import answers, work
from annotation.access_rules import LABEL, find
from annotation.guides import current_guide
from annotation.models import AnnotationProject, Annotator, Label
from annotation.pages import content_response, private_page, refused
from annotation.quality import ENOUGH_TO_SHOW
from annotation.states import StepRefused

NOT_OPEN = 'This work is not open to you any more.'


def _address(request, name: str, *args) -> str:
    """An address in the portal of this request."""
    return reverse(f'labelling:{name}', args=args, current_app=request.resolver_match.namespace)


def _page(request, template: str, project=None, **context):
    if request.portal == INTERNSHIPS:
        from internships.portal_views import _ims_nav_context

        context |= _ims_nav_context(request.user) | {'frame': 'annotation/frame_internships.html'}
    else:
        context['frame'] = 'annotation/frame_workspace.html'
    if project is not None:
        context |= {'project': project, 'division_theme': project.engagement.request.division.theme}
    return render(request, f'annotation/{template}.html', context)


def _project(request, pk) -> AnnotationProject:
    projects = AnnotationProject.objects.select_related('engagement__request__division')
    return find(request, (LABEL,), projects, pk=pk)


def _label(request, pk) -> Label:
    return find(request, (LABEL,), Label.objects.select_related('item__project'), pk=pk)


@private_page
@require_safe
def work_view(request):
    """The projects this person labels in. A name and the own numbers, never a client."""
    projects = allowed(request.user, LABEL, AnnotationProject.objects.order_by('name', 'pk'))
    places = {row.project_id: row for row in Annotator.objects.filter(person=request.user, project__in=projects)}
    return _page(request, 'work', rows=[(project, places.get(project.pk)) for project in projects])


@private_page
@require_safe
def screen_view(request, pk):
    project = _project(request, pk)
    return _page(request, 'screen', project, next_url=_address(request, 'next', project.pk))


@private_page
@require_safe
def guide_view(request, pk):
    project = _project(request, pk)
    return _page(request, 'guide', project, guide=current_guide(project))


@private_page
@require_safe
def numbers_view(request, pk):
    project = _project(request, pk)
    place = Annotator.objects.filter(project=project, person=request.user).first()
    return _page(request, 'numbers', project, place=place, enough=ENOUGH_TO_SHOW)


# ------------------------------------------------------------------------------ what the screen asks for


def _next(request, project) -> JsonResponse:
    """The task for the screen, or the reason why there is none."""
    try:
        task = work.next_task(project, by=request.user, request=request)
    except StepRefused as refusal:
        return JsonResponse({'task': None, 'message': str(refusal)})
    except PermissionDenied:
        return JsonResponse({'task': None, 'message': NOT_OPEN})
    if task is None:
        return JsonResponse({'task': None, 'message': 'There is nothing left to label at the moment. Thank you.'})
    return JsonResponse({'message': '', 'task': {
        'id': task.id, 'test': task.is_test, 'width': task.width, 'height': task.height,
        'guide': task.guide_version, 'labels': task.labels, 'until': task.expires_at,
        'addresses': {name: _address(request, name, task.id) for name in ('content', 'save', 'ask', 'keep')},
    }})


def _refused(refusal: StepRefused) -> JsonResponse:
    return refused(refusal, over=str(refusal) in (work.TIME_OVER, work.ALREADY_SENT))


@private_page
@require_POST
def next_view(request, pk):
    return _next(request, _project(request, pk))


@private_page
@require_safe
def content_view(request, pk):
    try:
        content, content_type = work.read_content(_label(request, pk), by=request.user, request=request)
    except StepRefused as refusal:
        return _refused(refusal)
    return content_response(content, content_type)


@private_page
@require_POST
def save_view(request, pk):
    """Store the answer, and give the next task with the same reply to save a slow connection one round."""
    label = _label(request, pk)
    try:
        work.save_label(label, answers.read(request.body), by=request.user, request=request)
    except StepRefused as refusal:
        return _refused(refusal)
    return _next(request, label.item.project)


@private_page
@require_POST
def ask_view(request, pk):
    label = _label(request, pk)
    try:
        note = answers.read(request.body)
        if not isinstance(note, dict) or not isinstance(note.get('note'), str):
            raise StepRefused(answers.NOT_READABLE)
        work.ask_checker(label, note=note['note'], by=request.user, request=request)
    except StepRefused as refusal:
        return _refused(refusal)
    return _next(request, label.item.project)


@private_page
@require_POST
def keep_view(request, pk):
    try:
        return JsonResponse({'until': work.keep(_label(request, pk), by=request.user, request=request)})
    except StepRefused as refusal:
        return _refused(refusal)
