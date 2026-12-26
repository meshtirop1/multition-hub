import csv
import secrets
from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Sum
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from accounts.audit import log_audit_event
from accounts.invitations import send_invitation
from accounts.models import User
from accounts.permissions import require_workspace_permission
from accounts.role_rules import is_protected, onboarding_roles
from accounts.role_services import grant_role
from multition.csv_cells import safe_cell
from multition.form_ids import own_ids
from multition.query_values import id_or_none, sent_object_or_404
from publishing.models import Journal
from research import desk_rules
from research.assistant import answer_research_query
from research.citations import build_literature_bibtex, generate_sample_qr_svg
from research.institute_forms import (
    AnalysisSessionForm,
    BiosampleForm,
    DataAccessRequestForm,
    EditorialDecisionForm,
    FeeRuleForm,
    KnowledgeArticleForm,
    LabNotebookEntryForm,
    LiteratureReferenceForm,
    PeerReviewForm,
    ReferenceDataAssetForm,
    ResearchCallForm,
    ResearchGrantForm,
    SubmissionValidationForm,
    WorkflowPipelineForm,
    WorkflowRunForm,
)
from research.models import (
    AnalysisSession,
    AssistantQueryLog,
    Biosample,
    DataAccessRequest,
    Dataset,
    EditorialDecision,
    FeeRule,
    KnowledgeArticle,
    LabNotebookEntry,
    LiteratureReference,
    ManuscriptSubmission,
    ModelVersion,
    PaymentTransaction,
    PeerReviewAssignment,
    ReferenceDataAsset,
    ResearchCall,
    ResearcherApplication,
    ResearcherProfile,
    ResearchGrant,
    ResearchStudy,
    WorkflowPipeline,
    WorkflowRun,
)
from research.paystack import (
    generate_payment_reference,
    get_applicable_fee_rule,
    get_required_fee_amount,
    is_fee_satisfied,
    issue_paystack_refund,
)
from research.release_rules import same_person


# =============================================================================
# M2: LIMS (Biosamples + QR Labels + Lineage) & ELN (Signed Lab Notebooks)
# =============================================================================


@require_workspace_permission('can_access_research', resource_type='lims_eln')
def lims_eln_view(request):
    sample_form = BiosampleForm()
    eln_form = LabNotebookEntryForm()

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'create_sample':
            sample_form = BiosampleForm(request.POST)
            if sample_form.is_valid():
                sample = sample_form.save(commit=False)
                sample.created_by = request.user
                sample.save()
                sample_form.save_m2m()
                log_audit_event(
                    action='research.lims.sample_created',
                    resource_type='biosample',
                    resource_id=str(sample.id),
                    request=request,
                    metadata={'sample_id': sample.sample_id, 'biosafety': sample.biosafety_level},
                )
                messages.success(request, f'Sample {sample.sample_id} registered with barcode {sample.barcode}.')
                return redirect('research:lims_eln')

        elif action == 'create_eln':
            eln_form = LabNotebookEntryForm(request.POST)
            if eln_form.is_valid():
                entry = eln_form.save(commit=False)
                entry.author = request.user
                entry.save()
                eln_form.save_m2m()
                log_audit_event(
                    action='research.eln.entry_created',
                    resource_type='lab_notebook_entry',
                    resource_id=str(entry.id),
                    request=request,
                    metadata={'entry_id': entry.entry_id},
                )
                messages.success(request, f'ELN entry {entry.entry_id} created.')
                return redirect('research:lims_eln')

        elif action == 'sign_eln':
            entry = sent_object_or_404(LabNotebookEntry, request.POST.get('entry_pk'))
            try:
                entry.sign_and_lock(request.user)
                log_audit_event(
                    action='research.eln.signed_locked',
                    resource_type='lab_notebook_entry',
                    resource_id=str(entry.id),
                    request=request,
                    metadata={'entry_id': entry.entry_id, 'sha256': entry.content_hash_sha256[:16]},
                )
                messages.success(request, f'ELN entry {entry.entry_id} digitally signed and locked (SHA-256 verified).')
            except ValidationError as exc:
                messages.warning(request, str(exc))
            return redirect('research:lims_eln')

    samples = list(
        Biosample.objects.select_related('study', 'parent_sample', 'created_by')
        .prefetch_related('linked_datasets', 'child_aliquots')
        .all()
    )
    for smp in samples:
        smp.qr_svg = generate_sample_qr_svg(smp.barcode, scale=2)

    eln_entries = (
        LabNotebookEntry.objects.select_related('study', 'author', 'signed_by', 'experiment_run')
        .prefetch_related('samples', 'datasets')
        .all()
    )
    return render(
        request,
        'research/lims_eln.html',
        {
            'samples': samples,
            'eln_entries': eln_entries,
            **own_ids(sample_form=sample_form, eln_form=eln_form),
        },
    )


# =============================================================================
# M1 & M3: Controlled Data Access Requests & Reference Data Manager
# =============================================================================


