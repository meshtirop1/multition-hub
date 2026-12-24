"""The pages of a checker or clinician: what waits, the two answers side by side, and the annotators."""

from __future__ import annotations

from functools import wraps

from django import forms
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Count, Exists, OuterRef, Q
from django.http import JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_POST, require_safe

from accounts.access import allowed, can, can_anywhere
from annotation import answers, checking, quality
from annotation.access_rules import CHECK, find, settle_action
from annotation.guides import current_guide
from annotation.models import AnnotationProject, Annotator, Item, LabelClass
from annotation.pages import content_response, private_page, refused
from annotation.states import StepRefused
from services.pages import Step, run_step, target_of

PER_PAGE = 25


def checker_page(view):
    @private_page
    @wraps(view)
    def _wrapped(request, *args, **kwargs):
        if not can_anywhere(request.user, CHECK):
            raise PermissionDenied('You do not check labels in any project.')
        return view(request, *args, **kwargs)

    return _wrapped


def _item(request, pk) -> Item:
    """An item this person decides about. With health data that is a clinician."""
    items = Item.objects.select_related('project__engagement__request__division')
    row = items.filter(pk=pk).first()
    return find(request, (settle_action(row.project) if row else CHECK,), items, pk=pk)


def _theme(project) -> dict:
    return {'project': project, 'division_theme': project.engagement.request.division.theme}


@checker_page
@require_safe
def projects_view(request):
    projects = allowed(request.user, CHECK, AnnotationProject.objects.order_by('name', 'pk')).annotate(
        waiting=Count('items', filter=Q(items__status=Item.Status.REVIEW)),
        someone_stopped=Exists(Annotator.objects.filter(
            project=OuterRef('pk'), status__in=(Annotator.Status.PAUSED, Annotator.Status.FAILED)
        )),
    )
    return render(request, 'annotation/checking_projects.html', {
        'page_obj': Paginator(projects, PER_PAGE).get_page(request.GET.get('page')),
    })


# ------------------------------------------------------------------------------ one project


class PauseForm(forms.Form):
    note = forms.CharField(
        label='Why', max_length=300, widget=forms.Textarea(attrs={'rows': 2, 'class': 'form-control'}),
        help_text='For checkers and managers. The annotator reads only that the work is paused.',
    )


def _on_annotator(function, words: str):
    def run(request, project, form, target):
        annotator = target_of(project.annotators, target)
        function(annotator, by=request.user, request=request, **(form.cleaned_data if form else {}))
        return words

    return run


STEPS = {
    'resume': Step(_on_annotator(checking.resume, 'This person can go on.')),
    'pause': Step(_on_annotator(checking.pause, 'The work of this person is paused.'), PauseForm),
    'another-try': Step(_on_annotator(checking.allow_another_try, 'This person can take the test again.')),
}


@checker_page
def project_view(request, pk):
    project = find(
        request, (CHECK,), AnnotationProject.objects.select_related('engagement__request__division'), pk=pk
    )
    shown_again = {}
    if request.method == 'POST':
        response, shown_again = run_step(
            request, STEPS, project, back=reverse('checking:project', args=[project.pk])
        )
        if response is not None:
            return response
    waiting = checking.queue(project, by=request.user)
    people = Paginator(quality.for_staff(project), PER_PAGE).get_page(request.GET.get('people'))
    for row in people:
        row.known_percent, row.decided_percent = quality.percent(row.known_score), quality.percent(row.decided_score)
    return render(request, 'annotation/checking_project.html', {
        **_theme(project), 'waiting': Paginator(waiting, PER_PAGE).get_page(request.GET.get('page')), 'people': people,
        'decides': can(request.user, settle_action(project), project), 'forms': shown_again,
        'pause_form': PauseForm(),
    })


# ------------------------------------------------------------------------------ one item


def _names(project, sides) -> dict:
    """The words and colours of every label in the answers. An older version of the guide may have had others."""
    codes = set().union(*(answers.codes_in(side.answer) for side in sides if side.answer))
    rows = LabelClass.objects.filter(guide__project=project, code__in=codes).order_by('guide__version')
    return {row.code: {'name': row.name, 'colour': row.colour} for row in rows}


@checker_page
@require_safe
def item_view(request, pk):
    item = _item(request, pk)
    project = item.project
    queue_url = reverse('checking:project', args=[project.pk])
    context = {**_theme(project), 'item': item, 'queue_url': queue_url}
    if item.status != Item.Status.REVIEW:
        return render(request, 'annotation/checking_decided.html', context)
    sides = checking.sides(item, by=request.user, request=request)
    guide = current_guide(project)
    return render(request, 'annotation/checking_item.html', {
        **context, 'sides': sides, 'guide': guide,
        'data': {
            'id': str(item.pk), 'width': item.width, 'height': item.height,
            'labels': [
                {'code': row.code, 'name': row.name, 'colour': row.colour, 'key': row.key} for row in guide.classes.all()
            ],
            'names': _names(project, sides),
            'sides': [{'letter': side.letter, 'answer': side.answer} for side in sides],
            'addresses': {
                'content': reverse('checking:content', args=[item.pk]),
                'settle': reverse('checking:settle', args=[item.pk]), 'queue': queue_url,
            },
        },
    })


@checker_page
@require_safe
def content_view(request, pk):
    try:
        content, content_type = checking.read_content(_item(request, pk), by=request.user, request=request)
    except StepRefused as refusal:
        return refused(refusal)
    return content_response(content, content_type)


@checker_page
@require_POST
def settle_view(request, pk):
    item = _item(request, pk)
    try:
        checking.settle(item, answers.read(request.body), by=request.user, request=request)
    except StepRefused as refusal:
        return refused(refusal, over=str(refusal) == checking.DECIDED)
    following = checking.queue(item.project, by=request.user).first()
    return JsonResponse({
        'next': reverse('checking:item', args=[following.pk]) if following
        else reverse('checking:project', args=[item.project_id]),
    })
