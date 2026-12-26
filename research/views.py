import csv
from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Sum
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from accounts.audit import log_audit_event
from accounts.permissions import require_workspace_permission
from multition.csv_cells import safe_cell
from multition.form_ids import own_ids
from multition.query_values import sent_object_or_404
from payments.fee_rules import is_finance
from research.desk_rules import visible_submissions
from research.forms import (
    DatasetChecklistForm,
    DatasetForm,
    EvaluationReportForm,
    ExperimentRunForm,
    ModelVersionForm,
    PartnerOrganizationForm,
    PartnerStudyAccessForm,
    PublicationForm,
    ResearchStudyForm,
)
from research.institute_forms import DatasetFileForm, ModelMonitoringSnapshotForm
from research.models import (
    AnalysisSession,
    Biosample,
    DataAccessRequest,
    Dataset,
    ExperimentRun,
    KnowledgeArticle,
    LabNotebookEntry,
    ManuscriptSubmission,
    ModelVersion,
    PartnerOrganization,
    PartnerReviewNote,
    PartnerStudyAccess,
    PaymentTransaction,
    Publication,
    ReferenceDataAsset,
    ResearchCall,
    ResearchGrant,
    ResearchStudy,
    WorkflowPipeline,
    WorkflowRun,
)
from research.release_rules import (
    OwnWork,
    may_sign_evaluation,
    own_part,
    set_leakage_check,
    sign_evaluation,
    was_approved,
)


def build_model_card_payload(model_version: ModelVersion) -> dict:
    """Serialize a complete Model Card + linked Evaluation Reports for JSON export or partner review."""
    reports = []
    for rep in model_version.evaluation_reports.select_related('reviewer').all():
        reports.append(
            {
                'id': rep.id,
                'test_protocol': rep.test_protocol,
                'cohort_description': rep.cohort_description,
                'structured_metrics': {
                    'roc_auc': float(rep.roc_auc) if rep.roc_auc is not None else None,
                    'pr_auc': float(rep.pr_auc) if rep.pr_auc is not None else None,
                    'sensitivity': float(rep.sensitivity) if rep.sensitivity is not None else None,
                    'specificity': float(rep.specificity) if rep.specificity is not None else None,
                    'f1_score': float(rep.f1_score) if rep.f1_score is not None else None,
                    'brier_score': float(rep.brier_score) if rep.brier_score is not None else None,
                    'ece_calibration': float(rep.ece_calibration) if rep.ece_calibration is not None else None,
                },
                'metrics': rep.metrics,
                'subgroup_audit_passed': rep.subgroup_audit_passed,
                'calibration_notes': rep.calibration_notes,
                'confidence_intervals': rep.confidence_intervals,
                'subgroup_results': rep.subgroup_results,
                'failure_analysis': rep.failure_analysis,
                'limitations': rep.limitations,
                'reviewer': str(rep.reviewer) if rep.reviewer else '',
                'signed_off_at': rep.signed_off_at.isoformat() if rep.signed_off_at else None,
            }
        )

    training_run = None
    if model_version.training_run:
        run = model_version.training_run
        training_run = {
            'run_id': run.run_id,
            'study_id': run.study.study_id,
            'dataset_id': run.dataset.dataset_id,
            'dataset_version': run.dataset_version,
            'code_commit': run.code_commit,
            'random_seed': run.random_seed,
            'split_strategy': run.split_strategy,
            'environment_spec': run.environment_spec,
        }

    return {
        'schema': 'multition.model_card.v1',
        'model_id': model_version.model_id,
        'version': model_version.version,
        'product_line': model_version.product_line,
        'model_family': model_version.model_family,
        'architecture': model_version.architecture,
        'serving_endpoint': model_version.serving_endpoint,
        'release_state': model_version.release_state,
        'release_state_label': model_version.get_release_state_display(),
        'completeness_percent': model_version.model_card_completeness,
        'leakage_check_passed': model_version.leakage_check_passed,
        'approved_by': str(model_version.approved_by) if model_version.approved_by else None,
        'approved_at': model_version.approved_at.isoformat() if model_version.approved_at else None,
        'artifact_reference': model_version.artifact_reference,
        'artifact_checksum_sha256': model_version.artifact_checksum,
        'intended_use': model_version.intended_use,
        'prohibited_use': model_version.prohibited_use,
        'known_limitations': model_version.known_limitations,
        'evaluation_summary': model_version.evaluation_summary,
        'training_run': training_run,
        'evaluation_reports': reports,
        'exported_at': timezone.now().isoformat(),
    }