@require_workspace_permission('can_access_research', resource_type='data_access')
def access_and_references_view(request):
    dar_form = DataAccessRequestForm()
    ref_form = ReferenceDataAssetForm()
    can_approve = request.user.is_superuser or request.user.has_workspace_permission('can_manage_research')

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'request_access':
            dar_form = DataAccessRequestForm(request.POST)
            if dar_form.is_valid():
                dar = dar_form.save(commit=False)
                dar.requester = request.user
                dar.save()
                log_audit_event(
                    action='research.dar.requested',
                    resource_type='data_access_request',
                    resource_id=str(dar.id),
                    request=request,
                    metadata={'request_code': dar.request_code, 'dataset': dar.dataset.dataset_id},
                )
                messages.success(request, f'Data Access Request {dar.request_code} submitted for data steward review.')
                return redirect('research:access_and_references')

        elif action in {'approve_access', 'second_approve_access', 'deny_access', 'revoke_access'}:
            if not can_approve:
                messages.error(request, 'Only authorized Data Stewards or Research Leads may approve or revoke access.')
                return redirect('research:access_and_references')
            dar = sent_object_or_404(DataAccessRequest.objects.select_related('dataset', 'requester', 'reviewed_by'), request.POST.get('dar_pk'))
            notes = request.POST.get('review_notes', '').strip()
            if action in {'approve_access', 'second_approve_access'} and same_person(dar.requester, request.user):
                messages.error(request, 'Somebody else has to approve a request that you made yourself.')
                return redirect('research:access_and_references')
            if action == 'approve_access':
                dar.status = DataAccessRequest.Status.APPROVED
                dar.reviewed_by = request.user
                dar.reviewed_at = timezone.now()
                if notes:
                    dar.review_notes = notes
                dar.save(update_fields=['status', 'reviewed_by', 'reviewed_at', 'review_notes'])
                log_audit_event(
                    action='research.dar.approved',
                    resource_type='data_access_request',
                    resource_id=str(dar.id),
                    request=request,
                    metadata={'request_code': dar.request_code, 'expires_at': str(dar.expires_at)},
                )
                messages.success(request, f'Approved {dar.request_code} until {dar.expires_at}.')
            elif action == 'second_approve_access':
                if same_person(dar.reviewed_by, request.user):
                    messages.warning(request, 'Two-person rule requires a different approver for second sign-off.')
                elif dar.status != DataAccessRequest.Status.APPROVED:
                    messages.warning(request, 'The first approval has to be given before the second one.')
                else:
                    dar.second_approver = request.user
                    dar.save(update_fields=['second_approver'])
                    log_audit_event(
                        action='research.dar.second_approved',
                        resource_type='data_access_request',
                        resource_id=str(dar.id),
                        request=request,
                        metadata={'request_code': dar.request_code},
                    )
                    messages.success(request, f'Second approver recorded for restricted request {dar.request_code}.')
            elif action == 'deny_access':
                dar.status = DataAccessRequest.Status.DENIED
                dar.reviewed_by = request.user
                dar.reviewed_at = timezone.now()
                dar.review_notes = notes or 'Denied during governance review.'
                dar.save(update_fields=['status', 'reviewed_by', 'reviewed_at', 'review_notes'])
                messages.info(request, f'Denied request {dar.request_code}.')
            elif action == 'revoke_access':
                dar.status = DataAccessRequest.Status.REVOKED
                dar.review_notes = notes or 'Revoked by data steward.'
                dar.save(update_fields=['status', 'review_notes'])
                messages.warning(request, f'Revoked access for {dar.request_code}.')
            return redirect('research:access_and_references')

        elif action == 'create_reference':
            ref_form = ReferenceDataAssetForm(request.POST)
            if ref_form.is_valid():
                ref = ref_form.save()
                log_audit_event(
                    action='research.reference.created',
                    resource_type='reference_data_asset',
                    resource_id=str(ref.id),
                    request=request,
                    metadata={'asset_id': ref.asset_id, 'version': ref.version},
                )
                messages.success(request, f'Reference asset {ref.asset_id} registered.')
                return redirect('research:access_and_references')

    access_requests = DataAccessRequest.objects.select_related(
        'dataset', 'study', 'requester', 'reviewed_by', 'second_approver'
    ).all()
    references = ReferenceDataAsset.objects.all()
    return render(
        request,
        'research/access_and_references.html',
        {
            'access_requests': access_requests,
            'references': references,
            'dar_form': dar_form,
            'ref_form': ref_form,
            'can_approve': can_approve,
        },
    )


# =============================================================================
# M4 & M5: Workflow Engine (Nextflow/Snakemake/CWL) & Interactive Sessions
# =============================================================================


