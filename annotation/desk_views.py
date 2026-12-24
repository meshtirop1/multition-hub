"""
The pages of coordinators and division managers in the workspace: set up a project, its guide, batches and team, follow
the quality, and hand over the result. Every rule is in the steps. The pages only show and ask.
"""

from __future__ import annotations

import uuid
from functools import partial, wraps
from urllib.parse import urlencode

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_safe

from accounts.access import allowed, can, can_anywhere
from annotation import batches, checking, forms, guides, projects, quality, results
from annotation.access_rules import CLINICIAN, GRANT_TEAM, RUN, find
from annotation.models import Agreement, AnnotationProject, Batch, Item, LabelGuide, Result
from annotation.pages import content_response, private_page, refused
from annotation.progress import batches_with_counts
from annotation.states import StepRefused
from services import files
from services.models import Engagement, ServiceRequest
from services.pages import Step, run_step, target_of

PER_PAGE = 25
FILES_PER_PAGE = 50
BATCHES_PER_PAGE = GUIDES_PER_PAGE = RESULTS_PER_PAGE = 10


def manager_page(view):
    @private_page
    @wraps(view)
    def _wrapped(request, *args, **kwargs):
        if not can_anywhere(request.user, RUN):
            raise PermissionDenied('You do not run labelling projects in any division.')
        return view(request, *args, **kwargs)

    return _wrapped


def _page(request, rows, name: str, size: int):
    return Paginator(rows, size).get_page(request.GET.get(name))


def _projects():
    return AnnotationProject.objects.select_related('engagement__request__division', 'engagement__request__organization')


def _look(project) -> dict:
    return {'project': project, 'division_theme': project.engagement.request.division.theme}


def _address(name: str, record) -> str:
    return reverse(f'annotation:{name}', args=[record.pk])


# ------------------------------------------------------------------------------ all projects, and a new one


@manager_page
@require_safe
def projects_view(request):
    rows = allowed(request.user, RUN, _projects()).annotate(
        open_batches=Count('batches', filter=Q(batches__status=Batch.Status.OPEN)),
    ).order_by('-created_at', 'pk')  # A query with counts ignores the order of the model.
    words = request.GET.get('q', '').replace('\x00', '').strip()[:80]
    if words:
        rows = rows.filter(
            Q(name__icontains=words) | Q(engagement__request__reference__icontains=words)
            | Q(engagement__request__organization__name__icontains=words)
        )
    return render(request, 'annotation/desk/projects.html', {
        'page_obj': _page(request, rows, 'page', PER_PAGE), 'q': words, 'filter_query': urlencode({'q': words}),
    })


@manager_page
def new_view(request, pk):
    """``pk`` is the request that became a client project."""
    record = find(
        request, (RUN,), ServiceRequest.objects.select_related('division', 'organization', 'engagement').filter(
            engagement__isnull=False
        ), pk=pk,
    )
    form = forms.ProjectForm(request.POST or None, initial={'double_share': 100, 'pass_mark': 80})
    if request.method == 'POST' and form.is_valid():
        try:
            project = projects.create_project(record.engagement, by=request.user, request=request, **form.cleaned_data)
        except StepRefused as refusal:
            form.add_error(None, str(refusal))
        else:
            messages.success(request, 'The project is set up. Write the label guide next.')
            return redirect(_address('project', project))
    return render(request, 'annotation/desk/new.html', {
        'record': record, 'form': form, 'division_theme': record.division.theme,
        'is_active': record.engagement.status == Engagement.Status.ACTIVE,
    })


# ------------------------------------------------------------------------------ one project


def _on_project(function, words: str):
    """A step on the project itself, with the fields of its form."""
    def run(request, project, form, target):
        function(project, by=request.user, request=request, **(form.cleaned_data if form else {}))
        return words

    return run


def _new_batch(request, project, form, target):
    batch = batches.create_batch(project, by=request.user, request=request)
    messages.success(request, f'Batch {batch.number} is there. Add files to it.')
    return redirect(_address('batch', batch))