@require_workspace_permission('can_access_research', resource_type='research')
def research_overview_view(request):
    compute_cost = WorkflowRun.objects.aggregate(total=Sum('est_cost_usd'))['total'] or Decimal('0.00')
    shows_payments = is_finance(request.user)
    payments_usd = shows_payments and (
        PaymentTransaction.objects.filter(status=PaymentTransaction.Status.PAID).aggregate(total=Sum('amount_usd'))['total']
        or Decimal('0.00')
    )
    return render(
        request,
        'research/overview.html',
        {
            'studies': ResearchStudy.objects.select_related('principal_investigator')[:5],
            'datasets': Dataset.objects.select_related('data_owner')[:5],
            'experiments': ExperimentRun.objects.select_related('study', 'dataset', 'created_by')[:5],
            'models': ModelVersion.objects.select_related('owner', 'training_run', 'approved_by')[:5],
            'recent_runs': WorkflowRun.objects.select_related('pipeline', 'study')[:5],
            'recent_submissions': visible_submissions(request.user).select_related('call')[:5],
            'publications': Publication.objects.select_related('related_study')[:5],
            'shows_payments': shows_payments,
            'counts': {
                'studies': ResearchStudy.objects.count(),
                'datasets': Dataset.objects.count(),
                'experiments': ExperimentRun.objects.count(),
                'models': ModelVersion.objects.count(),
                'publications': Publication.objects.count(),
                'samples': Biosample.objects.count(),
                'eln_signed': LabNotebookEntry.objects.filter(signed_at__isnull=False).count(),
                'pipelines': WorkflowPipeline.objects.count(),
                'workflow_runs': WorkflowRun.objects.count(),
                'sessions_running': AnalysisSession.objects.filter(status=AnalysisSession.Status.RUNNING).count(),
                'pending_dars': DataAccessRequest.objects.filter(status=DataAccessRequest.Status.PENDING).count(),
                'references': ReferenceDataAsset.objects.count(),
                'wiki_articles': KnowledgeArticle.objects.count(),
                'active_grants': ResearchGrant.objects.filter(status=ResearchGrant.Status.ACTIVE).count(),
                'open_calls': ResearchCall.objects.filter(is_open=True).count(),
                'under_review_papers': ManuscriptSubmission.objects.exclude(
                    status__in=[
                        ManuscriptSubmission.Status.PUBLISHED,
                        ManuscriptSubmission.Status.REJECTED,
                        ManuscriptSubmission.Status.FEE_PENDING,
                    ]
                ).count(),
                'published_papers': ManuscriptSubmission.objects.filter(
                    status=ManuscriptSubmission.Status.PUBLISHED
                ).count(),
                'compute_cost_usd': compute_cost,
                'payments_usd': payments_usd,
            },
        },
    )


@require_workspace_permission('can_access_research', resource_type='research_study')
def studies_list_view(request):
    studies = ResearchStudy.objects.select_related('principal_investigator').all()
    form = ResearchStudyForm(request.POST or None, initial={'principal_investigator': request.user})
    if request.method == 'POST' and form.is_valid():
        study = form.save()
        log_audit_event(
            action='research.study.created',
            resource_type='research_study',
            resource_id=str(study.id),
            request=request,
            metadata={'study_id': study.study_id},
        )
        messages.success(request, f'Study {study.study_id} registered.')
        return redirect('research:study_detail', pk=study.pk)

    return render(request, 'research/studies_list.html', {'studies': studies, 'form': form})