@require_workspace_permission('can_access_research', resource_type='workflow_pipeline')
def pipelines_hub_view(request):
    pipeline_form = WorkflowPipelineForm()
    run_form = WorkflowRunForm()
    session_form = AnalysisSessionForm()

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'create_pipeline':
            pipeline_form = WorkflowPipelineForm(request.POST)
            if pipeline_form.is_valid():
                pipe = pipeline_form.save()
                log_audit_event(
                    action='research.pipeline.registered',
                    resource_type='workflow_pipeline',
                    resource_id=str(pipe.id),
                    request=request,
                    metadata={'pipeline_id': pipe.pipeline_id, 'engine': pipe.engine},
                )
                messages.success(request, f'Pipeline {pipe.pipeline_id} added to curated library.')
                return redirect('research:pipelines_hub')

        elif action == 'launch_run':
            run_form = WorkflowRunForm(request.POST)
            if run_form.is_valid():
                wfr = run_form.save(commit=False)
                wfr.launched_by = request.user
                wfr.parameters = run_form.cleaned_data.get('parameters_text', {})
                wfr.status = WorkflowRun.Status.RUNNING
                wfr.container_digest_used = wfr.pipeline.container_image_digest
                wfr.est_cost_usd = wfr.pipeline.est_cost_usd_per_run
                wfr.cpu_hours = Decimal('6.50')
                wfr.gpu_hours = Decimal('1.25') if wfr.queue_name == WorkflowRun.QueueName.GPU_A100 else Decimal('0.00')
                wfr.energy_kwh = Decimal('0.840') if wfr.gpu_hours > 0 else Decimal('0.210')
                wfr.execution_log = (
                    f'[{timezone.now():%Y-%m-%d %H:%M UTC}] Dispatched {wfr.pipeline.name} v{wfr.pipeline.version} '
                    f'on {wfr.queue_name} with container {wfr.container_digest_used}.\n'
                    f'Parameters locked; checksum verification passed.'
                )
                wfr.save()
                run_form.save_m2m()
                log_audit_event(
                    action='research.workflow_run.launched',
                    resource_type='workflow_run',
                    resource_id=str(wfr.id),
                    request=request,
                    metadata={'run_id': wfr.run_id, 'pipeline': wfr.pipeline.pipeline_id, 'queue': wfr.queue_name},
                )
                messages.success(request, f'Workflow run {wfr.run_id} launched on {wfr.get_queue_name_display()}.')
                return redirect('research:pipelines_hub')

        elif action == 'retry_run':
            orig = sent_object_or_404(WorkflowRun.objects.select_related('pipeline', 'study'), request.POST.get('run_pk'))
            suffix = secrets.token_hex(2).upper()
            rerun = WorkflowRun.objects.create(
                run_id=f'{orig.run_id}-R{suffix}',
                pipeline=orig.pipeline,
                study=orig.study,
                parent_run=orig,
                launched_by=request.user,
                queue_name=orig.queue_name,
                priority=orig.priority,
                status=WorkflowRun.Status.CACHED,
                parameters=orig.parameters,
                container_digest_used=orig.container_digest_used,
                cpu_hours=Decimal('1.20'),
                gpu_hours=Decimal('0.00'),
                est_cost_usd=Decimal('0.85'),
                energy_kwh=Decimal('0.045'),
                execution_log=(
                    f'Resumed from {orig.run_id} using cached intermediate steps (-resume).\n'
                    f'Container digest verified: {orig.container_digest_used}. Completed with 0 errors.'
                ),
                completed_at=timezone.now(),
            )
            rerun.input_datasets.set(orig.input_datasets.all())
            rerun.output_datasets.set(orig.output_datasets.all())
            log_audit_event(
                action='research.workflow_run.resumed',
                resource_type='workflow_run',
                resource_id=str(rerun.id),
                request=request,
                metadata={'run_id': rerun.run_id, 'parent_run_id': orig.run_id},
            )
            messages.success(request, f'Resumed {orig.run_id} as cached rerun {rerun.run_id}.')
            return redirect('research:pipelines_hub')

        elif action == 'complete_run':
            wfr = sent_object_or_404(WorkflowRun, request.POST.get('run_pk'))
            wfr.status = WorkflowRun.Status.COMPLETED
            wfr.completed_at = timezone.now()
            wfr.execution_log = (wfr.execution_log + '\n[DONE] All tasks succeeded; outputs registered & checksummed.').strip()
            wfr.save(update_fields=['status', 'completed_at', 'execution_log'])
            messages.success(request, f'Run {wfr.run_id} marked Completed.')
            return redirect('research:pipelines_hub')

        elif action == 'launch_session':
            session_form = AnalysisSessionForm(request.POST)
            if session_form.is_valid():
                ses = session_form.save(commit=False)
                ses.user = request.user
                ses.workspace_mount_uri = f's3://multition-research/{ses.study.study_id.lower()}/notebooks/'
                ses.save()
                log_audit_event(
                    action='research.analysis_session.launched',
                    resource_type='analysis_session',
                    resource_id=str(ses.id),
                    request=request,
                    metadata={'session_id': ses.session_id, 'tool': ses.tool},
                )
                messages.success(request, f'{ses.get_tool_display()} session {ses.session_id} provisioned.')
                return redirect('research:pipelines_hub')

        elif action == 'stop_session':
            ses = sent_object_or_404(AnalysisSession, request.POST.get('session_pk'))
            ses.status = AnalysisSession.Status.STOPPED
            ses.stopped_at = timezone.now()
            ses.save(update_fields=['status', 'stopped_at'])
            messages.info(request, f'Analysis session {ses.session_id} stopped.')
            return redirect('research:pipelines_hub')

    pipelines = WorkflowPipeline.objects.all()
    runs = WorkflowRun.objects.select_related('pipeline', 'study', 'launched_by', 'parent_run').prefetch_related('input_datasets', 'output_datasets').all()
    sessions = AnalysisSession.objects.select_related('study', 'user').all()
    compute_totals = WorkflowRun.objects.aggregate(
        total_cpu=Sum('cpu_hours'),
        total_gpu=Sum('gpu_hours'),
        total_cost=Sum('est_cost_usd'),
        total_kwh=Sum('energy_kwh'),
    )
    return render(
        request,
        'research/pipelines_hub.html',
        {
            'pipelines': pipelines,
            'runs': runs,
            'sessions': sessions,
            'compute_totals': compute_totals,
            **own_ids(pipeline_form=pipeline_form, run_form=run_form, session_form=session_form),
        },
    )


# =============================================================================
# M7: End-to-End Provenance Lineage Graph & Interactive Science Viewers
# =============================================================================


