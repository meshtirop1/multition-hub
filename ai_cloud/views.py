"""The workspace pages of AI releases: the list, a new one, and one release with its gates."""

from __future__ import annotations

from functools import partial, wraps
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache

from accounts.access import allowed, can, can_anywhere, role_holders
from ai_cloud import forms, gates, shapes
from ai_cloud.access_rules import LOOK_AFTER, OPEN, OPEN_CONTRACT, REGISTER
from ai_cloud.models import GateDecision, ModelRelease
from ml_pipelines.table_order import FORMULA
from services.access_rules import find
from services.pages import Step, run_step

PER_PAGE = 25
NAMES_SHOWN = 10


def staff_page(action):
    """Signed-in people with a role for the releases of some division. The page shows only what they may see."""

    def decorator(view):
        @login_required
        @never_cache
        @wraps(view)
        def _wrapped(request, *args, **kwargs):
            if not can_anywhere(request.user, action):
                raise PermissionDenied('You do not have the role for this page of the AI releases.')
            return view(request, *args, **kwargs)

        return _wrapped

    return decorator


# ------------------------------------------------------------------------------ the list


@staff_page(OPEN)
def release_list_view(request):
    rows = allowed(request.user, OPEN, ModelRelease.objects.select_related('package__division', 'registered_by'))
    stage, words = request.GET.get('stage', ''), request.GET.get('q', '').strip()[:100]
    if stage in ModelRelease.Stage.values:
        rows = rows.filter(stage=stage)
    else:
        stage = ''
    if words:
        rows = rows.filter(
            Q(package__code__icontains=words) | Q(package__name__icontains=words) | Q(label__icontains=words)
        )
    return render(request, 'ai_cloud/releases.html', {
        'page_obj': Paginator(rows, PER_PAGE).get_page(request.GET.get('page')),
        'stage': stage,
        'q': words,
        'stages': [choice for choice in ModelRelease.Stage.choices if choice[0] not in ModelRelease.NOT_YET],
        'filter_query': urlencode({'q': words, 'stage': stage}),
        'may_register': can_anywhere(request.user, REGISTER),
        'may_open_contracts': can_anywhere(request.user, OPEN_CONTRACT),
    })


# ------------------------------------------------------------------------------ a new release


def _new_test_model(request, _record, form, _target):
    release = gates.register_test_model(
        form.cleaned_data['division'], by=request.user, label=form.cleaned_data['label'], request=request
    )
    return _received(request, release)


def _new_file(request, _record, form, _target):
    release = gates.register(
        form.cleaned_data['package'], by=request.user, content=form.cleaned_data['upload'],
        model_version=form.cleaned_data['version_row'], details=form.details(), request=request,
    )
    return _received(request, release)


def _received(request, release):
    messages.success(request, 'The file is stored. The runtime looks at it now. Then you can sign for it.')
    return redirect(release)


@staff_page(REGISTER)
def release_new_view(request):
    make_test, make_file = (partial(form, person=request.user) for form in (forms.TestModelForm, forms.ReleaseForm))
    shown_again = {}
    if request.method == 'POST':
        steps = {'test-model': Step(_new_test_model, make_test), 'file': Step(_new_file, make_file)}
        response, shown_again = run_step(request, steps, None, back=request.path)
        if response:
            return response
    return render(request, 'ai_cloud/release_new.html', {
        'forms': shown_again, 'test_form': make_test(), 'file_form': make_file(), 'formula': FORMULA,
    })


# ------------------------------------------------------------------------------ one release


def _gate_of(target: str) -> tuple[str, str]:
    """The gate the form was made for. If another one is open by now, the step is refused and not misread."""
    gate, _, part = target.partition('-')
    if gate not in GateDecision.Gate.values or part not in GateDecision.Part.values:
        raise Http404
    return gate, part


def _sign(request, release, form, target):
    gate, part = _gate_of(target)
    if (gate == GateDecision.Gate.TESTED) != isinstance(form, forms.TestedForm):
        raise Http404
    gates.sign(release, gate, part, by=request.user, evidence=form.evidence, request=request)
    return 'Your signature is recorded.'


