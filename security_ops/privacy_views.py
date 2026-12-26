"""Data Protection Officer workspace: log, verify, export, erase and close data subject requests."""

from __future__ import annotations

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from accounts.audit import log_audit_event
from accounts.permissions import require_workspace_permission
from security_ops.models import DataSubjectRequest
from security_ops.privacy import collect_personal_data, needs_another_officer, plan_or_execute_erasure, store_export

PERMISSION = 'can_manage_users'
ANOTHER_OFFICER = (
    'This person writes, reviews or edits papers, and so do you. To keep reviews anonymous, a colleague who does not '
    'has to handle the export.'
)


@require_workspace_permission(PERMISSION, resource_type='privacy')
def dsr_list_view(request):
    if request.method == 'POST':
        email = (request.POST.get('subject_email') or '').strip().lower()
        request_type = request.POST.get('request_type', '')
        if not email or request_type not in DataSubjectRequest.RequestType.values:
            messages.error(request, 'Enter the requester email and the type of request.')
            return redirect('security_ops:dsr_list')
        dsr = DataSubjectRequest.objects.create(
            subject_email=email,
            request_type=request_type,
            notes=(request.POST.get('notes') or '').strip(),
            handled_by=request.user,
        )
        log_audit_event(
            action='privacy.dsr.received',
            resource_type='data_subject_request',
            resource_id=dsr.reference,
            actor=request.user,
            request=request,
            metadata={'type': dsr.request_type},
        )
        messages.success(request, f'Request {dsr.reference} logged. Respond by {dsr.due_at:%d %b %Y}.')
        return redirect('security_ops:dsr_detail', pk=dsr.pk)

    status = request.GET.get('status', 'open')
    qs = DataSubjectRequest.objects.select_related('handled_by')
    if status == 'open':
        qs = qs.filter(status__in=[DataSubjectRequest.Status.RECEIVED, DataSubjectRequest.Status.IDENTITY_VERIFIED])
    return render(
        request,
        'security_ops/dsr_list.html',
        {
            'requests': qs[:200],
            'status_filter': status,
            'request_types': DataSubjectRequest.RequestType.choices,
            'overdue_count': sum(1 for r in DataSubjectRequest.objects.filter(status__in=['received', 'identity_verified']) if r.is_overdue),
        },
    )


@require_workspace_permission(PERMISSION, resource_type='privacy')
def dsr_detail_view(request, pk):
    dsr = get_object_or_404(DataSubjectRequest, pk=pk)

    if request.method == 'POST':
        action = request.POST.get('action', '')
        notes = (request.POST.get('notes') or '').strip()

        if action == 'verify_identity' and dsr.status == DataSubjectRequest.Status.RECEIVED:
            if not notes:
                messages.error(request, 'Record how the requester proved their identity.')
                return redirect('security_ops:dsr_detail', pk=dsr.pk)
            dsr.status = DataSubjectRequest.Status.IDENTITY_VERIFIED
            dsr.identity_check_notes = notes
            dsr.handled_by = request.user
            dsr.save(update_fields=['status', 'identity_check_notes', 'handled_by', 'updated_at'])
            messages.success(request, 'Identity verified. You can now export or erase.')

        elif action == 'generate_export':
            if dsr.status != DataSubjectRequest.Status.IDENTITY_VERIFIED:
                messages.error(request, 'Verify the requester identity before releasing any personal data.')
                return redirect('security_ops:dsr_detail', pk=dsr.pk)
            if needs_another_officer(request.user, dsr.subject_email):
                messages.error(request, ANOTHER_OFFICER)
                return redirect('security_ops:dsr_detail', pk=dsr.pk)
            data = store_export(dsr)
            log_audit_event(
                action='privacy.dsr.export_generated',
                resource_type='data_subject_request',
                resource_id=dsr.reference,
                actor=request.user,
                request=request,
                metadata={'sections': sorted(data['sections']), 'sha256': dsr.export_sha256[:16]},
            )
            messages.success(request, 'Export generated. Send it to the requester through a secure channel.')

        elif action == 'execute_erasure':
            if dsr.request_type != DataSubjectRequest.RequestType.ERASURE:
                messages.error(request, 'This request is not an erasure request.')
            elif dsr.status != DataSubjectRequest.Status.IDENTITY_VERIFIED:
                messages.error(request, 'Verify the requester identity before erasing anything.')
            elif (request.POST.get('confirm_email') or '').strip().lower() != dsr.subject_email:
                messages.error(request, 'Type the requester email exactly to confirm erasure.')
            else:
                plan = plan_or_execute_erasure(dsr.subject_email, execute=True)
                if plan.blocked_reason:
                    messages.error(request, plan.blocked_reason)
                else:
                    dsr.erasure_summary = plan.as_dict()
                    dsr.status = DataSubjectRequest.Status.COMPLETED
                    dsr.completed_at = timezone.now()
                    dsr.handled_by = request.user
                    dsr.save(update_fields=['erasure_summary', 'status', 'completed_at', 'handled_by', 'updated_at'])
                    log_audit_event(
                        action='privacy.dsr.erasure_executed',
                        resource_type='data_subject_request',
                        resource_id=dsr.reference,
                        actor=request.user,
                        request=request,
                        metadata={'delete': plan.delete, 'anonymize': plan.anonymize, 'retain': list(plan.retain)},
                    )
                    messages.success(request, 'Erasure completed. Retained records are listed with their legal basis.')

        elif action in {'complete', 'reject'} and dsr.is_open:
            if not notes:
                messages.error(request, 'Add a note explaining the outcome.')
                return redirect('security_ops:dsr_detail', pk=dsr.pk)
            dsr.status = DataSubjectRequest.Status.COMPLETED if action == 'complete' else DataSubjectRequest.Status.REJECTED
            dsr.notes = f'{dsr.notes}\n[{timezone.now():%Y-%m-%d}] {notes}'.strip()
            dsr.completed_at = timezone.now()
            dsr.handled_by = request.user
            dsr.save(update_fields=['status', 'notes', 'completed_at', 'handled_by', 'updated_at'])
            log_audit_event(
                action=f'privacy.dsr.{action}d' if action == 'complete' else 'privacy.dsr.rejected',
                resource_type='data_subject_request',
                resource_id=dsr.reference,
                actor=request.user,
                request=request,
            )
            messages.success(request, f'Request {dsr.reference} closed.')

        return redirect('security_ops:dsr_detail', pk=dsr.pk)

    data = collect_personal_data(dsr.subject_email)
    erasure_plan = plan_or_execute_erasure(dsr.subject_email) if dsr.request_type == DataSubjectRequest.RequestType.ERASURE else None
    return render(
        request,
        'security_ops/dsr_detail.html',
        {
            'dsr': dsr,
            'inventory': [(key, section['label'], len(section['records'])) for key, section in data['sections'].items()],
            'has_account': data['has_account'],
            'erasure_plan': erasure_plan,
        },
    )


@require_workspace_permission(PERMISSION, resource_type='privacy')
def dsr_export_download_view(request, pk):
    dsr = get_object_or_404(DataSubjectRequest, pk=pk)
    if not dsr.export_file:
        raise Http404('No export available (it may have expired).')
    if needs_another_officer(request.user, dsr.subject_email):
        raise PermissionDenied(ANOTHER_OFFICER)
    log_audit_event(
        action='privacy.dsr.export_downloaded',
        resource_type='data_subject_request',
        resource_id=dsr.reference,
        actor=request.user,
        request=request,
    )
    return FileResponse(dsr.export_file.open('rb'), as_attachment=True, filename=f'{dsr.reference}-personal-data.zip')