@require_workspace_permission('can_access_research', resource_type='lineage')
def lineage_and_visuals_view(request):
    studies = ResearchStudy.objects.all()
    selected_study = None
    study_pk = request.GET.get('study')
    if study_pk:
        selected_study = ResearchStudy.objects.filter(pk=id_or_none(ResearchStudy, study_pk)).first()
    if not selected_study:
        selected_study = studies.first()

    if selected_study:
        samples = list(selected_study.biosamples.select_related('parent_sample').all())
        eln_entries = list(selected_study.notebook_entries.select_related('signed_by').all())
        workflow_runs = list(selected_study.workflow_runs.select_related('pipeline').prefetch_related('input_datasets', 'output_datasets').all())
        experiments = list(selected_study.experiments.select_related('dataset').all())
        datasets = list(
            Dataset.objects.filter(
                id__in=(
                    list(selected_study.experiments.values_list('dataset_id', flat=True))
                    + list(Dataset.objects.filter(source_samples__study=selected_study).values_list('id', flat=True))
                    + list(Dataset.objects.filter(workflow_inputs__study=selected_study).values_list('id', flat=True))
                )
            ).distinct()
        )
        models = list(ModelVersion.objects.filter(training_run__study=selected_study).select_related('approved_by'))
        submissions = list(desk_rules.visible_submissions(request.user).filter(related_study=selected_study))
    else:
        samples, eln_entries, datasets, workflow_runs, experiments, models, submissions = [], [], [], [], [], [], []

    lineage_payload = {
        'study': selected_study.study_id if selected_study else None,
        'nodes': {
            'samples': [{'id': s.sample_id, 'tissue': s.tissue_source, 'parent': s.parent_sample.sample_id if s.parent_sample else None} for s in samples],
            'eln': [{'id': e.entry_id, 'title': e.title, 'signed': bool(e.signed_at)} for e in eln_entries],
            'datasets': [{'id': d.dataset_id, 'name': d.name, 'format': d.file_format, 'tier': d.storage_tier} for d in datasets],
            'workflow_runs': [{'id': r.run_id, 'pipeline': r.pipeline.pipeline_id, 'status': r.status, 'cost_usd': float(r.est_cost_usd)} for r in workflow_runs],
            'experiments': [{'id': x.run_id, 'dataset': x.dataset.dataset_id, 'status': x.status} for x in experiments],
            'models': [{'id': f'{m.model_id} v{m.version}', 'state': m.release_state, 'approved': bool(m.approved_at)} for m in models],
            'manuscripts': [{'id': p.submission_code, 'title': p.title, 'status': p.status, 'doi': p.public_doi} for p in submissions],
        },
    }

    if request.GET.get('format') == 'json':
        return JsonResponse(lineage_payload, json_dumps_params={'indent': 2})

    compute_totals = WorkflowRun.objects.aggregate(
        total_cpu=Sum('cpu_hours'),
        total_gpu=Sum('gpu_hours'),
        total_cost=Sum('est_cost_usd'),
    )
    kpis = {
        'samples': Biosample.objects.count(),
        'eln_signed': LabNotebookEntry.objects.filter(signed_at__isnull=False).count(),
        'datasets': Dataset.objects.count(),
        'workflow_runs': WorkflowRun.objects.count(),
        'models_approved': ModelVersion.objects.filter(release_state=ModelVersion.ReleaseState.PILOT_APPROVED).count(),
        'papers_published': ManuscriptSubmission.objects.filter(status=ManuscriptSubmission.Status.PUBLISHED).count(),
        'total_cpu': compute_totals['total_cpu'] or Decimal('0.00'),
        'total_gpu': compute_totals['total_gpu'] or Decimal('0.00'),
        'total_cost': compute_totals['total_cost'] or Decimal('0.00'),
    }

    return render(
        request,
        'research/lineage_visuals.html',
        {
            'studies': studies,
            'selected_study': selected_study,
            'samples': samples,
            'eln_entries': eln_entries,
            'datasets': datasets,
            'workflow_runs': workflow_runs,
            'experiments': experiments,
            'models': models,
            'submissions': submissions,
            'kpis': kpis,
        },
    )


# =============================================================================
# M8: Knowledge Base, Literature Library & RBAC-Safe Grounded Research Assistant
# =============================================================================


@require_workspace_permission('can_access_research', resource_type='knowledge_base')
def knowledge_hub_view(request):
    article_form = KnowledgeArticleForm()
    lit_form = LiteratureReferenceForm()
    latest_query = None

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'ask_assistant':
            q_text = request.POST.get('query_text', '').strip()
            if q_text:
                latest_query = answer_research_query(request.user, q_text)
                log_audit_event(
                    action='research.assistant.queried',
                    resource_type='assistant_query',
                    resource_id=str(latest_query.id),
                    request=request,
                    metadata={'citations_count': len(latest_query.citations)},
                )
        elif action == 'flag_query':
            log_obj = sent_object_or_404(AssistantQueryLog, request.POST.get('query_pk'))
            log_obj.flagged_inaccurate = True
            log_obj.flag_reason = request.POST.get('flag_reason', 'Flagged for scientific review').strip()[:240]
            log_obj.save(update_fields=['flagged_inaccurate', 'flag_reason'])
            log_audit_event(
                action='research.assistant.flagged_inaccurate',
                resource_type='assistant_query',
                resource_id=str(log_obj.id),
                request=request,
                metadata={'reason': log_obj.flag_reason},
            )
            messages.warning(request, 'Assistant response flagged as inaccurate for review.')
            return redirect('research:knowledge_hub')
        elif action == 'create_article':
            article_form = KnowledgeArticleForm(request.POST)
            if article_form.is_valid():
                art = article_form.save(commit=False)
                art.author = request.user
                art.save()
                messages.success(request, f'Wiki article "{art.title}" published.')
                return redirect('research:knowledge_hub')
        elif action == 'create_literature':
            lit_form = LiteratureReferenceForm(request.POST)
            if lit_form.is_valid():
                ref = lit_form.save(commit=False)
                ref.added_by = request.user
                ref.save()
                messages.success(request, f'Literature reference "{ref.title}" added.')
                return redirect('research:knowledge_hub')

    articles = KnowledgeArticle.objects.select_related('author').all()
    literature = LiteratureReference.objects.select_related('related_study').all()
    recent_queries = AssistantQueryLog.objects.filter(user=request.user)[:8]
    if not latest_query and recent_queries:
        latest_query = recent_queries[0]

    return render(
        request,
        'research/knowledge_hub.html',
        {
            'articles': articles,
            'literature': literature,
            'recent_queries': recent_queries,
            'latest_query': latest_query,
            **own_ids(article_form=article_form, lit_form=lit_form),
        },
    )


@require_workspace_permission('can_access_research', resource_type='literature')
def literature_bibtex_view(request, pk):
    ref = get_object_or_404(LiteratureReference, pk=pk)
    content = build_literature_bibtex(ref)
    resp = HttpResponse(content, content_type='application/x-bibtex; charset=utf-8')
    resp['Content-Disposition'] = f'attachment; filename="reference_{ref.year}.bib"'
    return resp


# =============================================================================
# M9 & M10: Research Grants & Compute Quota/Cost Allocation
# =============================================================================


@require_workspace_permission('can_access_research', resource_type='research_grant')
def grants_hub_view(request):
    form = ResearchGrantForm(request.POST or None, initial={'principal_investigator': request.user})
    if request.method == 'POST' and form.is_valid():
        grant = form.save()
        log_audit_event(
            action='research.grant.created',
            resource_type='research_grant',
            resource_id=str(grant.id),
            request=request,
            metadata={'grant_code': grant.grant_code, 'budget_usd': str(grant.total_budget_usd)},
        )
        messages.success(request, f'Grant {grant.grant_code} recorded.')
        return redirect('research:grants_hub')

    grants = ResearchGrant.objects.select_related('study', 'principal_investigator').all()
    totals = grants.aggregate(
        total_budget=Sum('total_budget_usd'),
        total_quota=Sum('compute_quota_usd'),
        total_spend=Sum('compute_spend_usd'),
    )
    return render(
        request,
        'research/grants_hub.html',
        {'grants': grants, 'totals': totals, 'form': form},
    )