def _refuse(request, release, form, target):
    gate, part = _gate_of(target)
    gates.refuse(release, gate, part, by=request.user, evidence=form.evidence, request=request)
    return 'The release is refused and stopped.'


def _stop(request, release, form, _target):
    gates.stop(release, by=request.user, reason=form.evidence, request=request)
    return 'The release is stopped.'


def _check_again(request, release, _form, _target):
    gates.check_again(release, by=request.user, request=request)
    return 'The runtime is asked to look at the file again. Load this page again in a moment.'


STEPS = {
    'sign': Step(_sign, forms.EvidenceForm),
    'sign-test': Step(_sign, forms.TestedForm),
    'refuse': Step(_refuse, forms.WhyForm),
    'stop': Step(_stop, forms.WhyForm),
    'check-again': Step(_check_again),
}


def _gate_rows(release, decisions, open_gate) -> list[dict]:
    signed = {(row.gate, row.part): row for row in decisions if row.gate != GateDecision.Gate.STOP}
    return [
        {'rule': rule, 'decision': signed.get(rule.key), 'is_open': rule is open_gate}
        for rule in gates.gates_of(release)
    ]


def _who_can_sign(rule, release) -> list[str]:
    """At most ten names, so the number of queries stays small."""
    holders = role_holders(rule.action, release).order_by('full_name', 'pk')[:NAMES_SHOWN]
    return [str(person) for person in holders if can(person, rule.action, release)]


@staff_page(OPEN)
def release_view(request, pk):
    rows = ModelRelease.objects.select_related(
        'package__division', 'registered_by', 'model_version__approved_by'
    )
    release = find(request, (OPEN,), rows, pk=pk)
    shown_again = {}
    if request.method == 'POST':
        response, shown_again = run_step(request, STEPS, release, back=release.get_absolute_url())
        if response:
            return response
        release = rows.get(pk=pk)
    decisions = list(release.decisions.select_related('person'))
    passed = {(row.gate, row.part) for row in decisions if row.passed}
    open_gate = gates.next_gate(release, passed)
    check = gates.latest_check(release)
    may_sign = bool(open_gate and can(request.user, open_gate.action, release))
    blocker = ''
    if open_gate:
        blocker = gates.file_blocker(check)
        if not blocker and open_gate.gate == GateDecision.Gate.APPROVED:
            blocker = gates.version_blocker(release)
    is_test_gate = bool(open_gate and open_gate.gate == GateDecision.Gate.TESTED)
    return render(request, 'ai_cloud/release.html', {
        'release': release,
        'gates': _gate_rows(release, decisions, open_gate),
        'ending': next((row for row in decisions if not row.passed or row.gate == GateDecision.Gate.STOP), None),
        'open_gate': open_gate,
        'gate_target': f'{open_gate.gate}-{open_gate.part}' if open_gate else '',
        'sign_step': 'sign-test' if is_test_gate else 'sign',
        'sign_form': forms.TestedForm() if is_test_gate else forms.EvidenceForm(),
        'who': _who_can_sign(open_gate, release) if open_gate and not may_sign else [],
        'may_sign': may_sign,
        'may_look_after': can(request.user, LOOK_AFTER, release),
        'blocker': blocker,
        'check': check,
        'walls': [(WALL_NAMES[wall], holds) for wall, holds in check.place.items() if wall in WALL_NAMES] if check else [],
        'is_running_open': bool(check and check.counts and not check.is_shut_in),
        'inputs': shapes.lines(release.input_shape),
        'outputs': shapes.lines(release.output_shape),
        'formula': FORMULA if release.is_test else '',
        'not_yet': gates.NOT_YET,
        'why_form': forms.WhyForm(),
        'forms': shown_again,
    })


WALL_NAMES = {
    'no_internet': 'No internet',
    'no_sockets': 'No database or other service',
    'no_writing': 'No place to write',
    'no_secrets': 'No secrets',
    'memory_limit': 'A memory limit',
}