def _add_member(request, project, form, target):
    person = projects.add_member(project, by=request.user, request=request, **form.cleaned_data)
    return f'{person} is on the team.'


def _add_clinician(request, project, form, target):
    person = projects.add_member(
        project, form.cleaned_data['email'], CLINICIAN, confirmed_name=form.cleaned_data['confirmed_name'],
        by=request.user, request=request,
    )
    return f'{person} is on the team as a clinician. Your confirmation is recorded.'


def _remove_member(request, project, form, target):
    projects.remove_member(project, target, by=request.user, request=request)
    return 'This person is no longer on the team.'


def _ask_for_result(request, project, form, target):
    results.ask_for(project, by=request.user, request=request, **form.cleaned_data)
    return 'The file is being made. Load this page again in a moment.'


def _ask_again(request, project, form, target):
    results.ask_again(
        target_of(project.results.select_related('project__engagement__request'), target),
        by=request.user, request=request, **form.cleaned_data,
    )
    return 'The file is being made. Load this page again in a moment.'


def _deliver(request, project, form, target):
    results.deliver(
        project, form.cleaned_data['results'], form.cleaned_data['milestone'], note=form.cleaned_data['note'],
        by=request.user, request=request,
    )
    return 'Delivered. The client has been told by email.'


def _project_steps(project) -> dict[str, Step]:
    return {
        'settings': Step(_on_project(projects.change_project, 'Saved.'), forms.SettingsForm),
        'stop': Step(_on_project(projects.stop, 'The work is stopped. Nobody can label or decide now.'), forms.StopForm),
        'go-on': Step(_on_project(projects.go_on, 'The work goes on.')),
        'new-batch': Step(_new_batch),
        'add-member': Step(_add_member, forms.MemberForm),
        'add-clinician': Step(_add_clinician, forms.ClinicianForm),
        'remove-member': Step(_remove_member),
        'result': Step(_ask_for_result, partial(forms.ResultForm, project=project)),
        'result-again': Step(_ask_again, forms.LastDayForm),
        'deliver': Step(_deliver, partial(forms.DeliverForm, project=project)),
    }


def _team(project) -> list:
    """The open roles, with the confirmation behind each clinician."""
    confirmed = {}
    for row in project.clinician_confirmations.all()[:100]:
        confirmed.setdefault(row.clinician_id, row)
    members = list(projects.team(project))
    for member in members:
        member.confirmation = confirmed.get(member.user_id) if member.role.slug == CLINICIAN else None
    return members


@manager_page
def project_view(request, pk):
    project = find(request, (RUN,), _projects(), pk=pk)
    shown_again = {}
    if request.method == 'POST':
        response, shown_again = run_step(
            request, _project_steps(project), project, back=_address('project', project)
        )
        if response is not None:
            return response
        project = _projects().get(pk=pk)
    result_rows = project.results.select_related('batch', 'delivery__milestone')
    deliver_form = forms.DeliverForm(project=project)
    return render(request, 'annotation/desk/project.html', {
        **_look(project),
        'forms': shown_again,
        'is_active': project.engagement.status == Engagement.Status.ACTIVE,
        'guide': guides.current_guide(project),
        'open_guides': project.guides.exclude(status__in=(LabelGuide.Status.AGREED, LabelGuide.Status.REPLACED))[:3],
        'batches': _page(request, batches_with_counts(project), 'batches', BATCHES_PER_PAGE),
        'team': _team(project),
        'may_grant': can(request.user, GRANT_TEAM, project),
        'people': quality.page_for_staff(project, request.GET.get('people'), PER_PAGE),
        'agreement': Agreement.objects.filter(project=project, batch__isnull=True).first(),
        'results': _page(request, result_rows, 'results', RESULTS_PER_PAGE),
        'has_finished': project.batches.filter(status=Batch.Status.DONE).exists(),
        'can_deliver': deliver_form.fields['results'].queryset.exists() and deliver_form.fields['milestone'].queryset.exists(),
        'settings_form': forms.SettingsForm(initial={
            name: getattr(project, name) for name in ('name', 'double_share', 'pass_mark', 'open_to_interns')
        }),
        'member_form': forms.MemberForm(), 'clinician_form': forms.ClinicianForm(), 'stop_form': forms.StopForm(),
        'result_form': forms.ResultForm(project=project), 'again_form': forms.LastDayForm(), 'deliver_form': deliver_form,
    })