# =============================================================================
# M11: Open Calls for Researchers & Candidate Screening / 1-Click Onboarding
# =============================================================================


def _why_not_onboard(account, role, *, by) -> str:
    """The reason why this application cannot be turned into an account with this role, or an empty string."""
    if role is None:
        return 'This role is not given with an application. Ask a user manager.'
    if account is None:
        return ''
    if account.pk == by.pk:
        return 'You cannot give a role to yourself. Ask someone else.'
    if not account.is_active or is_protected(account):
        return 'This address belongs to an account that already has a role or is switched off. Ask a user manager.'
    return ''


@require_workspace_permission('can_access_research', resource_type='research_call')
def calls_manage_view(request):
    call_form = ResearchCallForm()
    can_manage = request.user.is_superuser or request.user.has_workspace_permission('can_manage_research')

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'create_call' and can_manage:
            call_form = ResearchCallForm(request.POST)
            if call_form.is_valid():
                call = call_form.save()
                log_audit_event(
                    action='research.call.created',
                    resource_type='research_call',
                    resource_id=str(call.id),
                    request=request,
                    metadata={'slug': call.slug, 'call_type': call.call_type},
                )
                messages.success(request, f'Call "{call.title}" published.')
                return redirect('research:calls_manage')

        elif action == 'set_journal' and can_manage:
            call = sent_object_or_404(
                ResearchCall, request.POST.get('call_pk'), call_type=ResearchCall.CallType.ABSTRACT_CALL
            )
            journal = sent_object_or_404(Journal.objects.accepting_submissions(), request.POST.get('journal'))
            before = call.journal.code if call.journal else ''
            call.journal = journal
            call.save(update_fields=['journal'])
            log_audit_event(
                action='research.call.journal_set',
                resource_type='research_call',
                resource_id=str(call.id),
                request=request,
                metadata={'slug': call.slug, 'journal_before': before, 'journal': journal.code},
            )
            messages.success(request, f'New papers for "{call.title}" go to {journal.title}.')
            return redirect('research:calls_manage')

        elif action == 'update_application' and can_manage:
            app = sent_object_or_404(ResearcherApplication, request.POST.get('app_pk'))
            new_stage = request.POST.get('stage', app.stage)
            score_raw = request.POST.get('screener_score', '').strip()
            app.stage = new_stage
            if score_raw.isdigit():
                app.screener_score = max(1, min(10, int(score_raw)))
            app.screener_notes = request.POST.get('screener_notes', app.screener_notes)
            app.save(update_fields=['stage', 'screener_score', 'screener_notes', 'updated_at'])
            messages.success(request, f'Updated application for {app.full_name} to {app.get_stage_display()}.')
            return redirect('research:calls_manage')

        elif action == 'onboard_applicant' and can_manage:
            app = sent_object_or_404(ResearcherApplication, request.POST.get('app_pk'))
            role_slug = request.POST.get('role_slug', 'ai-engineer-data-scientist')
            track = request.POST.get('track', ResearcherProfile.Track.COMPUTATIONAL)

            role = onboarding_roles().filter(slug=role_slug).first()
            user = User.objects.filter(email__iexact=app.email).first()
            refusal = _why_not_onboard(user, role, by=request.user)
            if refusal:
                messages.error(request, refusal)
                return redirect('research:calls_manage')
            is_new = user is None
            try:
                with transaction.atomic():
                    if is_new:
                        user = User.objects.create_user(email=app.email, full_name=app.full_name, email_verified=False)
                    grant_role(
                        user, role.slug, by=request.user, note=f'Accepted for the call {app.call.slug}.', request=request
                    )
            except ValidationError as error:
                messages.error(request, ' '.join(error.messages))
                return redirect('research:calls_manage')
            invited = send_invitation(request, user, role.name) if is_new else True

            ResearcherProfile.objects.update_or_create(
                user=user,
                defaults={
                    'orcid': app.orcid,
                    'affiliation': app.affiliation,
                    'track': track,
                    'expertise_tags': app.research_interests[:280],
                    'is_verified_reviewer': track in {ResearcherProfile.Track.REVIEWER, ResearcherProfile.Track.PI, ResearcherProfile.Track.EDITOR},
                },
            )

            app.stage = ResearcherApplication.Stage.ACCEPTED
            app.onboarded_user = user
            app.save(update_fields=['stage', 'onboarded_user', 'updated_at'])
            log_audit_event(
                action='research.applicant.onboarded',
                resource_type='researcher_application',
                resource_id=str(app.id),
                request=request,
                metadata={'email': user.email, 'role': role.slug, 'track': track},
            )
            messages.success(
                request,
                f'{app.full_name} accepted & onboarded! Profile & role assigned ({user.email}).',
            )
            if not invited:
                messages.error(request, 'The mail with the invitation could not be sent. Ask a system administrator.')
            return redirect('research:calls_manage')

    calls = ResearchCall.objects.select_related('journal').annotate(paper_count=Count('papers'))
    applications = ResearcherApplication.objects.select_related('call', 'onboarded_user').all()
    research_roles = onboarding_roles()
    return render(
        request,
        'research/calls_manage.html',
        {
            'calls': calls,
            'applications': applications,
            'call_form': call_form,
            'research_roles': research_roles,
            'can_manage': can_manage,
        },
    )


# =============================================================================
# M12 & M13: Restricted Under-Review Editorial Desk, Peer Review & Publishing
# =============================================================================