@require_workspace_permission('can_access_research', resource_type='research_study')
def study_detail_view(request, pk):
    study = get_object_or_404(ResearchStudy.objects.select_related('principal_investigator'), pk=pk)
    experiments = study.experiments.select_related('dataset', 'created_by').all()
    publications = study.publications.all()
    partner_reviews = study.partner_reviews.select_related('author', 'organization', 'model_version').all()
    return render(
        request,
        'research/study_detail.html',
        {
            'study': study,
            'experiments': experiments,
            'publications': publications,
            'partner_reviews': partner_reviews,
        },
    )


@require_workspace_permission('can_access_research', resource_type='dataset')
def datasets_list_view(request):
    datasets = Dataset.objects.select_related('data_owner').all()
    form = DatasetForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        ds = form.save(commit=False)
        ds.data_owner = request.user
        ds.save()
        log_audit_event(
            action='research.dataset.registered',
            resource_type='dataset',
            resource_id=str(ds.id),
            request=request,
            metadata={'dataset_id': ds.dataset_id, 'access_class': ds.access_class},
        )
        messages.success(request, f'Dataset metadata {ds.dataset_id} added to catalogue.')
        return redirect('research:dataset_detail', pk=ds.pk)

    return render(request, 'research/datasets_list.html', {'datasets': datasets, 'form': form})


@require_workspace_permission('can_access_research', resource_type='dataset')
def dataset_detail_view(request, pk):
    dataset = get_object_or_404(Dataset.objects.select_related('data_owner'), pk=pk)
    action = request.POST.get('action', '') if request.method == 'POST' else ''
    form = DatasetChecklistForm(request.POST if (request.method == 'POST' and action != 'add_file') else None, instance=dataset)
    file_form = DatasetFileForm(request.POST if (request.method == 'POST' and action == 'add_file') else None)

    if request.method == 'POST' and action == 'add_file' and file_form.is_valid():
        df = file_form.save(commit=False)
        df.dataset = dataset
        df.uploaded_by = request.user
        df.save()
        log_audit_event(
            action='research.dataset_file.registered',
            resource_type='dataset_file',
            resource_id=str(df.id),
            request=request,
            metadata={'dataset_id': dataset.dataset_id, 'filename': df.filename, 'sha256': df.checksum_sha256[:16]},
        )
        messages.success(request, f'File {df.filename} registered with SHA-256 verification.')
        return redirect('research:dataset_detail', pk=dataset.pk)
    elif request.method == 'POST' and action != 'add_file' and form.is_valid():
        form.save()
        log_audit_event(
            action='research.dataset.statement_updated',
            resource_type='dataset',
            resource_id=str(dataset.id),
            request=request,
            metadata={'dataset_id': dataset.dataset_id, 'readiness_score': dataset.readiness_score},
        )
        messages.success(request, f'Dataset Statement checklist updated ({dataset.readiness_score}% ready).')
        return redirect('research:dataset_detail', pk=dataset.pk)

    experiments = dataset.experiments.select_related('study', 'created_by').all()
    dataset_files = dataset.files.select_related('uploaded_by').all()
    access_requests = dataset.access_requests.select_related('requester', 'study', 'reviewed_by').all()
    return render(
        request,
        'research/dataset_detail.html',
        {
            'dataset': dataset,
            'form': form,
            'file_form': file_form,
            'dataset_files': dataset_files,
            'access_requests': access_requests,
            'experiments': experiments,
        },
    )


@require_workspace_permission('can_access_research', resource_type='dataset')
def datasets_export_csv_view(request):
    log_audit_event(
        action='research.dataset.exported_csv',
        resource_type='dataset',
        request=request,
    )
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="multition_dataset_catalogue.csv"'
    writer = csv.writer(response)
    writer.writerow(
        [
            'dataset_id',
            'name',
            'source',
            'modality',
            'record_count',
            'access_class',
            'license_terms',
            'permission_status',
            'deidentified_confirmed',
            'irb_ethics_verified',
            'dua_signed',
            'patient_split_enforced',
            'subgroup_representation_documented',
            'readiness_score_pct',
        ]
    )
    for ds in Dataset.objects.all():
        writer.writerow(
            [
                *map(safe_cell, (ds.dataset_id, ds.name, ds.source, ds.modality)),
                ds.record_count or '',
                ds.access_class,
                safe_cell(ds.license_terms),
                safe_cell(ds.permission_status),
                ds.deidentified_confirmed,
                ds.irb_ethics_verified,
                ds.dua_signed,
                ds.patient_split_enforced,
                ds.subgroup_representation_documented,
                ds.readiness_score,
            ]
        )
    return response