@manager_page
@require_safe
def result_view(request, pk):
    result = find(request, (RUN,), Result.objects.select_related('project__engagement__request'), pk=pk)
    return download_result(request, result, back=_address('project', result.project))


def download_result(request, result, *, back: str) -> HttpResponse:
    """For staff and for the client. Always an attachment, and kept by no cache."""
    try:
        content = results.read(result, by=request.user, request=request)
    except StepRefused as refusal:
        messages.error(request, str(refusal))
        return redirect(back)
    return HttpResponse(content, content_type='application/zip', headers={
        'Content-Disposition': f'attachment; filename="{results.file_name(result)}"',
        'X-Content-Type-Options': 'nosniff', 'Content-Security-Policy': "default-src 'none'; sandbox",
        'Cache-Control': 'private, no-store',
    })


# ------------------------------------------------------------------------------ the label guide


def _send_guide(request, project, form, target):
    guides.send(target_of(project.guides.select_related('project'), target), by=request.user, request=request)
    return 'Sent. The client owners have been told by email.'


@manager_page
def guide_view(request, pk):
    """All versions, the newest first."""
    project = find(request, (RUN,), _projects(), pk=pk)
    if request.method == 'POST':
        response, _forms = run_step(
            request, {'send': Step(_send_guide)}, project, back=_address('guide', project)
        )
        return response
    rows = project.guides.prefetch_related('classes')
    return render(request, 'annotation/desk/guide.html', {
        **_look(project), 'page_obj': _page(request, rows, 'page', GUIDES_PER_PAGE), 'forms': {},
        'has_draft': project.guides.filter(status=LabelGuide.Status.DRAFT).exists(),
    })


@manager_page
def write_guide_view(request, pk):
    """The draft, or a new one that begins as a copy of the latest version."""
    project = find(request, (RUN,), _projects(), pk=pk)
    latest = project.guides.prefetch_related('classes').first()
    data = request.POST if request.method == 'POST' else None
    form = forms.GuideForm(data, initial={'text': latest.text if latest else ''})
    rows = forms.label_rows(data, guide=latest)
    if data is not None and form.is_valid() and rows.is_valid():
        try:
            guide = guides.save_draft(
                project, text=form.cleaned_data['text'], labels=rows.labels(), by=request.user, request=request
            )
        except StepRefused as refusal:
            form.add_error(None, str(refusal))
        else:
            messages.success(request, f'Version {guide.version} is saved as a draft.')
            return redirect(_address('guide', project))
    return render(request, 'annotation/desk/write_guide.html', {
        **_look(project), 'form': form, 'rows': rows, 'latest': latest,
    })


# ------------------------------------------------------------------------------ one batch


def _upload(request, batch, form, target):
    files.add_files(
        batch.project.engagement.request, form.cleaned_data['files'], by=request.user, from_client=False,
        request=request,
    )
    return 'Uploaded. When the malware check is done, choose the files for this batch.'


def _add_files(request, batch, form, target):
    """The files with a mark, or as many as possible at once."""
    if 'all' in request.POST:
        chosen = batches.usable_files(batch.project).order_by('name', 'pk').values_list('pk', flat=True)
        chosen = list(chosen[:batches.MAX_FILES_AT_ONCE])
    else:
        try:
            chosen = [uuid.UUID(value) for value in request.POST.getlist('files')]
        except ValueError:
            raise StepRefused('Please choose the files again.') from None
    count = batches.add_items(batch, chosen, by=request.user, request=request)
    return f'{count} file{"" if count == 1 else "s"} added. We prepare a copy of each one without hidden data.'


def _on_batch(function, words: str):
    def run(request, batch, form, target):
        details = {key: value for key, value in form.cleaned_data.items() if key != 'agree'} if form else {}
        function(batch, by=request.user, request=request, **details)
        return words

    return run