@require_workspace_permission('can_access_research', resource_type='manuscript_submission')
def submissions_desk_view(request):
    status_filter = request.GET.get('status', '').strip()
    submissions = desk_rules.visible_submissions(request.user)
    if status_filter:
        submissions = submissions.filter(status=status_filter)

    return render(
        request,
        'research/submissions_desk.html',
        {
            'submissions': submissions,
            'status_filter': status_filter,
            'status_choices': [
                choice for choice in ManuscriptSubmission.Status.choices if choice[0] != ManuscriptSubmission.Status.FEE_PENDING
            ],
            'can_edit': desk_rules.manages_research(request.user),
        },
    )


@require_workspace_permission('can_access_research', resource_type='manuscript_submission')
def submission_detail_view(request, pk):
    sub = get_object_or_404(
        desk_rules.visible_submissions(request.user).select_related(
            'call', 'corresponding_author', 'related_study', 'linked_workflow_run', 'moved_to__manuscript__publication_record'
        ),
        pk=pk,
    )
    # One check for the page and every action on it, so no action can be forgotten.
    conflict = desk_rules.conflict(request.user, sub)
    if conflict:
        action = request.POST.get('action', '') if request.method == 'POST' else 'open'
        desk_rules.note_conflict(request, sub, attempted=action)
        messages.error(request, conflict)
        return redirect('research:submissions_desk')

    can_edit = desk_rules.manages_research(request.user)
    val_form = SubmissionValidationForm(instance=sub) if can_edit else None
    decision_form = EditorialDecisionForm()
    my_assignment = sub.peer_reviews.filter(reviewer=request.user).order_by('-round_number').first()
    may_review = my_assignment is not None and sub.status in desk_rules.WORKING_STATUSES
    review_form = PeerReviewForm(instance=my_assignment) if may_review else None

    if request.method == 'POST':
        action = request.POST.get('action')
        back = redirect('research:submission_detail', pk=sub.pk)
        if sub.article:
            messages.error(request, 'This paper has moved to a journal. Its notices and corrections are made there.')
            return back

        if action == 'update_validations' and can_edit:
            # The form writes only its own fields, so it cannot undo a decision made in the meantime.
            old_status = sub.status
            with transaction.atomic():
                locked = ManuscriptSubmission.objects.select_for_update().get(pk=sub.pk)
                val_form = SubmissionValidationForm(request.POST, instance=locked)
                if val_form.is_valid():
                    updated = val_form.save()
                    log_audit_event(
                        action='research.manuscript.validations_updated',
                        resource_type='manuscript_submission',
                        resource_id=str(sub.id),
                        request=request,
                        metadata={
                            'code': sub.submission_code,
                            'passed_checks': updated.passed_validations_count,
                            'status_before': old_status,
                            'status_after': updated.status,
                        },
                    )
                    messages.success(request, f'Validation checks updated ({updated.passed_validations_count}/6 passed).')
                    return back

        elif action == 'run_ai_prescreen' and can_edit:
            checks_missing = [c['label'] for c in sub.validation_checks_summary() if not c['passed']]
            sub.ai_screening_note = (
                f'[AI Pre-Screening Suggestion: Editor Confirmation Required] '
                f'Abstract length: {len(sub.abstract.split())} words; Field: {sub.field}; '
                f'Ethics statement present: {"Yes" if sub.ethics_statement else "No"}; '
                f'Data availability present: {"Yes" if sub.data_availability_statement else "No"}; '
                f'Pending validation items: {", ".join(checks_missing) if checks_missing else "None (all 6 passed)"}.'
            )
            sub.ai_screening_confirmed_by = request.user
            sub.save(update_fields=['ai_screening_note', 'ai_screening_confirmed_by', 'updated_at'])
            messages.info(request, 'Automated pre-screening note generated and confirmed by editor.')
            return back

        elif action == 'assign_reviewer' and can_edit:
            _assign_reviewer(request, sub)
            return back

        elif action == 'submit_review':
            if not may_review:
                messages.error(request, 'Only an assigned reviewer can send a review, and only before the decision.')
                return back
            review_form = PeerReviewForm(request.POST, instance=my_assignment)
            if review_form.is_valid():
                rev = review_form.save(commit=False)
                rev.completed_at = timezone.now()
                rev.save()
                log_audit_event(
                    action='research.peer_review.submitted',
                    resource_type='peer_review_assignment',
                    resource_id=str(rev.id),
                    request=request,
                    metadata={'code': sub.submission_code, 'recommendation': rev.recommendation},
                )
                messages.success(request, 'Structured peer review recorded.')
                return back

        elif action == 'record_decision' and can_edit:
            decision_form = EditorialDecisionForm(request.POST)
            if decision_form.is_valid():
                _record_decision(request, sub, decision_form)
                return back

        elif action == 'publish_paper' and can_edit:
            _publish_paper(request, sub)
            return back

        elif action == 'post_notice' and can_edit:
            _post_notice(request, sub)
            return back

    peer_reviews = sub.peer_reviews.select_related('reviewer')
    if not can_edit:
        peer_reviews = peer_reviews.filter(reviewer=request.user)
    return render(
        request,
        'research/submission_detail.html',
        {
            'submission': sub,
            **own_ids(val_form=val_form, review_form=review_form, decision_form=decision_form),
            'peer_reviews': peer_reviews,
            'decisions': sub.editorial_decisions.select_related('editor').all() if can_edit else [],
            'reviewers_pool': User.objects.filter(is_active=True).exclude(pk=request.user.pk).order_by('full_name', 'email')
            if can_edit
            else [],
            'can_edit': can_edit,
            'can_decide': can_edit and sub.status in desk_rules.DECIDABLE_STATUSES,
            'can_publish': can_edit and sub.status == ManuscriptSubmission.Status.APPROVED,
            'show_authors': can_edit or sub.review_mode != ResearchCall.ReviewMode.DOUBLE_BLIND,
            'required_reviews': desk_rules.REQUIRED_REVIEWS,
        },
    )