@require_workspace_permission('can_access_research', resource_type='dataset')
def dataset_statement_json_view(request, pk):
    ds = get_object_or_404(Dataset.objects.select_related('data_owner'), pk=pk)
    log_audit_event(
        action='research.dataset.exported_json',
        resource_type='dataset',
        resource_id=str(ds.id),
        request=request,
        metadata={'dataset_id': ds.dataset_id},
    )
    payload = {
        'schema': 'multition.dataset_statement.v1',
        'dataset_id': ds.dataset_id,
        'name': ds.name,
        'source': ds.source,
        'modality': ds.modality,
        'record_count': ds.record_count,
        'size_description': ds.size_description,
        'license_terms': ds.license_terms,
        'permission_status': ds.permission_status,
        'collection_period': ds.collection_period,
        'access_class': ds.access_class,
        'storage_reference': ds.storage_reference,
        'label_schema': ds.label_schema,
        'quality_notes': ds.quality_notes,
        'provenance_notes': ds.provenance_notes,
        'bias_risks_notes': ds.bias_risks_notes,
        'governance_checklist': {
            'deidentified_confirmed': ds.deidentified_confirmed,
            'irb_ethics_verified': ds.irb_ethics_verified,
            'dua_signed': ds.dua_signed,
            'patient_split_enforced': ds.patient_split_enforced,
            'subgroup_representation_documented': ds.subgroup_representation_documented,
            'readiness_score_pct': ds.readiness_score,
        },
        'exported_at': timezone.now().isoformat(),
    }
    response = JsonResponse(payload, json_dumps_params={'indent': 2})
    response['Content-Disposition'] = f'attachment; filename="{ds.dataset_id}_statement.json"'
    return response


@require_workspace_permission('can_access_research', resource_type='experiment')
def experiments_list_view(request):
    experiments = ExperimentRun.objects.select_related('study', 'dataset', 'created_by').all()
    form = ExperimentRunForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        exp = form.save(commit=False)
        exp.created_by = request.user
        exp.save()
        log_audit_event(
            action='research.experiment.logged',
            resource_type='experiment',
            resource_id=str(exp.id),
            request=request,
            metadata={'run_id': exp.run_id, 'study_id': exp.study.study_id},
        )
        messages.success(request, f'Experiment run {exp.run_id} recorded.')
        return redirect('research:experiments_list')

    return render(request, 'research/experiments_list.html', {'experiments': experiments, 'form': form})


@require_workspace_permission('can_access_research', resource_type='model_version')
def models_list_view(request):
    models = ModelVersion.objects.select_related('owner', 'training_run').all()
    form = ModelVersionForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        mv = form.save(commit=False)
        mv.owner = request.user
        mv.save()
        log_audit_event(
            action='research.model.registered',
            resource_type='model_version',
            resource_id=str(mv.id),
            request=request,
            metadata={'model_id': mv.model_id, 'version': mv.version, 'state': mv.release_state},
        )
        messages.success(request, f'Model version {mv.model_id} v{mv.version} registered.')
        return redirect('research:model_detail', pk=mv.pk)

    return render(request, 'research/models_list.html', {'models': models, 'form': form})