def _batch_steps(project) -> dict[str, Step]:
    return {
        'upload': Step(_upload, partial(forms.ItemUploadForm, project=project)),
        'add-files': Step(_add_files),
        'safeguard': Step(
            _on_batch(batches.confirm_safeguard, 'Your confirmation is recorded.'),
            partial(forms.SafeguardForm, project=project),
        ),
        'open': Step(_on_batch(batches.open_batch, 'The batch is open. The annotators have been told.')),
        'close': Step(_on_batch(batches.close_early, 'The batch is closed.'), forms.CloseForm),
    }


def _batches():
    return Batch.objects.select_related(
        'project__engagement__request__division', 'project__engagement__request__organization', 'agreement'
    )


@manager_page
def batch_view(request, pk):
    batch = find(request, (RUN,), _batches(), pk=pk)
    shown_again = {}
    if request.method == 'POST':
        response, shown_again = run_step(
            request, _batch_steps(batch.project), batch, back=_address('batch', batch)
        )
        if response is not None:
            return response
        batch = _batches().get(pk=pk)
    project, preparing = batch.project, batch.status == Batch.Status.PREPARING
    counts = batches_with_counts(project).get(pk=batch.pk)
    items = batch.items.select_related('source').order_by('pk')
    status = request.GET.get('status', '')
    if status in Item.Status.values:
        items = items.filter(status=status)
    else:
        status = ''
    context = {
        **_look(project), 'batch': batch, 'counts': counts, 'forms': shown_again,
        'is_active': project.engagement.status == Engagement.Status.ACTIVE,
        'items': _page(request, items, 'items', PER_PAGE), 'status': status, 'statuses': Item.Status.choices,
        'close_form': forms.CloseForm(),
    }
    if preparing:
        context |= {
            'missing': batches.why_not_open(batch),
            'uploads_closed': files.why_closed(project.engagement),
            'files': _page(request, batches.usable_files(project).order_by('name', 'pk'), 'files', FILES_PER_PAGE),
            'most_at_once': batches.MAX_FILES_AT_ONCE,
            'upload_form': forms.ItemUploadForm(project=project),
            'safeguard_form': forms.SafeguardForm(project=project),
        }
    return render(request, 'annotation/desk/batch.html', context)


# ------------------------------------------------------------------------------ one item


def _items():
    return Item.objects.select_related(
        'project__engagement__request__division', 'project__engagement__request__organization', 'batch', 'source'
    )


def _withdraw(request, item, form, target):
    batches.withdraw_item(item, by=request.user, request=request, **form.cleaned_data)
    return 'The item is taken out, and our copy of it is deleted.'


@manager_page
def item_view(request, pk):
    """To look through a batch before it opens, and to take out what must not be there."""
    item = find(request, (RUN,), _items(), pk=pk)
    shown_again = {}
    if request.method == 'POST':
        response, shown_again = run_step(
            request, {'withdraw': Step(_withdraw, forms.WithdrawForm)}, item, back=_address('item', item)
        )
        if response is not None:
            return response
        item = _items().get(pk=pk)
    around = Item.objects.filter(batch=item.batch)
    text = ''
    if item.stored and not item.project.shows_images:
        try:
            text = checking.read_content(item, by=request.user, request=request)[0].decode()
        except StepRefused as refusal:
            text = str(refusal)
    return render(request, 'annotation/desk/item.html', {
        **_look(item.project), 'item': item, 'batch': item.batch, 'forms': shown_again,
        'is_active': item.project.engagement.status == Engagement.Status.ACTIVE,
        'before': around.filter(pk__lt=item.pk).order_by('-pk').only('pk').first(),
        'after': around.filter(pk__gt=item.pk).order_by('pk').only('pk').first(),
        'text': text, 'withdraw_form': forms.WithdrawForm(),
    })


@manager_page
@require_safe
def content_view(request, pk):
    item = find(request, (RUN,), _items(), pk=pk)
    try:
        content, content_type = checking.read_content(item, by=request.user, request=request)
    except StepRefused as refusal:
        return refused(refusal)
    return content_response(content, content_type)