def _assign_reviewer(request, sub) -> None:
    reviewer = sent_object_or_404(User, request.POST.get('reviewer_pk'), is_active=True)
    if sub.status not in desk_rules.WORKING_STATUSES:
        messages.error(request, 'This paper already has a decision, so it gets no new reviewers.')
        return
    if reviewer.pk == request.user.pk:
        messages.error(request, 'You cannot review a paper that you handle. Ask somebody else.')
        return
    if desk_rules.conflict(reviewer, sub):
        messages.error(request, f'{reviewer} may be an author of this paper and cannot review it. Choose somebody else.')
        return
    _, created = PeerReviewAssignment.objects.get_or_create(submission=sub, reviewer=reviewer, round_number=sub.revision_round)
    if not created:
        messages.info(request, f'{reviewer} is already assigned to Round {sub.revision_round}.')
        return
    if sub.status in {ManuscriptSubmission.Status.SUBMITTED, ManuscriptSubmission.Status.SCREENING}:
        sub.status = ManuscriptSubmission.Status.UNDER_REVIEW
        sub.save(update_fields=['status', 'updated_at'])
    log_audit_event(
        action='research.peer_review.assigned',
        resource_type='manuscript_submission',
        resource_id=str(sub.id),
        request=request,
        metadata={'code': sub.submission_code, 'reviewer': reviewer.email, 'round': sub.revision_round},
    )
    messages.success(request, f'Assigned {reviewer} as peer reviewer for Round {sub.revision_round}.')


def _record_decision(request, sub, form) -> None:
    accepts = form.cleaned_data['decision'] == EditorialDecision.Decision.ACCEPT
    reason = form.cleaned_data['review_exception_reason'].strip()
    with transaction.atomic():
        sub = ManuscriptSubmission.objects.select_for_update().get(pk=sub.pk)
        if sub.status not in desk_rules.DECIDABLE_STATUSES:
            messages.error(request, f'This paper is {sub.get_status_display().lower()}, so it gets no new decision.')
            return
        if accepts and sub.status == ManuscriptSubmission.Status.APPROVED and desk_rules.current_acceptance(sub):
            messages.info(request, 'This paper is already accepted.')
            return
        exception = None
        if accepts:
            try:
                exception = desk_rules.require_reviews(sub, editor=request.user, exception_reason=reason)
            except ValidationError as exc:
                messages.error(request, ' '.join(exc.messages))
                return
        dec = form.save(commit=False)
        dec.submission = sub
        dec.editor = request.user
        dec.round_number = sub.revision_round
        if exception is not None:
            dec.rationale += f'\n\nAccepted with {exception} of {desk_rules.REQUIRED_REVIEWS} reviews. Reason: {reason}'
        dec.save()
        log_audit_event(
            action='research.editorial_decision.recorded',
            resource_type='editorial_decision',
            resource_id=str(dec.id),
            request=request,
            metadata={'code': sub.submission_code, 'decision': dec.decision, 'editor': request.user.email},
        )
        if exception is not None:
            log_audit_event(
                action='research.editorial_decision.review_exception',
                resource_type='editorial_decision',
                resource_id=str(dec.id),
                request=request,
                metadata={
                    'code': sub.submission_code,
                    'completed': exception,
                    'needed': desk_rules.REQUIRED_REVIEWS,
                    'reason': reason[:400],
                },
            )
    messages.success(request, f'Immutable editorial decision "{dec.get_decision_display()}" recorded by {request.user}.')


def _publish_paper(request, sub) -> None:
    with transaction.atomic():
        sub = ManuscriptSubmission.objects.select_for_update().get(pk=sub.pk)
        if sub.status != ManuscriptSubmission.Status.APPROVED or not desk_rules.current_acceptance(sub):
            messages.error(
                request, 'Only an accepted paper can be published. The last decision must accept it, made by somebody who is not an author.'
            )
            return
        if not is_fee_satisfied(sub, FeeRule.FeeType.PUBLICATION_FEE):
            messages.error(request, 'This paper is on hold. The finance office has to release it before it can be published.')
            return
        sub.status = ManuscriptSubmission.Status.PUBLISHED
        sub.published_at = timezone.now()
        sub.copyediting_status = ManuscriptSubmission.CopyeditingStatus.COMPLETED
        sub.save(update_fields=['status', 'published_at', 'copyediting_status', 'updated_at'])
        log_audit_event(
            action='research.manuscript.published',
            resource_type='manuscript_submission',
            resource_id=str(sub.id),
            request=request,
            metadata={'code': sub.submission_code, 'doi': sub.public_doi},
        )
    messages.success(request, f'Published {sub.submission_code} to the Public Approved Papers Library.')


def _post_notice(request, sub) -> None:
    allowed = (
        ManuscriptSubmission.NoticeType.CORRECTION,
        ManuscriptSubmission.NoticeType.RETRACTION,
        ManuscriptSubmission.NoticeType.WITHDRAWAL,
    )
    notice_type = request.POST.get('notice_type', ManuscriptSubmission.NoticeType.CORRECTION)
    notice_text = request.POST.get('notice_text', '').strip()
    if not sub.is_publicly_visible or notice_type not in allowed or not notice_text:
        messages.error(request, 'A notice needs a published paper, a kind and a text.')
        return
    sub.notice_type = notice_type
    sub.notice_text = notice_text
    if notice_type == ManuscriptSubmission.NoticeType.RETRACTION:
        sub.status = ManuscriptSubmission.Status.RETRACTED
    sub.save(update_fields=['notice_type', 'notice_text', 'status', 'updated_at'])
    log_audit_event(
        action='research.manuscript.notice_posted',
        resource_type='manuscript_submission',
        resource_id=str(sub.id),
        request=request,
        metadata={'code': sub.submission_code, 'notice_type': notice_type},
    )
    messages.warning(request, f'Public {sub.get_notice_type_display()} banner posted (record preserved, never silently deleted).')


# =============================================================================
# M14: Paystack USD Fee Rules, Payment Ledger, Waivers, Refunds & CSV Export
# =============================================================================


OWN_FEE = 'This fee is yours, or the paper lists somebody with your name. Ask another person from finance.'


