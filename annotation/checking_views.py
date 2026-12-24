"""The pages of a checker or clinician: what waits, the two answers side by side, and the annotators."""

from __future__ import annotations

from functools import wraps

from django import forms
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Count, Exists, OuterRef, Q
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST, require_safe

from accounts.access import allowed, can, can_anywhere
from annotation import answers, batches, checking, quality
from annotation.access_rules import CHECK, find, settle_action
from annotation.guides import current_guide
from annotation.models import AnnotationProject, Annotator, Batch, Item, LabelClass
from annotation.pages import content_response, private_page, refused
from annotation.progress import batches_with_counts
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
    decides = can(request.user, settle_action(project), project)
    preparing = batches_with_counts(project).filter(status=Batch.Status.PREPARING) if decides else []
    return render(request, 'annotation/checking_project.html', {
        **_theme(project), 'waiting': Paginator(waiting, PER_PAGE).get_page(request.GET.get('page')),
        'people': quality.page_for_staff(project, request.GET.get('people'), PER_PAGE),
        'decides': decides, 'forms': shown_again,
        'preparing': Paginator(preparing, PER_PAGE).get_page(request.GET.get('batches')),
        'pause_form': PauseForm(),
    })


# ------------------------------------------------------------------------------ one item


def _labels(guide) -> list[dict]:
    return [{'code': row.code, 'name': row.name, 'colour': row.colour, 'key': row.key} for row in guide.classes.all()]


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
            'labels': _labels(guide),
            'names': _names(project, sides),
            'sides': [{'letter': side.letter, 'answer': side.answer} for side in sides],
            'addresses': {
                'content': reverse('checking:content', args=[item.pk]),
                'save': reverse('checking:settle', args=[item.pk]),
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


# ------------------------------------------------------------------------------ known answers


def _drop(request, batch, form, target):
    batches.drop_known_answer(
        target_of(batch.items.select_related('project', 'batch'), target), by=request.user, request=request
    )
    return 'This is an ordinary item again.'


def _wanted(batch, counts) -> dict:
    """How many known answers the batch still needs. ``batches.why_not_open`` has the last word."""
    return {'counts': counts, 'hidden_needed': batches.hidden_needed(counts.work), 'tests_needed': batches.MIN_TEST_ITEMS}


@checker_page
def batch_view(request, pk):
    """The items of a batch that is being prepared, for whoever may give them a known answer."""
    rows = Batch.objects.select_related('project__engagement__request__division')
    row = rows.filter(pk=pk).first()
    batch = find(request, (settle_action(row.project) if row else CHECK,), rows, pk=pk)
    project = batch.project
    if request.method == 'POST':
        response, _forms = run_step(
            request, {'drop': Step(_drop)}, batch, back=reverse('checking:batch', args=[batch.pk])
        )
        return response
    items = allowed(
        request.user, settle_action(project),
        batch.items.filter(status__in=(Item.Status.OPEN, Item.Status.DONE)).order_by('pk'),
    )
    uses = {'known': ~Q(use=Item.Use.WORK), 'work': Q(use=Item.Use.WORK)}
    show = request.GET.get('show', '')
    if show in uses:
        items = items.filter(uses[show])
    return render(request, 'annotation/checking_batch.html', {
        **_theme(project), **_wanted(batch, batches_with_counts(project).get(pk=batch.pk)), 'batch': batch,
        'page_obj': Paginator(items, PER_PAGE).get_page(request.GET.get('page')), 'show': show if show in uses else '',
        'guide': current_guide(project), 'forms': {}, 'is_preparing': batch.status == Batch.Status.PREPARING,
    })


def _after(item, user) -> str:
    """The next item without a known answer, or the list when there is none."""
    items = Item.objects.filter(batch=item.batch, status=Item.Status.OPEN, pk__gt=item.pk).order_by('pk')
    following = allowed(user, settle_action(item.project), items).first()
    if following is None:
        return reverse('checking:batch', args=[item.batch_id])
    return reverse('checking:known', args=[following.pk])


@checker_page
@require_safe
def known_view(request, pk):
    item = _item(request, pk)
    project, guide = item.project, current_guide(item.project)
    if (
        guide is None or item.batch.status != Batch.Status.PREPARING
        or item.status not in (Item.Status.OPEN, Item.Status.DONE)
    ):
        return redirect('checking:batch', pk=item.batch_id)
    return render(request, 'annotation/checking_known.html', {
        **_theme(project), **_wanted(item.batch, batches_with_counts(project).get(pk=item.batch_id)),
        'item': item, 'batch': item.batch, 'guide': guide, 'uses': (Item.Use.TEST, Item.Use.HIDDEN),
        'following': _after(item, request.user),
        'data': {
            'id': str(item.pk), 'width': item.width, 'height': item.height, 'labels': _labels(guide),
            'answer': item.final_answer,
            'addresses': {
                'content': reverse('checking:content', args=[item.pk]),
                'save': reverse('checking:save_known', args=[item.pk]),
            },
        },
    })


@checker_page
@require_POST
def save_known_view(request, pk):
    item = _item(request, pk)
    try:
        sent = answers.read(request.body)
        if not isinstance(sent, dict) or set(sent) != {'use', 'answer'}:
            raise StepRefused(answers.NOT_READABLE)
        batches.set_known_answer(item, use=sent['use'], answer=sent['answer'], by=request.user, request=request)
    except StepRefused as refusal:
        return refused(refusal)
    return JsonResponse({'next': _after(item, request.user)})