@require_workspace_permission('can_access_research', resource_type='model_version')
def model_detail_view(request, pk):
    model_version = get_object_or_404(
        ModelVersion.objects.select_related('owner', 'approved_by', 'training_run', 'training_run__dataset', 'training_run__study'),
        pk=pk,
    )
    action = request.POST.get('action', '') if request.method == 'POST' else ''
    eval_form = EvaluationReportForm(request.POST if (request.method == 'POST' and action in {'', 'add_eval'}) else None)
    monitor_form = ModelMonitoringSnapshotForm(request.POST if (request.method == 'POST' and action == 'log_monitoring') else None)

    if request.method == 'POST':
        if action == 'toggle_leakage':
            try:
                set_leakage_check(model_version, not model_version.leakage_check_passed, by=request.user)
            except ValidationError as exc:
                messages.error(request, exc.messages[0])
                return redirect('research:model_detail', pk=model_version.pk)
            log_audit_event(
                action='research.model.leakage_check_toggled',
                resource_type='model_version',
                resource_id=str(model_version.id),
                request=request,
                metadata={'leakage_check_passed': model_version.leakage_check_passed},
            )
            messages.info(request, f'Data leakage check marked {"Passed" if model_version.leakage_check_passed else "Pending"}.')
            return redirect('research:model_detail', pk=model_version.pk)

        elif action == 'approve_model':
            can_approve = request.user.is_superuser or request.user.has_workspace_permission('can_manage_research')
            if not can_approve:
                messages.error(request, 'Only authorized Research Leads or Approvers may sign off model releases.')
                return redirect('research:model_detail', pk=model_version.pk)
            try:
                model_version.approve_for_release(request.user)
                log_audit_event(
                    action='research.model.release_approved',
                    resource_type='model_version',
                    resource_id=str(model_version.id),
                    request=request,
                    metadata={'model_id': model_version.model_id, 'version': model_version.version, 'approver': request.user.email},
                )
                messages.success(request, f'Model {model_version} approved for controlled pilot release by {request.user}.')
            except OwnWork as exc:
                log_audit_event(
                    action='research.model.own_approval_blocked',
                    resource_type='model_version',
                    resource_id=str(model_version.id),
                    outcome='denied',
                    request=request,
                )
                messages.error(request, exc.messages[0])
            except ValidationError as exc:
                messages.error(request, f'Responsible AI Gate Blocked: {" ".join(exc.messages)}')
            return redirect('research:model_detail', pk=model_version.pk)

        elif action == 'sign_eval':
            try:
                report = get_object_or_404(model_version.evaluation_reports, pk=request.POST.get('report', ''))
            except (ValueError, ValidationError):
                raise Http404 from None
            try:
                sign_evaluation(report, by=request.user)
            except ValidationError as exc:
                messages.error(request, exc.messages[0])
                return redirect('research:model_detail', pk=model_version.pk)
            log_audit_event(
                action='research.evaluation.signed',
                resource_type='model_version',
                resource_id=str(model_version.id),
                request=request,
                metadata={'protocol': report.test_protocol},
            )
            messages.success(request, 'Evaluation report signed.')
            return redirect('research:model_detail', pk=model_version.pk)

        elif action == 'log_monitoring' and monitor_form.is_valid():
            snap = monitor_form.save(commit=False)
            snap.model_version = model_version
            snap.save()
            log_audit_event(
                action='research.model.monitoring_logged',
                resource_type='model_version',
                resource_id=str(model_version.id),
                request=request,
                metadata={'drift': str(snap.input_drift_score), 'alert': snap.alert_triggered},
            )
            messages.success(request, 'Model monitoring snapshot recorded.')
            return redirect('research:model_detail', pk=model_version.pk)

        elif action in {'', 'add_eval'} and eval_form.is_valid():
            report = eval_form.save(commit=False)
            report.model_version = model_version
            if may_sign_evaluation(model_version, request.user):
                report.reviewer, report.signed_off_at = request.user, timezone.now()
            report.save()
            log_audit_event(
                action='research.evaluation.recorded',
                resource_type='model_version',
                resource_id=str(model_version.id),
                request=request,
                metadata={
                    'protocol': report.test_protocol,
                    'subgroup_audit_passed': report.subgroup_audit_passed,
                    'signed': bool(report.signed_off_at),
                },
            )
            messages.success(
                request,
                'Evaluation report signed off and attached to Model Card.' if report.signed_off_at
                else 'Evaluation report saved without a signature. A person who does not own the model has to sign it.',
            )
            return redirect('research:model_detail', pk=model_version.pk)

    reports = model_version.evaluation_reports.select_related('reviewer').all()
    partner_reviews = model_version.partner_reviews.select_related('author', 'organization').all()
    monitoring_snapshots = model_version.monitoring_snapshots.all()[:10]
    return render(
        request,
        'research/model_detail.html',
        {
            'model_version': model_version,
            'reports': reports,
            'partner_reviews': partner_reviews,
            'monitoring_snapshots': monitoring_snapshots,
            'approval_blockers': model_version.approval_blockers(),
            'own_part': own_part(model_version, request.user),
            'is_fixed': was_approved(model_version),
            'may_sign': may_sign_evaluation(model_version, request.user),
            'eval_form': eval_form,
            'monitor_form': monitor_form,
        },
    )