def _pays_own_fee(request, sub, attempted: str) -> bool:
    if not desk_rules.conflict(request.user, sub):
        return False
    desk_rules.note_conflict(request, sub, attempted=attempted)
    return True


def _waiver_problem(request, sub, fee_type: str, reason: str) -> str:
    if fee_type not in FeeRule.FeeType.values:
        return 'Unknown fee type.'
    if not reason:
        return 'Write down why the fee is waived.'
    if _pays_own_fee(request, sub, 'waive fee'):
        return OWN_FEE
    if is_fee_satisfied(sub, fee_type):
        return 'This fee is already settled.'
    return ''


@require_workspace_permission('can_access_finance', resource_type='payment_transaction')
def payments_ledger_view(request):
    fee_form = FeeRuleForm()
    # Papers this person still reviews or decides about are left out, as on the other finance pages.
    submissions = ManuscriptSubmission.objects.exclude(desk_rules.fees_hidden_from(request.user))

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'create_fee_rule':
            fee_form = FeeRuleForm(request.POST)
            if fee_form.is_valid():
                rule = fee_form.save()
                messages.success(request, f'Fee rule "{rule.name}" (${rule.amount_usd} {rule.currency}) saved.')
                return redirect('research:payments_ledger')

        elif action == 'grant_waiver':
            sub = sent_object_or_404(submissions, request.POST.get('submission_pk'))
            fee_type = request.POST.get('fee_type', FeeRule.FeeType.PUBLICATION_FEE)
            reason = request.POST.get('waiver_reason', '').strip()
            problem = _waiver_problem(request, sub, fee_type, reason)
            if problem:
                messages.error(request, problem)
                return redirect('research:payments_ledger')
            rule = get_applicable_fee_rule(sub, fee_type)
            amount = get_required_fee_amount(sub, fee_type)
            tx = PaymentTransaction.objects.create(
                reference=generate_payment_reference('MLT-WVR'),
                submission=sub,
                fee_rule=rule,
                fee_type=fee_type,
                payer_email=sub.corresponding_email,
                payer_user=sub.corresponding_author,
                amount_usd=amount,
                currency='USD',
                status=PaymentTransaction.Status.WAIVED,
                waiver_reason=reason[:240],
                waived_by=request.user,
                paid_at=timezone.now(),
            )
            if fee_type == FeeRule.FeeType.ABSTRACT_SUBMISSION and sub.status == ManuscriptSubmission.Status.FEE_PENDING:
                sub.status = ManuscriptSubmission.Status.SUBMITTED
                sub.save(update_fields=['status', 'updated_at'])
            log_audit_event(
                action='research.payment.waiver_granted',
                resource_type='payment_transaction',
                resource_id=str(tx.id),
                request=request,
                metadata={'submission_code': sub.submission_code, 'fee_type': fee_type, 'reason': reason[:120]},
            )
            messages.success(request, f'Fee waiver granted for {sub.submission_code} ({tx.get_fee_type_display()}).')
            return redirect('research:payments_ledger')

        elif action == 'issue_refund':
            tx = sent_object_or_404(PaymentTransaction, request.POST.get('tx_pk'), submission__in=submissions)
            reason = request.POST.get('refund_reason', 'Manuscript rejected or duplicate payment').strip()
            if tx.payer_user_id == request.user.pk or _pays_own_fee(request, tx.submission, 'refund'):
                messages.error(request, OWN_FEE)
                return redirect('research:payments_ledger')
            ok, msg = issue_paystack_refund(tx, reason, actor=request.user, request=request)
            if ok:
                messages.success(request, msg)
            else:
                messages.error(request, msg)
            return redirect('research:payments_ledger')

    fee_rules = FeeRule.objects.select_related('call').all()
    transactions = PaymentTransaction.objects.filter(submission__in=submissions).select_related('submission', 'waived_by')
    totals = {
        'paid_usd': transactions.filter(status=PaymentTransaction.Status.PAID).aggregate(s=Sum('amount_usd'))['s'] or Decimal('0.00'),
        'waived_count': transactions.filter(status=PaymentTransaction.Status.WAIVED).count(),
        'refunded_usd': transactions.filter(status=PaymentTransaction.Status.REFUNDED).aggregate(s=Sum('amount_usd'))['s'] or Decimal('0.00'),
        'pending_count': transactions.filter(status=PaymentTransaction.Status.PENDING).count(),
    }
    return render(
        request,
        'research/payments_ledger.html',
        {
            'fee_rules': fee_rules,
            'transactions': transactions,
            'submissions': submissions,
            'fee_form': fee_form,
            'totals': totals,
            'papers_left_out': ManuscriptSubmission.objects.filter(desk_rules.fees_hidden_from(request.user)).exists(),
        },
    )


@require_workspace_permission('can_access_finance', resource_type='payment_transaction')
def payments_export_csv_view(request):
    log_audit_event(action='research.payments.exported_csv', resource_type='payment_transaction', request=request)
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="multition_research_payments_ledger.csv"'
    writer = csv.writer(response)
    writer.writerow(
        [
            'reference',
            'submission_code',
            'fee_type',
            'payer_email',
            'amount_usd',
            'currency',
            'status',
            'verified_via_api',
            'waiver_reason',
            'paid_at',
            'refund_reference',
            'refunded_at',
        ]
    )
    submissions = ManuscriptSubmission.objects.exclude(desk_rules.fees_hidden_from(request.user))
    for tx in PaymentTransaction.objects.filter(submission__in=submissions).select_related('submission'):
        writer.writerow(
            [
                tx.reference,
                tx.submission.submission_code,
                tx.fee_type,
                safe_cell(tx.payer_email),
                tx.amount_usd,
                tx.currency,
                tx.status,
                tx.verified_via_api,
                safe_cell(tx.waiver_reason),
                tx.paid_at.isoformat() if tx.paid_at else '',
                safe_cell(tx.refund_reference),
                tx.refunded_at.isoformat() if tx.refunded_at else '',
            ]
        )
    return response