@require_workspace_permission('can_access_research', resource_type='model_version')
def model_card_json_view(request, pk):
    model_version = get_object_or_404(
        ModelVersion.objects.select_related('owner', 'training_run', 'training_run__dataset', 'training_run__study'),
        pk=pk,
    )
    log_audit_event(
        action='research.model_card.exported_json',
        resource_type='model_version',
        resource_id=str(model_version.id),
        request=request,
        metadata={'model_id': model_version.model_id, 'version': model_version.version},
    )
    payload = build_model_card_payload(model_version)
    response = JsonResponse(payload, json_dumps_params={'indent': 2})
    response['Content-Disposition'] = (
        f'attachment; filename="{model_version.model_id}_v{model_version.version}_model_card.json"'
    )
    return response


@require_workspace_permission('can_access_research', resource_type='publication')
def publications_list_view(request):
    publications = Publication.objects.select_related('related_study').all()
    form = PublicationForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        pub = form.save()
        log_audit_event(
            action='research.publication.recorded',
            resource_type='publication',
            resource_id=str(pub.id),
            request=request,
            metadata={'status': pub.submission_status, 'is_public': pub.is_public},
        )
        messages.success(request, 'Publication record saved.')
        return redirect('research:publications_list')

    return render(request, 'research/publications_list.html', {'publications': publications, 'form': form})


@require_workspace_permission('can_manage_research', resource_type='partner_access')
def partner_access_manage_view(request):
    org_form = PartnerOrganizationForm()
    grant_form = PartnerStudyAccessForm()

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'create_org':
            org_form = PartnerOrganizationForm(request.POST)
            if org_form.is_valid():
                org = org_form.save()
                log_audit_event(
                    action='partner.organization.created',
                    resource_type='partner_organization',
                    resource_id=str(org.id),
                    request=request,
                    metadata={'name': org.name},
                )
                messages.success(request, f'Partner organization "{org.name}" registered.')
                return redirect('research:partner_access_manage')

        elif action == 'grant_access':
            grant_form = PartnerStudyAccessForm(request.POST)
            if grant_form.is_valid():
                grant = grant_form.save(commit=False)
                grant.granted_by = request.user
                grant.save()
                log_audit_event(
                    action='partner.access.granted',
                    resource_type='partner_access',
                    resource_id=str(grant.id),
                    request=request,
                    metadata={
                        'partner_email': grant.partner_user.email,
                        'study_id': grant.study.study_id,
                    },
                )
                messages.success(request, f'Scoped partner access granted to {grant.partner_user.email} for {grant.study.study_id}.')
                return redirect('research:partner_access_manage')

        elif action == 'toggle_grant':
            grant_id = request.POST.get('grant_id')
            grant = sent_object_or_404(PartnerStudyAccess, grant_id)
            grant.is_active = not grant.is_active
            grant.save(update_fields=['is_active'])
            log_audit_event(
                action='partner.access.toggled',
                resource_type='partner_access',
                resource_id=str(grant.id),
                request=request,
                metadata={'is_active': grant.is_active, 'study_id': grant.study.study_id},
            )
            messages.info(request, f'Partner access {"activated" if grant.is_active else "revoked"}.')
            return redirect('research:partner_access_manage')

    organizations = PartnerOrganization.objects.all()
    grants = PartnerStudyAccess.objects.select_related('organization', 'partner_user', 'study', 'granted_by').all()
    recent_reviews = PartnerReviewNote.objects.select_related('study', 'model_version', 'organization', 'author')[:20]
    return render(
        request,
        'research/partner_access_manage.html',
        {
            'organizations': organizations,
            'grants': grants,
            'recent_reviews': recent_reviews,
            **own_ids(org_form=org_form, grant_form=grant_form),
        },
    )

