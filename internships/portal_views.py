"""Authenticated Role-Based Portal Views for the Multition Internship Management System (IMS)."""

from __future__ import annotations

import os
from datetime import timedelta
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count, Q
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from accounts.profile_media import ProfilePhotoForm
from internships.profiles import public_page_status
from accounts.audit import log_audit_event
from accounts.email_verification import require_verified_email, send_verification_email
from accounts.models import User
from internships.forms import (
    AttendanceRecordForm,
    InternProjectForm,
    InternshipApplicationForm,
    InternshipOfferForm,
    InternshipOpportunityForm,
    InternshipProfileForm,
    InternTaskForm,
    InterviewScheduleForm,
    LearningResourceForm,
    LeaveRequestForm,
    MentoringSessionForm,
    ProjectMilestoneForm,
    WeeklyReportForm,
    WorkSubmissionForm,
)
from internships.models import (
    ApplicationDocument,
    ApplicationReview,
    AttendanceRecord,
    CertificateTemplate,
    EvaluationCriterion,
    InternEvaluation,
    InternProject,
    InternshipApplication,
    InternshipCategory,
    InternshipEnrollment,
    InternshipNotification,
    InternshipOffer,
    InternshipOpportunity,
    InternshipProgram,
    InternTask,
    InterviewSchedule,
    IssuedCertificate,
    LearningCompletion,
    LearningResource,
    LeaveRequest,
    MentoringSession,
    OnboardingRecord,
    OnboardingRequirement,
    ProjectMember,
    ProjectMilestone,
    SubmissionAttachment,
    SubmissionVersion,
    WeeklyReport,
    WorkspaceComment,
    WorkSubmission,
)
from internships.permissions import (
    can_open_opportunity,
    can_access_project,
    can_access_sensitive_identity_doc,
    can_manage_enrollment_as_supervisor,
    can_manage_project,
    can_review_submission,
    can_view_application,
    can_view_enrollment,
    can_view_submission,
    can_view_task,
    get_or_create_ims_profile,
    is_ims_admin_or_director,
    is_ims_coordinator,
    is_ims_recruitment_officer,
    is_ims_supervisor,
    is_ims_supervisor_or_mentor,
    require_ims_role,
)
from internships.services.payments import (
    apply_discount_code as apply_fee_discount_code,
    discount_key as fee_discount_key,
    send_application_fee_receipt,
    start_application_fee_checkout,
)
from internships.services.workflows import (
    ALLOWED_APPLICATION_EXTENSIONS,
    ALLOWED_SUBMISSION_EXTENSIONS,
    accept_internship_offer,
    approve_internship_completion,
    build_csv_export,
    build_pdf_summary_report,
    build_xlsx_export,
    compute_weighted_score,
    issue_internship_offer,
    issue_official_certificate,
    notify_ims_user,
    revoke_certificate,
    validate_ims_upload,
)
from payments import discounts
from payments import paystack as paystack_core
from payments.refunds import refund_payment
from workspace.models import Department


def _ims_nav_context(user) -> dict:
    unread_count = InternshipNotification.objects.filter(recipient=user, is_read=False).count()
    has_enrollment = InternshipEnrollment.objects.filter(intern=user).exists()
    return {
        'ims_is_admin': is_ims_admin_or_director(user),
        'ims_is_coordinator': is_ims_coordinator(user),
        'ims_is_recruiter': is_ims_recruitment_officer(user),
        'ims_is_supervisor': is_ims_supervisor_or_mentor(user),
        'ims_has_enrollment': has_enrollment,
        'ims_unread_notifications': unread_count,
    }


# =============================================================================
# UNIFIED PROFILE & APPLICANT PORTAL
# =============================================================================


@login_required(login_url='/internships/login/')
def ims_profile_view(request):
    profile = get_or_create_ims_profile(request.user)
    if request.method == 'POST':
        form = InternshipProfileForm(request.POST, instance=profile)
        if form.is_valid():
            request.user.full_name = form.cleaned_data['full_name']
            request.user.save(update_fields=['full_name'])
            form.save()
            messages.success(request, 'Internship profile updated successfully.')
            return redirect('internships:profile')
    else:
        form = InternshipProfileForm(instance=profile, initial={'full_name': request.user.full_name})

    return render(
        request,
        'internships/portal_profile.html',
        {
            'form': form,
            'profile': profile,
            'photo_form': ProfilePhotoForm(),
            'public_status': public_page_status(request.user),
            **_ims_nav_context(request.user),
        },
    )


@login_required(login_url='/internships/login/')
def applicant_dashboard_view(request):
    profile = get_or_create_ims_profile(request.user)
    if request.GET.get('mark_read') == '1':
        InternshipNotification.objects.filter(recipient=request.user, is_read=False).update(is_read=True)
        return redirect('internships:applicant_dashboard')

    applications = (
        InternshipApplication.objects.filter(applicant=request.user)
        .select_related('opportunity__department', 'offer')
        .prefetch_related('interviews', 'documents')
    )
    enrollments = InternshipEnrollment.objects.filter(intern=request.user).select_related('department', 'supervisor')
    notifications = InternshipNotification.objects.filter(recipient=request.user)[:12]
    open_opportunities = InternshipOpportunity.objects.public().select_related('department')[:6]

    return render(
        request,
        'internships/portal_applicant_dashboard.html',
        {
            'profile': profile,
            'applications': applications,
            'enrollments': enrollments,
            'notifications': notifications,
            'open_opportunities': open_opportunities,
            **_ims_nav_context(request.user),
        },
    )


@login_required(login_url='/internships/login/')
def opportunity_apply_view(request, slug: str):
    opportunity = get_object_or_404(
        InternshipOpportunity.objects.select_related('department', 'program__division'), slug=slug
    )
    if not can_open_opportunity(request.user, opportunity):
        raise Http404('This opportunity is not available.')
    profile = get_or_create_ims_profile(request.user)

    if not opportunity.is_accepting_applications:
        messages.warning(request, 'This internship opportunity is currently closed to new applications.')
        return redirect('internships:opportunity_detail', slug=opportunity.slug)

    if opportunity.visibility == InternshipOpportunity.Visibility.INVITATION_ONLY:
        code = (request.GET.get('code') or request.POST.get('invitation_code') or '').strip()
        if not (code and opportunity.invitation_code and code == opportunity.invitation_code) and not is_ims_recruitment_officer(request.user):
            raise PermissionDenied('A valid invitation code is required to apply for this internship.')

    # Prevent duplicate active applications unless resubmission is permitted
    existing_active = InternshipApplication.objects.filter(
        opportunity=opportunity,
        applicant=request.user,
    ).exclude(status__in=[InternshipApplication.Status.DRAFT, InternshipApplication.Status.WITHDRAWN]).first()
    if existing_active and not opportunity.allow_resubmission:
        messages.info(request, f'You have already applied for this opportunity ({existing_active.application_number}).')
        return redirect('internships:applicant_application_detail', application_number=existing_active.application_number)

    draft = InternshipApplication.objects.filter(
        opportunity=opportunity,
        applicant=request.user,
        status=InternshipApplication.Status.DRAFT,
    ).first()
    has_existing_cv = bool(draft and draft.documents.filter(category=ApplicationDocument.Category.CV).exists())

    if request.method == 'POST':
        is_draft_save = request.POST.get('save_mode') == 'draft'
        if not is_draft_save and not request.user.is_email_verified:
            # Keep the applicant's work: save it as a draft and ask them to confirm their email first.
            is_draft_save = True
            sent = send_verification_email(request.user, request, next_url=request.path)
            messages.warning(
                request,
                'Your application was saved as a draft. Confirm your email address, then submit it. '
                + (f'We sent the confirmation link to {request.user.email}.' if sent else f'Check {request.user.email} for the link.'),
            )
        form = InternshipApplicationForm(
            request.POST,
            request.FILES,
            instance=draft,
            is_draft=is_draft_save,
            has_existing_cv=has_existing_cv,
        )
        if form.is_valid():
            with transaction.atomic():
                app: InternshipApplication = form.save(commit=False)
                app.opportunity = opportunity
                app.applicant = request.user
                app.fee_amount = opportunity.application_fee_amount
                app.fee_currency = opportunity.application_fee_currency
                if app.fee_amount <= Decimal('0.00'):
                    app.fee_status = InternshipApplication.FeeStatus.WAIVED
                elif app.payment_reference and app.fee_status == InternshipApplication.FeeStatus.UNPAID:
                    app.fee_status = InternshipApplication.FeeStatus.PENDING_VERIFICATION

                if is_draft_save:
                    app.status = InternshipApplication.Status.DRAFT
                else:
                    app.status = InternshipApplication.Status.SUBMITTED
                    app.submitted_at = timezone.now()
                app.save()

                file_map = [
                    ('cv_file', ApplicationDocument.Category.CV, 'CV / Resume'),
                    ('cover_letter_file', ApplicationDocument.Category.COVER_LETTER, 'Cover Letter'),
                    ('transcript_file', ApplicationDocument.Category.TRANSCRIPT, 'Academic Transcript'),
                    ('portfolio_file', ApplicationDocument.Category.PORTFOLIO, 'Portfolio / Supporting Document'),
                ]
                for field_name, cat, label in file_map:
                    uploaded = form.cleaned_data.get(field_name)
                    if uploaded:
                        ApplicationDocument.objects.create(
                            application=app,
                            category=cat,
                            title=label,
                            file=uploaded,
                            original_filename=os.path.basename(uploaded.name or label)[:240],
                            file_size_bytes=getattr(uploaded, 'size', 0) or 0,
                        )

            if is_draft_save:
                messages.success(request, f'Application draft {app.application_number} saved. You can resume any time.')
                return redirect('internships:opportunity_apply', slug=opportunity.slug)

            log_audit_event(
                action='internships.application.submitted',
                resource_type='internship_application',
                resource_id=app.application_number,
                actor=request.user,
                request=request,
                metadata={'opportunity': opportunity.reference_number, 'fee_usd': str(app.fee_amount)},
            )
            notify_ims_user(
                recipient=request.user,
                event_type='application_received',
                subject=f'Application Received: {app.application_number} ({opportunity.title})',
                body=(
                    f'Your application {app.application_number} for {opportunity.title} has been submitted. '
                    f'Application processing fee: {app.fee_currency} {app.fee_amount} (Status: {app.get_fee_status_display()}).'
                ),
                target_url=f'/internships/portal/applicant/applications/{app.application_number}/',
                dedup_key=f'app_received:{app.application_number}',
            )
            if opportunity.assigned_recruitment_officer:
                notify_ims_user(
                    recipient=opportunity.assigned_recruitment_officer,
                    event_type='new_application_officer',
                    subject=f'New Internship Application: {app.application_number}',
                    body=f'{app.full_legal_name} submitted an application for {opportunity.title}.',
                    target_url=f'/internships/portal/recruitment/applications/{app.application_number}/',
                )
            messages.success(request, f'Application {app.application_number} submitted successfully!')
            return redirect('internships:applicant_application_detail', application_number=app.application_number)
    else:
        initial = {
            'full_legal_name': request.user.full_name or '',
            'email': request.user.email,
            'phone': profile.phone,
            'country': profile.country,
            'location': profile.location,
            'time_zone': profile.time_zone,
            'institution': profile.institution,
            'course_specialization': profile.course_specialization,
            'academic_level': profile.academic_level,
            'technical_skills': profile.skills_csv,
            'professional_interests': profile.professional_interests,
            'portfolio_url': profile.portfolio_url,
            'github_url': profile.github_url,
            'preferred_category': opportunity.category,
        }
        form = InternshipApplicationForm(instance=draft, initial=None if draft else initial, has_existing_cv=has_existing_cv)

    return render(
        request,
        'internships/portal_apply.html',
        {
            'opportunity': opportunity,
            'form': form,
            'draft': draft,
            'existing_documents': draft.documents.all() if draft else [],
            'invitation_code': request.GET.get('code', ''),
            **_ims_nav_context(request.user),
        },
    )


@login_required(login_url='/internships/login/')
def applicant_application_detail_view(request, application_number: str):
    app = get_object_or_404(
        InternshipApplication.objects.select_related('opportunity__department', 'applicant').prefetch_related('documents', 'interviews'),
        application_number=application_number,
    )
    if app.applicant_id != request.user.pk and not is_ims_recruitment_officer(request.user):
        raise PermissionDenied('You do not have permission to view this application.')

    offer = getattr(app, 'offer', None)
    detail_url = reverse('internships:applicant_application_detail', kwargs={'application_number': app.application_number})
    payment_mode = paystack_core.payment_mode()

    # Applicant returning from Paystack checkout: verify server-to-server before showing the fee as paid.
    returned_ref = (request.GET.get('reference') or request.GET.get('trxref') or '').strip()
    if request.method == 'GET' and returned_ref and app.applicant_id == request.user.pk:
        if app.paystack_reference and returned_ref == app.paystack_reference:
            ok, msg = paystack_core.confirm_reference(returned_ref, request=request)
            (messages.success if ok else messages.info)(request, msg)
        return redirect(detail_url)

    if request.method == 'POST' and app.applicant_id == request.user.pk:
        action = request.POST.get('action', '')
        if action == 'apply_discount_code':
            ok, msg = apply_fee_discount_code(app, request.POST.get('discount_code', ''), request=request)
            (messages.success if ok else messages.error)(request, msg)
            return redirect(detail_url)

        if action == 'pay_fee_online':
            if app.is_fee_cleared:
                messages.info(request, 'Your application fee is already settled.')
                return redirect(detail_url)
            gate = require_verified_email(request, redirect_to=detail_url, action='pay your application fee')
            if gate:
                return gate
            if payment_mode == 'unavailable':
                messages.error(request, 'Online payment is not available yet. Please pay directly and record your transaction reference below.')
                return redirect(detail_url)
            res = start_application_fee_checkout(app, callback_url=request.build_absolute_uri(detail_url))
            log_audit_event(
                action='internships.fee.checkout_started',
                resource_type='internship_application',
                resource_id=app.application_number,
                actor=request.user,
                request=request,
                metadata={'mode': res.get('mode'), 'reference': res.get('reference', '')},
            )
            if res.get('mode') == 'live' and res.get('authorization_url'):
                return redirect(res['authorization_url'])
            if res.get('mode') == 'sandbox':
                messages.info(request, f'Local sandbox checkout created ({res["reference"]}). Use "Simulate Successful Payment"; no real money moves.')
            else:
                messages.error(request, f'Could not start Paystack checkout: {res.get("error", "unknown error")}')
            return redirect(detail_url)

        if action == 'sandbox_settle_fee':
            if not paystack_core.sandbox_enabled():
                raise Http404('Sandbox payments are disabled on this server.')
            if not app.paystack_reference or app.is_fee_cleared:
                messages.error(request, 'Start a sandbox checkout first.')
                return redirect(detail_url)
            ok, msg = paystack_core.simulate_sandbox_success(
                app.paystack_reference, app.fee_amount, app.fee_currency, request=request
            )
            (messages.success if ok else messages.error)(request, f'Sandbox: {msg}')
            return redirect(detail_url)

        if action == 'submit_payment_reference':
            gate = require_verified_email(request, redirect_to=detail_url, action='record a payment')
            if gate:
                return gate
            method = (request.POST.get('payment_method') or '').strip()
            ref = (request.POST.get('payment_reference') or '').strip()
            if not ref:
                messages.error(request, 'Please enter your payment transaction reference.')
            elif app.is_fee_cleared:
                messages.info(request, 'Your application fee is already settled.')
            else:
                app.payment_method = method[:64] or 'Direct Payment'
                app.payment_reference = ref[:140]
                if app.fee_status == InternshipApplication.FeeStatus.UNPAID:
                    app.fee_status = InternshipApplication.FeeStatus.PENDING_VERIFICATION
                app.save(update_fields=['payment_method', 'payment_reference', 'fee_status', 'updated_at'])
                log_audit_event(
                    action='internships.fee.reference_submitted',
                    resource_type='internship_application',
                    resource_id=app.application_number,
                    actor=request.user,
                    request=request,
                    metadata={'payment_method': app.payment_method, 'payment_reference': app.payment_reference},
                )
                messages.success(request, 'Payment reference recorded and queued for recruitment verification.')
            return redirect('internships:applicant_application_detail', application_number=app.application_number)

        elif action == 'respond_interview':
            interview = get_object_or_404(InterviewSchedule, pk=request.POST.get('interview_id'), application=app)
            resp_choice = (request.POST.get('applicant_response') or '').strip()
            notes = (request.POST.get('applicant_response_notes') or '').strip()
            valid = {
                InterviewSchedule.ApplicantResponse.ACCEPTED,
                InterviewSchedule.ApplicantResponse.RESCHEDULE_REQUESTED,
                InterviewSchedule.ApplicantResponse.DECLINED,
            }
            if resp_choice in valid:
                interview.applicant_response = resp_choice
                interview.applicant_response_notes = notes
                interview.save(update_fields=['applicant_response', 'applicant_response_notes'])
                if resp_choice == InterviewSchedule.ApplicantResponse.ACCEPTED and app.status == InternshipApplication.Status.INTERVIEW_INVITED:
                    app.status = InternshipApplication.Status.INTERVIEW_SCHEDULED
                    app.save(update_fields=['status', 'updated_at'])
                messages.success(request, f'Interview response saved: {interview.get_applicant_response_display()}.')
            return redirect('internships:applicant_application_detail', application_number=app.application_number)

        elif action == 'accept_offer' and offer:
            try:
                enrollment = accept_internship_offer(offer=offer, actor=request.user, request=request)
                messages.success(
                    request,
                    f'Offer accepted! Welcome to Multition Internships ({enrollment.reference_number}). Complete your onboarding checklist to begin.',
                )
                return redirect('internships:intern_onboarding', reference_number=enrollment.reference_number)
            except ValidationError as exc:
                messages.error(request, '; '.join(exc.messages))
            return redirect('internships:applicant_application_detail', application_number=app.application_number)

        elif action == 'decline_offer' and offer:
            if offer.status == InternshipOffer.Status.ISSUED:
                offer.status = InternshipOffer.Status.DECLINED
                offer.decline_reason = (request.POST.get('decline_reason') or '').strip()
                offer.responded_at = timezone.now()
                offer.save(update_fields=['status', 'decline_reason', 'responded_at'])
                app.status = InternshipApplication.Status.WITHDRAWN
                app.save(update_fields=['status', 'updated_at'])
                log_audit_event(
                    action='internships.offer.declined',
                    resource_type='internship_offer',
                    resource_id=offer.offer_number,
                    actor=request.user,
                    request=request,
                )
                messages.info(request, 'Offer declined. Thank you for letting us know.')
            return redirect('internships:applicant_application_detail', application_number=app.application_number)

        elif action == 'withdraw_application':
            if app.status not in {InternshipApplication.Status.ACCEPTED, InternshipApplication.Status.REJECTED, InternshipApplication.Status.WITHDRAWN}:
                app.status = InternshipApplication.Status.WITHDRAWN
                app.save(update_fields=['status', 'updated_at'])
                log_audit_event(
                    action='internships.application.withdrawn',
                    resource_type='internship_application',
                    resource_id=app.application_number,
                    actor=request.user,
                    request=request,
                )
                messages.info(request, f'Application {app.application_number} has been withdrawn.')
            return redirect('internships:applicant_application_detail', application_number=app.application_number)

    return render(
        request,
        'internships/portal_applicant_application_detail.html',
        {
            'application': app,
            'offer': offer,
            'interviews': app.interviews.all(),
            'documents': app.documents.all(),
            'payment_mode': payment_mode,
            'fee_discount': discounts.redemption_for(fee_discount_key(app)),
            **_ims_nav_context(request.user),
        },
    )


# =============================================================================
# INTERN & ALUMNI DASHBOARD + WORKFLOWS
# =============================================================================


@login_required(login_url='/internships/login/')
def intern_dashboard_view(request):
    enrollments = (
        InternshipEnrollment.objects.filter(intern=request.user)
        .select_related('department', 'supervisor', 'mentor', 'program', 'opportunity')
        .prefetch_related('certificates', 'evaluations', 'weekly_reports')
    )
    if not enrollments.exists():
        messages.info(request, 'You do not have an active or alumni internship enrollment yet.')
        return redirect('internships:applicant_dashboard')

    ref_param = (request.GET.get('enrollment') or '').strip()
    enrollment = enrollments.filter(reference_number=ref_param).first() if ref_param else enrollments.first()

    if request.method == 'POST':
        action = request.POST.get('action', '')
        if action == 'send_direct_message':
            body = (request.POST.get('body') or '').strip()
            if body:
                WorkspaceComment.objects.create(
                    channel_type=WorkspaceComment.ChannelType.DIRECT,
                    enrollment=enrollment,
                    author=request.user,
                    body=body,
                )
                if enrollment.supervisor:
                    notify_ims_user(
                        recipient=enrollment.supervisor,
                        event_type='direct_message',
                        subject=f'Message from Intern {request.user.full_name or request.user.email}',
                        body=body[:500],
                        target_url=f'/internships/portal/supervisor/intern/{enrollment.reference_number}/',
                    )
                messages.success(request, 'Message sent to your supervisor.')
            return redirect('internships:intern_dashboard')

        elif action == 'submit_self_assessment':
            strengths = (request.POST.get('strengths') or '').strip()
            areas = (request.POST.get('areas_for_improvement') or '').strip()
            score_raw = (request.POST.get('overall_score') or '80').strip()
            try:
                score_val = min(Decimal('100.00'), max(Decimal('0.00'), Decimal(score_raw)))
            except Exception:
                score_val = Decimal('80.00')
            InternEvaluation.objects.create(
                enrollment=enrollment,
                evaluator=request.user,
                evaluation_type=InternEvaluation.EvaluationType.SELF_ASSESSMENT,
                overall_score=score_val,
                strengths=strengths,
                areas_for_improvement=areas,
                feedback_to_intern=strengths,
            )
            messages.success(request, 'Intern self-assessment recorded.')
            return redirect('internships:intern_dashboard')

        elif action == 'request_cert_correction':
            cert = get_object_or_404(IssuedCertificate, pk=request.POST.get('cert_id'), enrollment=enrollment)
            notes = (request.POST.get('correction_notes') or '').strip()
            if notes:
                cert.correction_request_notes = notes
                cert.save(update_fields=['correction_request_notes'])
                log_audit_event(
                    action='internships.certificate.correction_requested',
                    resource_type='issued_certificate',
                    resource_id=cert.certificate_number,
                    actor=request.user,
                    request=request,
                )
                messages.success(request, f'Correction request recorded for certificate {cert.certificate_number}.')
            return redirect('internships:intern_dashboard')

    projects = InternProject.objects.filter(members__enrollment=enrollment).select_related('department', 'supervisor').distinct()
    tasks = InternTask.objects.filter(assigned_enrollment=enrollment).select_related('project', 'milestone')
    submissions = WorkSubmission.objects.filter(enrollment=enrollment).select_related('project', 'task').prefetch_related('versions')
    reports = enrollment.weekly_reports.all()[:10]
    evaluations = enrollment.evaluations.all()
    certificates = enrollment.certificates.all()
    direct_messages = enrollment.messages.filter(channel_type__in=[WorkspaceComment.ChannelType.DIRECT, WorkspaceComment.ChannelType.ANNOUNCEMENT]).select_related('author')[:25]
    notifications = InternshipNotification.objects.filter(recipient=request.user)[:12]
    readiness = enrollment.evaluate_completion_readiness()

    task_board = {
        'assigned': tasks.filter(status__in=[InternTask.Status.ASSIGNED, InternTask.Status.ACCEPTED]),
        'in_progress': tasks.filter(status=InternTask.Status.IN_PROGRESS),
        'submitted': tasks.filter(status__in=[InternTask.Status.SUBMITTED, InternTask.Status.UNDER_REVIEW]),
        'revision_required': tasks.filter(status__in=[InternTask.Status.REVISION_REQUIRED, InternTask.Status.REJECTED]),
        'approved': tasks.filter(status__in=[InternTask.Status.APPROVED, InternTask.Status.COMPLETED]),
    }

    return render(
        request,
        'internships/portal_intern_dashboard.html',
        {
            'enrollment': enrollment,
            'all_enrollments': enrollments,
            'readiness': readiness,
            'projects': projects,
            'tasks': tasks,
            'task_board': task_board,
            'submissions': submissions,
            'reports': reports,
            'evaluations': evaluations,
            'certificates': certificates,
            'direct_messages': direct_messages,
            'notifications': notifications,
            'upcoming_deadlines': tasks.exclude(status__in=[InternTask.Status.APPROVED, InternTask.Status.COMPLETED, InternTask.Status.CANCELLED]).order_by('due_date')[:6],
            **_ims_nav_context(request.user),
        },
    )


@login_required(login_url='/internships/login/')
def intern_onboarding_view(request, reference_number: str):
    enrollment = get_object_or_404(InternshipEnrollment.objects.select_related('department', 'supervisor'), reference_number=reference_number)
    if enrollment.intern_id != request.user.pk and not is_ims_coordinator(request.user):
        raise PermissionDenied('Only the intern or program coordinator may complete onboarding records.')

    records = enrollment.onboarding_records.select_related('requirement').all()
    if request.method == 'POST' and enrollment.intern_id == request.user.pk:
        record = get_object_or_404(OnboardingRecord, pk=request.POST.get('record_id'), enrollment=enrollment)
        notes = (request.POST.get('notes') or '').strip()
        uploaded = request.FILES.get('document_file')
        if uploaded:
            try:
                validate_ims_upload(uploaded, allowed_extensions=ALLOWED_APPLICATION_EXTENSIONS)
            except ValidationError as exc:
                messages.error(request, '; '.join(exc.messages))
                return redirect('internships:intern_onboarding', reference_number=enrollment.reference_number)
            record.document_file = uploaded
        elif record.requirement.requirement_type == OnboardingRequirement.RequirementType.IDENTITY_DOCUMENT and not record.document_file:
            messages.error(request, f'Upload the document for "{record.requirement.title}" to complete this step.')
            return redirect('internships:intern_onboarding', reference_number=enrollment.reference_number)
        record.is_completed = True
        record.acknowledged_version = record.requirement.agreement_version
        record.notes = notes
        record.completed_at = timezone.now()
        record.save()

        if enrollment.status == InternshipEnrollment.Status.ONBOARDING and enrollment.is_onboarding_complete:
            enrollment.status = InternshipEnrollment.Status.ACTIVE
            enrollment.save(update_fields=['status', 'updated_at'])
            log_audit_event(
                action='internships.onboarding.completed',
                resource_type='internship_enrollment',
                resource_id=enrollment.reference_number,
                actor=request.user,
                request=request,
            )
            messages.success(request, 'All mandatory onboarding requirements completed! Your internship is now Active.')
        else:
            messages.success(request, f'Completed onboarding step: {record.requirement.title}.')
        return redirect('internships:intern_onboarding', reference_number=enrollment.reference_number)

    return render(
        request,
        'internships/portal_intern_onboarding.html',
        {
            'enrollment': enrollment,
            'records': records,
            'is_complete': enrollment.is_onboarding_complete,
            **_ims_nav_context(request.user),
        },
    )


@login_required(login_url='/internships/login/')
def intern_weekly_reports_view(request, reference_number: str):
    enrollment = get_object_or_404(InternshipEnrollment, reference_number=reference_number)
    if not can_view_enrollment(request.user, enrollment):
        raise PermissionDenied('Access denied.')

    if request.method == 'POST' and enrollment.intern_id == request.user.pk:
        form = WeeklyReportForm(request.POST)
        if form.is_valid():
            rep = form.save(commit=False)
            rep.enrollment = enrollment
            rep.status = WeeklyReport.Status.SUBMITTED
            rep.save()
            log_audit_event(
                action='internships.report.submitted',
                resource_type='weekly_report',
                resource_id=str(rep.pk),
                actor=request.user,
                request=request,
            )
            if enrollment.supervisor:
                notify_ims_user(
                    recipient=enrollment.supervisor,
                    event_type='weekly_report_submitted',
                    subject=f'Weekly Report Submitted: {enrollment.intern.full_name or enrollment.intern.email}',
                    body=f'Period {rep.period_start} to {rep.period_end} report awaits supervisor review.',
                    target_url=f'/internships/portal/supervisor/intern/{enrollment.reference_number}/',
                )
            messages.success(request, 'Weekly progress report submitted to your supervisor.')
            return redirect('internships:intern_reports', reference_number=enrollment.reference_number)
    else:
        today = timezone.localdate()
        form = WeeklyReportForm(initial={'period_start': today - timedelta(days=6), 'period_end': today})

    return render(
        request,
        'internships/portal_intern_reports.html',
        {
            'enrollment': enrollment,
            'form': form,
            'reports': enrollment.weekly_reports.select_related('reviewed_by').all(),
            **_ims_nav_context(request.user),
        },
    )


@login_required(login_url='/internships/login/')
def intern_attendance_view(request, reference_number: str):
    enrollment = get_object_or_404(InternshipEnrollment, reference_number=reference_number)
    if not can_view_enrollment(request.user, enrollment):
        raise PermissionDenied('Access denied.')
    if not enrollment.attendance_enabled:
        messages.info(request, 'Attendance tracking is disabled for this deliverable-driven internship program.')
        return redirect('internships:intern_dashboard')

    att_form = AttendanceRecordForm(initial={'work_date': timezone.localdate()})
    leave_form = LeaveRequestForm()

    if request.method == 'POST' and enrollment.intern_id == request.user.pk:
        action = request.POST.get('action', 'log_attendance')
        if action == 'log_attendance':
            att_form = AttendanceRecordForm(request.POST)
            if att_form.is_valid():
                cd = att_form.cleaned_data
                AttendanceRecord.objects.update_or_create(
                    enrollment=enrollment,
                    work_date=cd['work_date'],
                    defaults={
                        'check_in': cd['check_in'],
                        'check_out': cd['check_out'],
                        'hours_logged': cd['hours_logged'],
                        'status': cd['status'],
                        'notes': cd['notes'],
                    },
                )
                messages.success(request, f'Attendance logged for {cd["work_date"]}.')
                return redirect('internships:intern_attendance', reference_number=enrollment.reference_number)
        elif action == 'request_leave':
            leave_form = LeaveRequestForm(request.POST)
            if leave_form.is_valid():
                lv = leave_form.save(commit=False)
                lv.enrollment = enrollment
                lv.save()
                messages.success(request, 'Leave request submitted for supervisor approval.')
                return redirect('internships:intern_attendance', reference_number=enrollment.reference_number)

    return render(
        request,
        'internships/portal_intern_attendance.html',
        {
            'enrollment': enrollment,
            'att_form': att_form,
            'leave_form': leave_form,
            'attendance_records': enrollment.attendance_records.all()[:30],
            'leave_requests': enrollment.leave_requests.all()[:15],
            **_ims_nav_context(request.user),
        },
    )


@login_required(login_url='/internships/login/')
def intern_learning_view(request, reference_number: str):
    enrollment = get_object_or_404(InternshipEnrollment, reference_number=reference_number)
    if not can_view_enrollment(request.user, enrollment):
        raise PermissionDenied('Access denied.')
    if not enrollment.learning_enabled:
        messages.info(request, 'The learning module is disabled for this internship program.')
        return redirect('internships:intern_dashboard')

    project_ids = list(InternProject.objects.filter(members__enrollment=enrollment).values_list('id', flat=True))
    resources = LearningResource.objects.filter(
        Q(program=enrollment.program) | Q(project_id__in=project_ids) | Q(program__isnull=True, project__isnull=True)
    ).distinct()
    completions = {c.resource_id: c for c in enrollment.learning_completions.all()}

    if request.method == 'POST' and enrollment.intern_id == request.user.pk:
        res_obj = get_object_or_404(LearningResource, pk=request.POST.get('resource_id'))
        score_raw = (request.POST.get('assessment_score') or '').strip()
        skills = (request.POST.get('skills_gained') or res_obj.skill_tag).strip()
        score_val = Decimal(score_raw) if score_raw else None
        LearningCompletion.objects.update_or_create(
            enrollment=enrollment,
            resource=res_obj,
            defaults={
                'is_completed': True,
                'assessment_score': score_val,
                'skills_gained': skills[:240],
                'completed_at': timezone.now(),
            },
        )
        if skills:
            existing_skills = [s.strip() for s in enrollment.skills_acquired_csv.split(',') if s.strip()]
            if skills not in existing_skills:
                existing_skills.append(skills)
                enrollment.skills_acquired_csv = ', '.join(existing_skills)[:400]
                enrollment.save(update_fields=['skills_acquired_csv', 'updated_at'])
        messages.success(request, f'Marked "{res_obj.title}" completed.')
        return redirect('internships:intern_learning', reference_number=enrollment.reference_number)

    resource_rows = [{'resource': r, 'completion': completions.get(r.id)} for r in resources]
    return render(
        request,
        'internships/portal_intern_learning.html',
        {
            'enrollment': enrollment,
            'resource_rows': resource_rows,
            **_ims_nav_context(request.user),
        },
    )


# =============================================================================
# PROJECT WORKSPACE, TASKS & VERSIONED WORK SUBMISSIONS
# =============================================================================


@login_required(login_url='/internships/login/')
def project_workspace_view(request, reference_number: str):
    project = get_object_or_404(
        InternProject.objects.select_related('department', 'supervisor', 'mentor').prefetch_related(
            'members__enrollment__intern',
            'milestones',
            'tasks__assigned_enrollment__intern',
            'work_submissions__enrollment__intern',
            'comments__author',
        ),
        reference_number=reference_number,
    )
    if not can_access_project(request.user, project):
        raise PermissionDenied('You are not authorized to access this project workspace.')

    can_manage = can_manage_project(request.user, project)
    eligible_enrollments = InternshipEnrollment.objects.filter(
        status__in=[InternshipEnrollment.Status.ONBOARDING, InternshipEnrollment.Status.ACTIVE]
    ).select_related('intern')

    milestone_form = ProjectMilestoneForm()
    task_form = InternTaskForm()
    task_form.fields['assigned_enrollment'].queryset = InternshipEnrollment.objects.filter(
        project_memberships__project=project
    ).select_related('intern')
    task_form.fields['milestone'].queryset = project.milestones.all()
    task_form.fields['parent_task'].queryset = project.tasks.all()
    task_form.fields['depends_on'].queryset = project.tasks.all()
    learning_form = LearningResourceForm(initial={'project': project})

    if request.method == 'POST':
        action = request.POST.get('action', '')
        if action == 'post_comment':
            body = (request.POST.get('body') or '').strip()
            if body:
                WorkspaceComment.objects.create(
                    channel_type=WorkspaceComment.ChannelType.PROJECT,
                    project=project,
                    author=request.user,
                    body=body,
                )
                messages.success(request, 'Comment posted to project discussion.')
            return redirect('internships:project_workspace', reference_number=project.reference_number)

        elif action == 'add_member' and can_manage:
            enr = get_object_or_404(InternshipEnrollment, pk=request.POST.get('enrollment_id'))
            role_title = (request.POST.get('role_title') or 'Intern Contributor').strip()
            responsibilities = (request.POST.get('assigned_responsibilities') or '').strip()
            ProjectMember.objects.update_or_create(
                project=project,
                enrollment=enr,
                defaults={'role_title': role_title[:120], 'assigned_responsibilities': responsibilities},
            )
            notify_ims_user(
                recipient=enr.intern,
                event_type='project_assigned',
                subject=f'Assigned to Project: {project.title}',
                body=f'You have been assigned to project {project.reference_number} ({project.title}) as {role_title}.',
                target_url=f'/internships/portal/projects/{project.reference_number}/',
            )
            messages.success(request, f'Added {enr.intern.full_name or enr.intern.email} to project team.')
            return redirect('internships:project_workspace', reference_number=project.reference_number)

        elif action == 'add_milestone' and can_manage:
            milestone_form = ProjectMilestoneForm(request.POST)
            if milestone_form.is_valid():
                ms = milestone_form.save(commit=False)
                ms.project = project
                ms.save()
                messages.success(request, f'Milestone "{ms.title}" added.')
                return redirect('internships:project_workspace', reference_number=project.reference_number)

        elif action == 'toggle_milestone' and can_manage:
            ms = get_object_or_404(ProjectMilestone, pk=request.POST.get('milestone_id'), project=project)
            ms.is_completed = not ms.is_completed
            ms.completed_at = timezone.now() if ms.is_completed else None
            ms.approved_by = request.user if ms.is_completed else None
            ms.save()
            messages.success(request, f'Milestone "{ms.title}" marked {"Completed" if ms.is_completed else "In Progress"}.')
            return redirect('internships:project_workspace', reference_number=project.reference_number)

        elif action == 'create_task' and can_manage:
            task_form = InternTaskForm(request.POST, request.FILES)
            task_form.fields['assigned_enrollment'].queryset = InternshipEnrollment.objects.filter(
                project_memberships__project=project
            )
            task_form.fields['milestone'].queryset = project.milestones.all()
            task_form.fields['parent_task'].queryset = project.tasks.all()
            task_form.fields['depends_on'].queryset = project.tasks.all()
            if task_form.is_valid():
                task = task_form.save(commit=False)
                task.project = project
                task.created_by = request.user
                task.save()
                log_audit_event(
                    action='internships.task.assigned',
                    resource_type='intern_task',
                    resource_id=task.task_code,
                    actor=request.user,
                    request=request,
                    metadata={'project': project.reference_number, 'intern': task.assigned_enrollment.intern.email},
                )
                notify_ims_user(
                    recipient=task.assigned_enrollment.intern,
                    event_type='task_assigned',
                    subject=f'New Task Assigned: {task.title} ({task.task_code})',
                    body=f'New task assigned in {project.title}. Due: {task.due_date or "Flexible"}.',
                    target_url=f'/internships/portal/tasks/{task.task_code}/',
                )
                messages.success(request, f'Task {task.task_code} assigned successfully.')
                return redirect('internships:project_workspace', reference_number=project.reference_number)

        elif action == 'update_project_status' and can_manage:
            new_status = (request.POST.get('status') or '').strip()
            final_notes = (request.POST.get('final_evaluation_notes') or '').strip()
            if new_status in dict(InternProject.Status.choices):
                project.status = new_status
                if final_notes:
                    project.final_evaluation_notes = final_notes
                project.save(update_fields=['status', 'final_evaluation_notes', 'updated_at'])
                messages.success(request, f'Project status updated to {project.get_status_display()}.')
            return redirect('internships:project_workspace', reference_number=project.reference_number)

        elif action == 'add_learning_resource' and can_manage:
            learning_form = LearningResourceForm(request.POST, request.FILES)
            if learning_form.is_valid():
                lr = learning_form.save(commit=False)
                lr.project = project
                lr.created_by = request.user
                lr.save()
                messages.success(request, f'Learning resource "{lr.title}" added to project.')
                return redirect('internships:project_workspace', reference_number=project.reference_number)

    tasks = project.tasks.all()
    board_columns = [
        ('Assigned / Accepted', tasks.filter(status__in=[InternTask.Status.ASSIGNED, InternTask.Status.ACCEPTED])),
        ('In Progress', tasks.filter(status=InternTask.Status.IN_PROGRESS)),
        ('Submitted / Review', tasks.filter(status__in=[InternTask.Status.SUBMITTED, InternTask.Status.UNDER_REVIEW])),
        ('Revision Required', tasks.filter(status__in=[InternTask.Status.REVISION_REQUIRED, InternTask.Status.REJECTED])),
        ('Approved / Completed', tasks.filter(status__in=[InternTask.Status.APPROVED, InternTask.Status.COMPLETED])),
    ]

    return render(
        request,
        'internships/portal_project_workspace.html',
        {
            'project': project,
            'can_manage': can_manage,
            'eligible_enrollments': eligible_enrollments,
            'milestone_form': milestone_form,
            'task_form': task_form,
            'learning_form': learning_form,
            'board_columns': board_columns,
            'calendar_tasks': tasks.filter(due_date__isnull=False).order_by('due_date'),
            'status_choices': InternProject.Status.choices,
            **_ims_nav_context(request.user),
        },
    )


@login_required(login_url='/internships/login/')
def intern_task_detail_view(request, task_code: str):
    task = get_object_or_404(
        InternTask.objects.select_related('project', 'milestone', 'assigned_enrollment__intern', 'depends_on').prefetch_related(
            'work_submissions__versions__attachments',
            'comments__author',
            'subtasks',
        ),
        task_code=task_code,
    )
    if not can_view_task(request.user, task):
        raise PermissionDenied('You do not have access to this task.')

    is_owner_intern = task.assigned_enrollment.intern_id == request.user.pk
    can_manage = can_manage_project(request.user, task.project)
    sub_form = WorkSubmissionForm(initial={'title': f'Deliverable: {task.title}'})

    if request.method == 'POST':
        action = request.POST.get('action', '')
        if action == 'update_task_status' and (is_owner_intern or can_manage):
            new_status = (request.POST.get('status') or '').strip()
            allowed_intern = {InternTask.Status.ACCEPTED, InternTask.Status.IN_PROGRESS}
            if can_manage and new_status in dict(InternTask.Status.choices):
                task.status = new_status
                task.save(update_fields=['status', 'updated_at'])
                messages.success(request, f'Task status updated to {task.get_status_display()}.')
            elif is_owner_intern and new_status in allowed_intern:
                task.status = new_status
                task.save(update_fields=['status', 'updated_at'])
                messages.success(request, f'Task marked {task.get_status_display()}.')
            return redirect('internships:task_detail', task_code=task.task_code)

        elif action == 'submit_work' and is_owner_intern:
            sub_form = WorkSubmissionForm(request.POST)
            uploaded_files = request.FILES.getlist('attachments')
            file_errors = []
            for f in uploaded_files:
                try:
                    validate_ims_upload(f, allowed_extensions=ALLOWED_SUBMISSION_EXTENSIONS)
                except ValidationError as exc:
                    file_errors.extend(exc.messages)

            if sub_form.is_valid() and not file_errors:
                cd = sub_form.cleaned_data
                if not uploaded_files and not cd.get('repository_url') and not cd.get('demo_video_url') and not cd.get('external_links'):
                    messages.error(request, 'Please attach at least one file or provide a repository/resource link.')
                else:
                    with transaction.atomic():
                        sub = WorkSubmission.objects.create(
                            enrollment=task.assigned_enrollment,
                            project=task.project,
                            task=task,
                            milestone=task.milestone,
                            title=cd['title'],
                            current_version_number=1,
                            status=WorkSubmission.Status.SUBMITTED,
                        )
                        ver = SubmissionVersion.objects.create(
                            submission=sub,
                            version_number=1,
                            submitted_by=request.user,
                            description=cd['description'],
                            repository_url=cd.get('repository_url', ''),
                            demo_video_url=cd.get('demo_video_url', ''),
                            external_links=cd.get('external_links', ''),
                            intern_comments=cd.get('intern_comments', ''),
                            contribution_declaration=cd.get('contribution_declaration', ''),
                        )
                        for f in uploaded_files:
                            SubmissionAttachment.objects.create(
                                version=ver,
                                file=f,
                                original_filename=os.path.basename(f.name or 'attachment')[:240],
                                file_size_bytes=getattr(f, 'size', 0) or 0,
                            )
                        task.status = InternTask.Status.SUBMITTED
                        task.save(update_fields=['status', 'updated_at'])

                    log_audit_event(
                        action='internships.submission.uploaded',
                        resource_type='work_submission',
                        resource_id=sub.submission_code,
                        actor=request.user,
                        request=request,
                        metadata={'version': 1, 'task': task.task_code, 'files': len(uploaded_files)},
                    )
                    if task.project.supervisor:
                        notify_ims_user(
                            recipient=task.project.supervisor,
                            event_type='submission_received',
                            subject=f'Work Submitted: {sub.submission_code} ({task.title})',
                            body=f'{request.user.full_name or request.user.email} submitted v1 for {task.task_code}.',
                            target_url=f'/internships/portal/submissions/{sub.submission_code}/',
                        )
                    messages.success(request, f'Work submission {sub.submission_code} (v1) recorded and sent to supervisor for review.')
                    return redirect('internships:submission_detail', submission_code=sub.submission_code)
            elif file_errors:
                for err in file_errors:
                    messages.error(request, err)

        elif action == 'post_task_comment':
            body = (request.POST.get('body') or '').strip()
            if body:
                WorkspaceComment.objects.create(
                    channel_type=WorkspaceComment.ChannelType.TASK,
                    project=task.project,
                    task=task,
                    author=request.user,
                    body=body,
                )
                messages.success(request, 'Comment added to task.')
            return redirect('internships:task_detail', task_code=task.task_code)

    return render(
        request,
        'internships/portal_task_detail.html',
        {
            'task': task,
            'is_owner_intern': is_owner_intern,
            'can_manage': can_manage,
            'sub_form': sub_form,
            'status_choices': InternTask.Status.choices,
            **_ims_nav_context(request.user),
        },
    )


@login_required(login_url='/internships/login/')
def submission_detail_view(request, submission_code: str):
    """Shared versioned submission view: interns submit revisions & see feedback only; supervisors review & add private notes."""
    submission = get_object_or_404(
        WorkSubmission.objects.select_related('enrollment__intern', 'project__supervisor', 'task', 'milestone').prefetch_related(
            'versions__attachments',
            'versions__submitted_by',
            'versions__reviewed_by',
        ),
        submission_code=submission_code,
    )
    if not can_view_submission(request.user, submission):
        raise PermissionDenied('You do not have permission to view this work submission.')

    is_owner_intern = submission.enrollment.intern_id == request.user.pk
    can_review = can_review_submission(request.user, submission)
    rev_form = WorkSubmissionForm(initial={'title': submission.title})

    if request.method == 'POST':
        action = request.POST.get('action', '')
        if action == 'submit_revision' and is_owner_intern:
            rev_form = WorkSubmissionForm(request.POST)
            uploaded_files = request.FILES.getlist('attachments')
            file_errors = []
            for f in uploaded_files:
                try:
                    validate_ims_upload(f, allowed_extensions=ALLOWED_SUBMISSION_EXTENSIONS)
                except ValidationError as exc:
                    file_errors.extend(exc.messages)

            if rev_form.is_valid() and not file_errors:
                cd = rev_form.cleaned_data
                with transaction.atomic():
                    next_v = submission.current_version_number + 1
                    ver = SubmissionVersion.objects.create(
                        submission=submission,
                        version_number=next_v,
                        submitted_by=request.user,
                        description=cd['description'],
                        repository_url=cd.get('repository_url', ''),
                        demo_video_url=cd.get('demo_video_url', ''),
                        external_links=cd.get('external_links', ''),
                        intern_comments=cd.get('intern_comments', ''),
                        contribution_declaration=cd.get('contribution_declaration', ''),
                    )
                    for f in uploaded_files:
                        SubmissionAttachment.objects.create(
                            version=ver,
                            file=f,
                            original_filename=os.path.basename(f.name or 'revision')[:240],
                            file_size_bytes=getattr(f, 'size', 0) or 0,
                        )
                    submission.current_version_number = next_v
                    submission.status = WorkSubmission.Status.SUBMITTED
                    submission.save(update_fields=['current_version_number', 'status', 'updated_at'])
                    if submission.task:
                        submission.task.status = InternTask.Status.SUBMITTED
                        submission.task.save(update_fields=['status', 'updated_at'])

                log_audit_event(
                    action='internships.submission.revision_uploaded',
                    resource_type='work_submission',
                    resource_id=submission.submission_code,
                    actor=request.user,
                    request=request,
                    metadata={'version': next_v},
                )
                if submission.project.supervisor:
                    notify_ims_user(
                        recipient=submission.project.supervisor,
                        event_type='submission_revised',
                        subject=f'Revised Submission v{next_v}: {submission.submission_code}',
                        body=f'{request.user.full_name or request.user.email} uploaded revised version v{next_v} for "{submission.title}".',
                        target_url=f'/internships/portal/submissions/{submission.submission_code}/',
                    )
                messages.success(request, f'Revised version v{next_v} uploaded. All previous versions remain preserved.')
                return redirect('internships:submission_detail', submission_code=submission.submission_code)
            elif file_errors:
                for err in file_errors:
                    messages.error(request, err)

        elif action == 'review_version' and can_review:
            ver = get_object_or_404(SubmissionVersion, pk=request.POST.get('version_id'), submission=submission)
            decision = (request.POST.get('decision') or '').strip()
            feedback = (request.POST.get('feedback_to_intern') or '').strip()
            private_notes = (request.POST.get('private_reviewer_notes') or '').strip()
            score_raw = (request.POST.get('score') or '').strip()

            valid_decisions = {
                SubmissionVersion.Decision.APPROVED,
                SubmissionVersion.Decision.APPROVED_WITH_COMMENTS,
                SubmissionVersion.Decision.REVISION_REQUIRED,
                SubmissionVersion.Decision.REJECTED,
            }
            if decision not in valid_decisions:
                messages.error(request, 'Please select a valid review decision.')
                return redirect('internships:submission_detail', submission_code=submission.submission_code)

            # Section 11: Require a reason or feedback when requesting revisions or rejecting
            if decision in {SubmissionVersion.Decision.REVISION_REQUIRED, SubmissionVersion.Decision.REJECTED} and not feedback:
                messages.error(request, 'Feedback / reason to the intern is mandatory when requesting revisions or rejecting work.')
                return redirect('internships:submission_detail', submission_code=submission.submission_code)

            with transaction.atomic():
                ver.decision = decision
                ver.feedback_to_intern = feedback
                ver.private_reviewer_notes = private_notes
                if score_raw:
                    try:
                        ver.score = min(Decimal('100.00'), max(Decimal('0.00'), Decimal(score_raw)))
                    except Exception:
                        pass
                ver.reviewed_by = request.user
                ver.reviewed_at = timezone.now()
                ver.save()

                # Save optional per-file supervisor comments
                for att in ver.attachments.all():
                    fc = (request.POST.get(f'file_comment_{att.pk}') or '').strip()
                    if fc != att.supervisor_file_comment:
                        att.supervisor_file_comment = fc
                        att.save(update_fields=['supervisor_file_comment'])

                status_map = {
                    SubmissionVersion.Decision.APPROVED: (WorkSubmission.Status.APPROVED, InternTask.Status.APPROVED),
                    SubmissionVersion.Decision.APPROVED_WITH_COMMENTS: (WorkSubmission.Status.APPROVED_WITH_COMMENTS, InternTask.Status.APPROVED),
                    SubmissionVersion.Decision.REVISION_REQUIRED: (WorkSubmission.Status.REVISION_REQUIRED, InternTask.Status.REVISION_REQUIRED),
                    SubmissionVersion.Decision.REJECTED: (WorkSubmission.Status.REJECTED, InternTask.Status.REJECTED),
                }
                sub_status, task_status = status_map[decision]
                submission.status = sub_status
                submission.save(update_fields=['status', 'updated_at'])
                if submission.task:
                    submission.task.status = task_status
                    submission.task.save(update_fields=['status', 'updated_at'])

            log_audit_event(
                action='internships.submission.reviewed',
                resource_type='work_submission',
                resource_id=submission.submission_code,
                actor=request.user,
                request=request,
                metadata={'version': ver.version_number, 'decision': decision, 'score': str(ver.score or '')},
            )
            notify_ims_user(
                recipient=submission.enrollment.intern,
                event_type='submission_reviewed',
                subject=f'Submission Reviewed ({ver.get_decision_display()}): {submission.submission_code} v{ver.version_number}',
                body=f'Your supervisor reviewed "{submission.title}" v{ver.version_number}: {ver.get_decision_display()}.\n\nFeedback:\n{feedback}',
                target_url=f'/internships/portal/submissions/{submission.submission_code}/',
            )
            messages.success(request, f'Recorded review decision "{ver.get_decision_display()}" for v{ver.version_number}.')
            return redirect('internships:submission_detail', submission_code=submission.submission_code)

    return render(
        request,
        'internships/portal_submission_detail.html',
        {
            'submission': submission,
            'versions': submission.versions.all(),
            'is_owner_intern': is_owner_intern,
            'can_review': can_review,
            'rev_form': rev_form,
            'decision_choices': [
                (SubmissionVersion.Decision.APPROVED, 'Approved'),
                (SubmissionVersion.Decision.APPROVED_WITH_COMMENTS, 'Approved with Comments'),
                (SubmissionVersion.Decision.REVISION_REQUIRED, 'Revision Required'),
                (SubmissionVersion.Decision.REJECTED, 'Rejected'),
            ],
            **_ims_nav_context(request.user),
        },
    )


# =============================================================================
# SUPERVISOR & MENTOR PORTAL
# =============================================================================


@require_ims_role(is_ims_supervisor_or_mentor, 'Supervisor or Mentor privileges are required.')
def supervisor_dashboard_view(request):
    if is_ims_coordinator(request.user):
        enrollments = InternshipEnrollment.objects.select_related('intern', 'department', 'supervisor', 'program').all()
        projects = InternProject.objects.select_related('department', 'supervisor').all()
    else:
        enrollments = InternshipEnrollment.objects.filter(
            Q(supervisor=request.user) | Q(mentor=request.user)
        ).select_related('intern', 'department', 'supervisor', 'program')
        projects = InternProject.objects.filter(
            Q(supervisor=request.user) | Q(mentor=request.user)
        ).select_related('department', 'supervisor')

    can_create_project = is_ims_supervisor(request.user)
    project_form = InternProjectForm(initial={'supervisor': request.user})

    if request.method == 'POST' and request.POST.get('action') == 'create_project' and can_create_project:
        project_form = InternProjectForm(request.POST, request.FILES)
        if project_form.is_valid():
            prj = project_form.save(commit=False)
            if not is_ims_coordinator(request.user):
                prj.supervisor = request.user
            prj.created_by = request.user
            prj.save()
            log_audit_event(
                action='internships.project.created',
                resource_type='intern_project',
                resource_id=prj.reference_number,
                actor=request.user,
                request=request,
            )
            messages.success(request, f'Project {prj.reference_number} ("{prj.title}") created.')
            return redirect('internships:project_workspace', reference_number=prj.reference_number)

    enr_ids = list(enrollments.values_list('id', flat=True))
    today = timezone.localdate()
    overdue_tasks = InternTask.objects.filter(
        assigned_enrollment_id__in=enr_ids,
        due_date__lt=today,
    ).exclude(status__in=[InternTask.Status.APPROVED, InternTask.Status.COMPLETED, InternTask.Status.CANCELLED]).select_related('project', 'assigned_enrollment__intern')
    pending_submissions = WorkSubmission.objects.filter(
        enrollment_id__in=enr_ids,
        status__in=[WorkSubmission.Status.SUBMITTED, WorkSubmission.Status.UNDER_REVIEW],
    ).select_related('project', 'enrollment__intern')
    pending_reports = WeeklyReport.objects.filter(
        enrollment_id__in=enr_ids,
        status=WeeklyReport.Status.SUBMITTED,
    ).select_related('enrollment__intern')
    upcoming_sessions = MentoringSession.objects.filter(
        enrollment_id__in=enr_ids,
        session_date__gte=timezone.now() - timedelta(days=1),
    ).select_related('enrollment__intern', 'project')[:10]

    return render(
        request,
        'internships/portal_supervisor_dashboard.html',
        {
            'enrollments': enrollments,
            'projects': projects,
            'can_create_project': can_create_project,
            'project_form': project_form,
            'overdue_tasks': overdue_tasks,
            'pending_submissions': pending_submissions,
            'pending_reports': pending_reports,
            'upcoming_sessions': upcoming_sessions,
            **_ims_nav_context(request.user),
        },
    )


@login_required(login_url='/internships/login/')
def supervisor_intern_detail_view(request, reference_number: str):
    enrollment = get_object_or_404(
        InternshipEnrollment.objects.select_related('intern', 'department', 'supervisor', 'mentor', 'program'),
        reference_number=reference_number,
    )
    if not (can_manage_enrollment_as_supervisor(request.user, enrollment) or enrollment.mentor_id == request.user.pk):
        raise PermissionDenied('You are not assigned as supervisor or mentor for this intern.')

    is_supervisor_for_enr = can_manage_enrollment_as_supervisor(request.user, enrollment)
    criteria = list(
        EvaluationCriterion.objects.filter(is_active=True).filter(
            Q(program__isnull=True) | Q(program=enrollment.program)
        )
    )
    session_form = MentoringSessionForm()
    session_form.fields['project'].queryset = InternProject.objects.filter(members__enrollment=enrollment)

    if request.method == 'POST':
        action = request.POST.get('action', '')
        if action == 'review_weekly_report' and is_supervisor_for_enr:
            rep = get_object_or_404(WeeklyReport, pk=request.POST.get('report_id'), enrollment=enrollment)
            new_st = (request.POST.get('status') or '').strip()
            fb = (request.POST.get('supervisor_feedback') or '').strip()
            if new_st in {WeeklyReport.Status.APPROVED, WeeklyReport.Status.CORRECTION_REQUIRED}:
                rep.status = new_st
                rep.supervisor_feedback = fb
                rep.reviewed_by = request.user
                rep.reviewed_at = timezone.now()
                rep.save()
                notify_ims_user(
                    recipient=enrollment.intern,
                    event_type='weekly_report_reviewed',
                    subject=f'Weekly Report {rep.get_status_display()}: {rep.period_start} to {rep.period_end}',
                    body=f'Your weekly report was marked {rep.get_status_display()}.\n\nFeedback: {fb}',
                    target_url=f'/internships/portal/intern/{enrollment.reference_number}/reports/',
                )
                messages.success(request, f'Weekly report marked {rep.get_status_display()}.')
            return redirect('internships:supervisor_intern_detail', reference_number=enrollment.reference_number)

        elif action == 'approve_attendance' and is_supervisor_for_enr:
            att = get_object_or_404(AttendanceRecord, pk=request.POST.get('attendance_id'), enrollment=enrollment)
            att.supervisor_approved = True
            att.approved_by = request.user
            att.save(update_fields=['supervisor_approved', 'approved_by'])
            messages.success(request, f'Approved attendance for {att.work_date}.')
            return redirect('internships:supervisor_intern_detail', reference_number=enrollment.reference_number)

        elif action == 'decide_leave' and is_supervisor_for_enr:
            lv = get_object_or_404(LeaveRequest, pk=request.POST.get('leave_id'), enrollment=enrollment)
            st = (request.POST.get('status') or '').strip()
            if st in {LeaveRequest.Status.APPROVED, LeaveRequest.Status.REJECTED}:
                lv.status = st
                lv.reviewed_by = request.user
                lv.decision_notes = (request.POST.get('decision_notes') or '').strip()
                lv.save()
                messages.success(request, f'Leave request marked {lv.get_status_display()}.')
            return redirect('internships:supervisor_intern_detail', reference_number=enrollment.reference_number)

        elif action == 'log_mentoring_session':
            session_form = MentoringSessionForm(request.POST)
            session_form.fields['project'].queryset = InternProject.objects.filter(members__enrollment=enrollment)
            if session_form.is_valid():
                sess = session_form.save(commit=False)
                sess.enrollment = enrollment
                sess.host = request.user
                sess.save()
                messages.success(request, 'Mentoring session logged.')
                return redirect('internships:supervisor_intern_detail', reference_number=enrollment.reference_number)

        elif action == 'record_evaluation':
            eval_type = (request.POST.get('evaluation_type') or InternEvaluation.EvaluationType.PERIODIC).strip()
            if not is_supervisor_for_enr:
                eval_type = InternEvaluation.EvaluationType.MENTOR_FEEDBACK
            scores_list = []
            for crit in criteria:
                raw_s = (request.POST.get(f'crit_{crit.pk}') or '80').strip()
                try:
                    s_val = min(Decimal('100'), max(Decimal('0'), Decimal(raw_s)))
                except Exception:
                    s_val = Decimal('80')
                scores_list.append({'criterion': crit.name, 'weight': crit.weight, 'score': float(s_val)})
            overall = compute_weighted_score(scores_list) if scores_list else Decimal(request.POST.get('manual_score') or '80')
            rec_comp = bool(request.POST.get('recommend_completion')) and is_supervisor_for_enr

            ev = InternEvaluation.objects.create(
                enrollment=enrollment,
                evaluator=request.user,
                evaluation_type=eval_type,
                criteria_scores_json=scores_list,
                overall_score=overall,
                strengths=(request.POST.get('strengths') or '').strip(),
                areas_for_improvement=(request.POST.get('areas_for_improvement') or '').strip(),
                feedback_to_intern=(request.POST.get('feedback_to_intern') or '').strip(),
                private_notes=(request.POST.get('private_notes') or '').strip(),
                recommend_completion=rec_comp,
            )
            if rec_comp:
                enrollment.supervisor_completion_recommended = True
                enrollment.supervisor_recommendation_notes = ev.feedback_to_intern or ev.strengths
                enrollment.supervisor_recommended_at = timezone.now()
                if enrollment.status == InternshipEnrollment.Status.ACTIVE:
                    enrollment.status = InternshipEnrollment.Status.COMPLETION_REQUESTED
                enrollment.save()
            log_audit_event(
                action='internships.evaluation.recorded',
                resource_type='intern_evaluation',
                resource_id=str(ev.pk),
                actor=request.user,
                request=request,
                metadata={'enrollment': enrollment.reference_number, 'type': eval_type, 'score': str(overall)},
            )
            notify_ims_user(
                recipient=enrollment.intern,
                event_type='evaluation_recorded',
                subject=f'Performance Evaluation Recorded ({ev.get_evaluation_type_display()})',
                body=f'Your {ev.get_evaluation_type_display()} has been recorded with an overall score of {ev.overall_score}%.',
                target_url='/internships/portal/intern/',
            )
            messages.success(request, f'Evaluation saved (Overall Weighted Score: {overall}%).')
            return redirect('internships:supervisor_intern_detail', reference_number=enrollment.reference_number)

        elif action == 'recommend_completion' and is_supervisor_for_enr:
            enrollment.supervisor_completion_recommended = True
            enrollment.supervisor_recommendation_notes = (request.POST.get('recommendation_notes') or '').strip()
            enrollment.supervisor_recommended_at = timezone.now()
            if enrollment.status in {InternshipEnrollment.Status.ACTIVE, InternshipEnrollment.Status.ONBOARDING}:
                enrollment.status = InternshipEnrollment.Status.COMPLETION_REQUESTED
            enrollment.save()
            log_audit_event(
                action='internships.completion.recommended',
                resource_type='internship_enrollment',
                resource_id=enrollment.reference_number,
                actor=request.user,
                request=request,
            )
            messages.success(request, 'Completion recommendation recorded and forwarded to coordinator/director for final approval.')
            return redirect('internships:supervisor_intern_detail', reference_number=enrollment.reference_number)

        elif action == 'send_announcement':
            body = (request.POST.get('body') or '').strip()
            if body:
                WorkspaceComment.objects.create(
                    channel_type=WorkspaceComment.ChannelType.ANNOUNCEMENT,
                    enrollment=enrollment,
                    author=request.user,
                    body=body,
                )
                notify_ims_user(
                    recipient=enrollment.intern,
                    event_type='supervisor_announcement',
                    subject=f'Supervisor Message for {enrollment.reference_number}',
                    body=body[:500],
                    target_url='/internships/portal/intern/',
                )
                messages.success(request, 'Message sent to intern.')
            return redirect('internships:supervisor_intern_detail', reference_number=enrollment.reference_number)

    # Strictly filter out sensitive identity documents from non-coordinator supervisors (Section 7)
    onboarding_qs = enrollment.onboarding_records.select_related('requirement').all()
    if not is_ims_coordinator(request.user):
        onboarding_qs = onboarding_qs.filter(requirement__is_sensitive_identity_doc=False)

    return render(
        request,
        'internships/portal_supervisor_intern_detail.html',
        {
            'enrollment': enrollment,
            'is_supervisor_for_enr': is_supervisor_for_enr,
            'readiness': enrollment.evaluate_completion_readiness(),
            'onboarding_records': onboarding_qs,
            'projects': InternProject.objects.filter(members__enrollment=enrollment).distinct(),
            'tasks': enrollment.assigned_tasks.select_related('project').all(),
            'submissions': enrollment.work_submissions.select_related('project').all(),
            'reports': enrollment.weekly_reports.all(),
            'attendance_records': enrollment.attendance_records.all()[:14] if enrollment.attendance_enabled else [],
            'leave_requests': enrollment.leave_requests.all()[:10] if enrollment.attendance_enabled else [],
            'evaluations': enrollment.evaluations.select_related('evaluator').all(),
            'mentoring_sessions': enrollment.mentoring_sessions.select_related('host', 'project').all(),
            'criteria': criteria,
            'eval_types': InternEvaluation.EvaluationType.choices,
            'session_form': session_form,
            **_ims_nav_context(request.user),
        },
    )


# =============================================================================
# RECRUITMENT OFFICER PORTAL (OPPORTUNITIES, PIPELINE, INTERVIEWS, OFFERS, $10 FEE)
# =============================================================================


@require_ims_role(is_ims_recruitment_officer, 'Recruitment Officer, Coordinator, or Administrator access is required.')
def recruitment_dashboard_view(request):
    opportunities = InternshipOpportunity.objects.select_related('department', 'program').annotate(
        app_count=Count('applications')
    )
    apps = InternshipApplication.objects.select_related('opportunity__department', 'applicant').exclude(
        status=InternshipApplication.Status.DRAFT
    )
    st_filter = (request.GET.get('status') or '').strip()
    fee_filter = (request.GET.get('fee_status') or '').strip()
    opp_filter = (request.GET.get('opportunity') or '').strip()
    if st_filter:
        apps = apps.filter(status=st_filter)
    if fee_filter:
        apps = apps.filter(fee_status=fee_filter)
    if opp_filter:
        apps = apps.filter(opportunity_id=opp_filter)

    if request.method == 'POST' and request.POST.get('action') == 'set_opportunity_status':
        opp = get_object_or_404(InternshipOpportunity, pk=request.POST.get('opportunity_id'))
        new_st = (request.POST.get('status') or '').strip()
        if new_st in dict(InternshipOpportunity.Status.choices):
            opp.status = new_st
            opp.save(update_fields=['status', 'updated_at'])
            log_audit_event(
                action='internships.opportunity.status_changed',
                resource_type='internship_opportunity',
                resource_id=opp.reference_number,
                actor=request.user,
                request=request,
                metadata={'status': new_st},
            )
            messages.success(request, f'{opp.reference_number} status updated to {opp.get_status_display()}.')
        return redirect('internships:recruitment_dashboard')

    return render(
        request,
        'internships/portal_recruitment_dashboard.html',
        {
            'opportunities': opportunities,
            'applications': apps[:100],
            'status_choices': InternshipApplication.Status.choices,
            'fee_choices': InternshipApplication.FeeStatus.choices,
            'opp_status_choices': InternshipOpportunity.Status.choices,
            'filters': {'status': st_filter, 'fee_status': fee_filter, 'opportunity': opp_filter},
            **_ims_nav_context(request.user),
        },
    )


@require_ims_role(is_ims_recruitment_officer, 'Recruitment Officer or Administrator access is required.')
def recruitment_opportunity_form_view(request, slug: str | None = None):
    opp = get_object_or_404(InternshipOpportunity, slug=slug) if slug else None
    if request.method == 'POST':
        form = InternshipOpportunityForm(request.POST, instance=opp)
        if form.is_valid():
            obj = form.save(commit=False)
            if not obj.pk:
                obj.created_by = request.user
            obj.save()
            log_audit_event(
                action='internships.opportunity.saved',
                resource_type='internship_opportunity',
                resource_id=obj.reference_number,
                actor=request.user,
                request=request,
                metadata={'status': obj.status, 'fee': f'{obj.application_fee_currency} {obj.application_fee_amount}'},
            )
            messages.success(request, f'Opportunity {obj.reference_number} ("{obj.title}") saved.')
            return redirect('internships:recruitment_dashboard')
    else:
        form = InternshipOpportunityForm(instance=opp, initial={'assigned_recruitment_officer': request.user} if not opp else None)

    return render(
        request,
        'internships/portal_opportunity_form.html',
        {'form': form, 'opportunity': opp, **_ims_nav_context(request.user)},
    )


@require_ims_role(is_ims_recruitment_officer, 'Recruitment Officer or Administrator access is required.')
def recruitment_application_review_view(request, application_number: str):
    app = get_object_or_404(
        InternshipApplication.objects.select_related('opportunity__department', 'applicant').prefetch_related(
            'documents', 'reviews__reviewer', 'interviews__panel_members'
        ),
        application_number=application_number,
    )
    criteria = app.opportunity.selection_criteria_json or InternshipOpportunity.DEFAULT_CRITERIA
    interview_form = InterviewScheduleForm(initial={'time_zone': app.time_zone or 'Africa/Nairobi'})
    offer_form = InternshipOfferForm(
        instance=getattr(app, 'offer', None),
        initial={
            'department': app.opportunity.department,
            'supervisor': app.opportunity.default_supervisor,
            'work_arrangement': app.opportunity.work_arrangement,
            'start_date': app.opportunity.expected_start_date or (timezone.localdate() + timedelta(days=14)),
            'end_date': app.opportunity.expected_end_date or (timezone.localdate() + timedelta(days=104)),
            'compensation_summary': app.opportunity.compensation_details or app.opportunity.get_compensation_type_display(),
            'acceptance_deadline': timezone.localdate() + timedelta(days=10),
            'terms_and_conditions': (
                'This offer is contingent upon completion of mandatory onboarding agreements, adherence to Multition Health Tech '
                'confidentiality, intellectual property, and data protection standards, and satisfactory completion of assigned supervision milestones.'
            ),
        },
    )

    if request.method == 'POST':
        action = request.POST.get('action', '')
        if action == 'update_pipeline_status':
            new_st = (request.POST.get('status') or '').strip()
            if new_st in dict(InternshipApplication.Status.choices):
                old_st = app.status
                app.status = new_st
                app.save(update_fields=['status', 'updated_at'])
                log_audit_event(
                    action='internships.application.status_changed',
                    resource_type='internship_application',
                    resource_id=app.application_number,
                    actor=request.user,
                    request=request,
                    metadata={'from': old_st, 'to': new_st},
                )
                notify_ims_user(
                    recipient=app.applicant,
                    event_type='application_status_changed',
                    subject=f'Application Status Updated ({app.get_status_display()}): {app.application_number}',
                    body=f'Your application {app.application_number} for {app.opportunity.title} moved to "{app.get_status_display()}".',
                    target_url=f'/internships/portal/applicant/applications/{app.application_number}/',
                )
                messages.success(request, f'Application status moved to {app.get_status_display()}.')
            return redirect('internships:recruitment_application_review', application_number=app.application_number)

        elif action == 'update_fee_status':
            new_fee = (request.POST.get('fee_status') or '').strip()
            reason = (request.POST.get('fee_waiver_reason') or '').strip()
            ref = (request.POST.get('payment_reference') or '').strip()
            review_url = reverse(
                'internships:recruitment_application_review', kwargs={'application_number': app.application_number}
            )
            if new_fee not in dict(InternshipApplication.FeeStatus.choices):
                messages.error(request, 'Unknown fee status.')
                return redirect(review_url)
            old_fee = app.fee_status
            refund_meta = {}

            if new_fee == InternshipApplication.FeeStatus.REFUNDED and old_fee != InternshipApplication.FeeStatus.REFUNDED:
                if old_fee != InternshipApplication.FeeStatus.PAID:
                    messages.error(request, 'Only a paid application fee can be refunded.')
                    return redirect(review_url)
                paid_via_paystack = bool(app.paystack_reference) and app.payment_reference == app.paystack_reference
                outcome = refund_payment(
                    reference=app.payment_reference,
                    paid_via_paystack=paid_via_paystack,
                    reason=reason,
                )
                if not outcome.ok:
                    messages.error(request, f'Refund not recorded: {outcome.error}')
                    return redirect(review_url)
                refund_meta = {'refund_reference': outcome.refund_reference, 'refund_mode': outcome.mode, 'reason': reason[:200]}
            elif new_fee == InternshipApplication.FeeStatus.WAIVED and not reason:
                messages.error(request, 'Please give a reason for the fee waiver.')
                return redirect(review_url)

            app.fee_status = new_fee
            if ref and not refund_meta:
                app.payment_reference = ref[:140]
            if new_fee == InternshipApplication.FeeStatus.PAID and not app.paid_at:
                app.paid_at = timezone.now()
            if new_fee == InternshipApplication.FeeStatus.PAID and not app.payment_method:
                app.payment_method = 'Verified by recruitment'
            if new_fee == InternshipApplication.FeeStatus.WAIVED:
                app.fee_waiver_reason = reason
            app.fee_verified_by = request.user
            app.save()
            log_audit_event(
                action='internships.fee.status_updated',
                resource_type='internship_application',
                resource_id=app.application_number,
                actor=request.user,
                request=request,
                metadata={'fee_status': new_fee, 'previous': old_fee, 'reference': app.payment_reference, **refund_meta},
            )
            if new_fee == InternshipApplication.FeeStatus.PAID and old_fee != InternshipApplication.FeeStatus.PAID:
                send_application_fee_receipt(app)
            if refund_meta:
                notify_ims_user(
                    recipient=app.applicant,
                    event_type='application_fee_refunded',
                    subject=f'Application fee refunded: {app.application_number}',
                    body=(
                        f'Your {app.fee_currency} {app.fee_amount} application fee for {app.opportunity.title} has been refunded.\n'
                        f'Refund reference: {refund_meta["refund_reference"]}\n'
                        'Card and mobile-money refunds usually take a few business days to appear.'
                    ),
                    target_url=f'/internships/portal/applicant/applications/{app.application_number}/',
                )
                messages.success(request, f'Refund {refund_meta["refund_reference"]} issued and the applicant was notified.')
            else:
                messages.success(request, f'Application fee status updated to {app.get_fee_status_display()}.')
            return redirect(review_url)

        elif action == 'save_review':
            scores = []
            for idx, item in enumerate(criteria):
                raw_s = (request.POST.get(f'crit_score_{idx}') or '75').strip()
                try:
                    val = min(Decimal('100'), max(Decimal('0'), Decimal(raw_s)))
                except Exception:
                    val = Decimal('75')
                scores.append({'criterion': item['name'], 'weight': item['weight'], 'score': float(val)})
            weighted = compute_weighted_score(scores)
            rec = (request.POST.get('recommendation') or ApplicationReview.Recommendation.YES).strip()
            notes = (request.POST.get('private_notes') or '').strip()
            ApplicationReview.objects.update_or_create(
                application=app,
                reviewer=request.user,
                defaults={
                    'criteria_scores_json': scores,
                    'weighted_score': weighted,
                    'recommendation': rec,
                    'private_notes': notes,
                },
            )
            if app.status == InternshipApplication.Status.SUBMITTED:
                app.status = InternshipApplication.Status.UNDER_REVIEW
                app.save(update_fields=['status', 'updated_at'])
            messages.success(request, f'Weighted review recorded ({weighted}%). Internal notes stay private from applicant.')
            return redirect('internships:recruitment_application_review', application_number=app.application_number)

        elif action == 'schedule_interview':
            interview_form = InterviewScheduleForm(request.POST)
            if interview_form.is_valid():
                iv = interview_form.save(commit=False)
                iv.application = app
                iv.created_by = request.user
                iv.save()
                interview_form.save_m2m()
                app.status = InternshipApplication.Status.INTERVIEW_INVITED
                app.save(update_fields=['status', 'updated_at'])
                log_audit_event(
                    action='internships.interview.scheduled',
                    resource_type='interview_schedule',
                    resource_id=str(iv.pk),
                    actor=request.user,
                    request=request,
                    metadata={'application': app.application_number, 'type': iv.interview_type},
                )
                notify_ims_user(
                    recipient=app.applicant,
                    event_type='interview_invited',
                    subject=f'Interview Invitation: {app.opportunity.title} ({app.application_number})',
                    body=(
                        f'You are invited to a {iv.get_interview_type_display()} on {iv.scheduled_at:%d %b %Y %H:%M} '
                        f'({iv.time_zone}). Location/Link: {iv.location_or_url}. Please respond in your portal.'
                    ),
                    target_url=f'/internships/portal/applicant/applications/{app.application_number}/',
                )
                messages.success(request, 'Interview scheduled and applicant notified.')
                return redirect('internships:recruitment_application_review', application_number=app.application_number)

        elif action == 'record_interview_outcome':
            iv = get_object_or_404(InterviewSchedule, pk=request.POST.get('interview_id'), application=app)
            score_raw = (request.POST.get('score') or '').strip()
            if score_raw:
                try:
                    iv.score = min(Decimal('100'), max(Decimal('0'), Decimal(score_raw)))
                except Exception:
                    pass
            iv.outcome = (request.POST.get('outcome') or iv.outcome).strip()
            iv.private_notes = (request.POST.get('private_notes') or '').strip()
            iv.follow_up_actions = (request.POST.get('follow_up_actions') or '').strip()
            iv.save()
            app.status = InternshipApplication.Status.INTERVIEW_COMPLETED
            app.save(update_fields=['status', 'updated_at'])
            messages.success(request, 'Interview score and outcome saved.')
            return redirect('internships:recruitment_application_review', application_number=app.application_number)

        elif action == 'issue_offer':
            offer_form = InternshipOfferForm(request.POST, instance=getattr(app, 'offer', None))
            if offer_form.is_valid():
                cd = offer_form.cleaned_data
                offer = issue_internship_offer(
                    application=app,
                    department=cd['department'],
                    supervisor=cd['supervisor'],
                    work_arrangement=cd['work_arrangement'],
                    start_date=cd['start_date'],
                    end_date=cd['end_date'],
                    compensation_summary=cd['compensation_summary'],
                    terms_and_conditions=cd['terms_and_conditions'],
                    acceptance_deadline=cd['acceptance_deadline'],
                    issued_by=request.user,
                    request=request,
                )
                messages.success(request, f'Formal offer letter {offer.offer_number} generated (PDF) and sent to applicant.')
                return redirect('internships:recruitment_application_review', application_number=app.application_number)

    return render(
        request,
        'internships/portal_recruitment_review.html',
        {
            'application': app,
            'criteria': criteria,
            'interview_form': interview_form,
            'offer_form': offer_form,
            'status_choices': InternshipApplication.Status.choices,
            'fee_choices': InternshipApplication.FeeStatus.choices,
            'rec_choices': ApplicationReview.Recommendation.choices,
            'outcome_choices': InterviewSchedule.Outcome.choices,
            **_ims_nav_context(request.user),
        },
    )


# =============================================================================
# COORDINATOR & ADMINISTRATOR / DIRECTOR DASHBOARD, CERTIFICATES, ALUMNI, EXPORTS
# =============================================================================


@require_ims_role(is_ims_coordinator, 'Internship Coordinator or Administrator/Director access is required.')
def admin_coordinator_dashboard_view(request):
    if request.method == 'POST':
        action = request.POST.get('action', '')
        if action == 'assign_supervisor_mentor':
            enr = get_object_or_404(InternshipEnrollment, pk=request.POST.get('enrollment_id'))
            dept_id = request.POST.get('department_id')
            sup_id = request.POST.get('supervisor_id')
            men_id = request.POST.get('mentor_id')
            if dept_id:
                enr.department_id = dept_id
            enr.supervisor = User.objects.filter(pk=sup_id).first() if sup_id else None
            enr.mentor = User.objects.filter(pk=men_id).first() if men_id else None
            enr.save()
            log_audit_event(
                action='internships.supervisor.assigned',
                resource_type='internship_enrollment',
                resource_id=enr.reference_number,
                actor=request.user,
                request=request,
                metadata={
                    'supervisor': enr.supervisor.email if enr.supervisor else '',
                    'mentor': enr.mentor.email if enr.mentor else '',
                },
            )
            messages.success(request, f'Updated supervisor/mentor assignment for {enr.reference_number}.')
            return redirect('internships:admin_dashboard')

        elif action == 'approve_completion':
            enr = get_object_or_404(InternshipEnrollment, pk=request.POST.get('enrollment_id'))
            notes = (request.POST.get('approval_notes') or '').strip()
            try:
                approve_internship_completion(
                    enrollment=enr,
                    approver=request.user,
                    notes=notes,
                    move_to_alumni=True,
                    request=request,
                )
                messages.success(request, f'Completion approved for {enr.reference_number} and intern transitioned to Alumni.')
            except ValidationError as exc:
                messages.error(request, '; '.join(exc.messages))
            return redirect('internships:admin_dashboard')

        elif action == 'issue_certificate':
            enr = get_object_or_404(InternshipEnrollment, pk=request.POST.get('enrollment_id'))
            ctype = (request.POST.get('certificate_type') or IssuedCertificate.CertificateType.COMPLETION).strip()
            tpl = CertificateTemplate.objects.filter(pk=request.POST.get('template_id')).first() if request.POST.get('template_id') else None
            custom_title = (request.POST.get('custom_title') or '').strip()
            try:
                cert = issue_official_certificate(
                    enrollment=enr,
                    issued_by=request.user,
                    certificate_type=ctype,
                    template=tpl,
                    custom_title=custom_title,
                    request=request,
                )
                messages.success(request, f'Official A4 landscape PDF certificate {cert.certificate_number} issued with QR verification.')
            except ValidationError as exc:
                messages.error(request, '; '.join(exc.messages))
            return redirect('internships:admin_dashboard')

        elif action == 'revoke_certificate':
            cert = get_object_or_404(IssuedCertificate, pk=request.POST.get('certificate_id'))
            reason = (request.POST.get('revocation_reason') or '').strip()
            try:
                revoke_certificate(certificate=cert, actor=request.user, reason=reason, request=request)
                messages.warning(request, f'Certificate {cert.certificate_number} has been revoked.')
            except ValidationError as exc:
                messages.error(request, '; '.join(exc.messages))
            return redirect('internships:admin_dashboard')

    dept_filter = (request.GET.get('department') or '').strip()
    cat_filter = (request.GET.get('category') or '').strip()
    status_filter = (request.GET.get('status') or '').strip()

    enrollments = InternshipEnrollment.objects.select_related('intern', 'department', 'supervisor', 'mentor', 'program')
    if dept_filter:
        enrollments = enrollments.filter(department_id=dept_filter)
    if cat_filter:
        enrollments = enrollments.filter(category=cat_filter)
    if status_filter:
        enrollments = enrollments.filter(status=status_filter)

    today = timezone.localdate()
    kpis = {
        'total_opportunities': InternshipOpportunity.objects.count(),
        'open_opportunities': InternshipOpportunity.objects.filter(status=InternshipOpportunity.Status.PUBLISHED).count(),
        'total_applications': InternshipApplication.objects.exclude(status=InternshipApplication.Status.DRAFT).count(),
        'awaiting_review': InternshipApplication.objects.filter(status__in=[InternshipApplication.Status.SUBMITTED, InternshipApplication.Status.UNDER_REVIEW]).count(),
        'shortlisted': InternshipApplication.objects.filter(status=InternshipApplication.Status.SHORTLISTED).count(),
        'interviews_scheduled': InterviewSchedule.objects.filter(outcome=InterviewSchedule.Outcome.PENDING).count(),
        'accepted_applicants': InternshipApplication.objects.filter(status=InternshipApplication.Status.ACCEPTED).count(),
        'active_interns': InternshipEnrollment.objects.filter(status__in=[InternshipEnrollment.Status.ONBOARDING, InternshipEnrollment.Status.ACTIVE, InternshipEnrollment.Status.COMPLETION_REQUESTED]).count(),
        'active_projects': InternProject.objects.filter(status__in=[InternProject.Status.IN_PROGRESS, InternProject.Status.UNDER_REVIEW]).count(),
        'overdue_tasks': InternTask.objects.filter(due_date__lt=today).exclude(status__in=[InternTask.Status.APPROVED, InternTask.Status.COMPLETED, InternTask.Status.CANCELLED]).count(),
        'pending_submissions': WorkSubmission.objects.filter(status__in=[WorkSubmission.Status.SUBMITTED, WorkSubmission.Status.UNDER_REVIEW]).count(),
        'revision_requests': WorkSubmission.objects.filter(status=WorkSubmission.Status.REVISION_REQUIRED).count(),
        'completed_internships': InternshipEnrollment.objects.filter(status__in=[InternshipEnrollment.Status.COMPLETED, InternshipEnrollment.Status.ALUMNI]).count(),
        'certificates_issued': IssuedCertificate.objects.filter(status=IssuedCertificate.Status.VALID).count(),
        'paid_fees_count': InternshipApplication.objects.filter(fee_status=InternshipApplication.FeeStatus.PAID).count(),
    }

    dept_breakdown = list(
        InternshipEnrollment.objects.values('department__name').annotate(total=Count('id')).order_by('-total')
    )
    supervisor_breakdown = list(
        InternshipEnrollment.objects.filter(supervisor__isnull=False)
        .values('supervisor__full_name', 'supervisor__email')
        .annotate(total=Count('id'))
        .order_by('-total')
    )
    enrollment_rows = [{'enrollment': e, 'readiness': e.evaluate_completion_readiness()} for e in enrollments[:60]]
    alumni_enrollments = InternshipEnrollment.objects.filter(
        status__in=[InternshipEnrollment.Status.COMPLETED, InternshipEnrollment.Status.ALUMNI]
    ).select_related('intern', 'department', 'supervisor').prefetch_related('certificates')

    return render(
        request,
        'internships/portal_admin_dashboard.html',
        {
            'kpis': kpis,
            'dept_breakdown': dept_breakdown,
            'supervisor_breakdown': supervisor_breakdown,
            'enrollment_rows': enrollment_rows,
            'alumni_enrollments': alumni_enrollments[:50],
            'certificates': IssuedCertificate.objects.select_related('enrollment__intern', 'template')[:50],
            'certificate_templates': CertificateTemplate.objects.filter(is_active=True),
            'certificate_types': IssuedCertificate.CertificateType.choices,
            'departments': Department.objects.all(),
            'categories': InternshipCategory.choices,
            'enrollment_statuses': InternshipEnrollment.Status.choices,
            'staff_users': User.objects.filter(is_active=True).order_by('full_name', 'email')[:100],
            'filters': {'department': dept_filter, 'category': cat_filter, 'status': status_filter},
            **_ims_nav_context(request.user),
        },
    )


@require_ims_role(is_ims_coordinator, 'Coordinator or Administrator access required for exports.')
def admin_export_view(request, dataset: str, fmt: str):
    if dataset == 'applications':
        headers = ['Application #', 'Applicant', 'Email', 'Opportunity', 'Department', 'Status', 'Fee', 'Fee Status', 'Payment Ref', 'Submitted']
        rows = [
            [
                a.application_number,
                a.full_legal_name,
                a.email,
                a.opportunity.title,
                a.opportunity.department.name,
                a.get_status_display(),
                f'{a.fee_currency} {a.fee_amount}',
                a.get_fee_status_display(),
                a.payment_reference,
                a.submitted_at.strftime('%Y-%m-%d') if a.submitted_at else '',
            ]
            for a in InternshipApplication.objects.select_related('opportunity__department').all()[:1000]
        ]
        title = 'Internship Applications Report'
    elif dataset == 'certificates':
        headers = ['Certificate #', 'Recipient', 'Type', 'Title', 'Department', 'Status', 'Issued Date']
        rows = [
            [
                c.certificate_number,
                c.recipient_full_name,
                c.get_certificate_type_display(),
                c.internship_or_project_title,
                c.department_name,
                c.get_status_display(),
                c.issued_at.strftime('%Y-%m-%d'),
            ]
            for c in IssuedCertificate.objects.all()[:1000]
        ]
        title = 'Issued Internship Certificates Report'
    else:
        headers = ['Enrollment #', 'Intern', 'Email', 'Title', 'Department', 'Supervisor', 'Category', 'Status', 'Start', 'End']
        rows = [
            [
                e.reference_number,
                e.intern.full_name,
                e.intern.email,
                e.title,
                e.department.name,
                (e.supervisor.full_name or e.supervisor.email) if e.supervisor else '',
                e.get_category_display(),
                e.get_status_display(),
                e.start_date.isoformat() if e.start_date else '',
                e.expected_end_date.isoformat() if e.expected_end_date else '',
            ]
            for e in InternshipEnrollment.objects.select_related('intern', 'department', 'supervisor').all()[:1000]
        ]
        title = 'Internship Enrollments & Alumni Report'

    if fmt == 'csv':
        data = build_csv_export(headers, rows)
        resp = HttpResponse(data, content_type='text/csv; charset=utf-8')
        resp['Content-Disposition'] = f'attachment; filename="multition_ims_{dataset}.csv"'
        return resp
    if fmt == 'xlsx':
        data = build_xlsx_export(dataset.title(), headers, rows)
        resp = HttpResponse(
            data,
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        resp['Content-Disposition'] = f'attachment; filename="multition_ims_{dataset}.xlsx"'
        return resp
    if fmt == 'pdf':
        data = build_pdf_summary_report(title, headers, rows)
        resp = HttpResponse(data, content_type='application/pdf')
        resp['Content-Disposition'] = f'attachment; filename="multition_ims_{dataset}.pdf"'
        return resp
    raise Http404('Unsupported export format.')


# =============================================================================
# AUTHORIZED PRIVATE DOCUMENT DOWNLOADS (Section 22)
# =============================================================================


@login_required(login_url='/internships/login/')
def download_application_document_view(request, doc_id):
    doc = get_object_or_404(ApplicationDocument.objects.select_related('application__opportunity'), pk=doc_id)
    if not can_view_application(request.user, doc.application):
        raise PermissionDenied('Not authorized to access this application document.')
    if not doc.file:
        raise Http404('File not available.')
    return FileResponse(doc.file.open('rb'), as_attachment=True, filename=doc.original_filename or os.path.basename(doc.file.name))


@login_required(login_url='/internships/login/')
def download_offer_pdf_view(request, offer_number: str):
    offer = get_object_or_404(InternshipOffer.objects.select_related('application'), offer_number=offer_number)
    if not can_view_application(request.user, offer.application):
        raise PermissionDenied('Not authorized to download this offer letter.')
    if not offer.offer_pdf_file:
        raise Http404('Offer PDF not generated.')
    return FileResponse(offer.offer_pdf_file.open('rb'), as_attachment=True, filename=f'{offer.offer_number}.pdf')


@login_required(login_url='/internships/login/')
def download_onboarding_document_view(request, record_id):
    rec = get_object_or_404(OnboardingRecord.objects.select_related('enrollment', 'requirement'), pk=record_id)
    if rec.requirement.is_sensitive_identity_doc:
        if not can_access_sensitive_identity_doc(request.user, rec.enrollment):
            raise PermissionDenied('Sensitive identity documents are strictly restricted from supervisors and other interns.')
    elif not can_view_enrollment(request.user, rec.enrollment):
        raise PermissionDenied('Not authorized to view this onboarding document.')
    if not rec.document_file:
        raise Http404('No document uploaded.')
    log_audit_event(
        action='internships.confidential_doc.accessed',
        resource_type='onboarding_record',
        resource_id=str(rec.pk),
        actor=request.user,
        request=request,
    )
    return FileResponse(rec.document_file.open('rb'), as_attachment=True, filename=os.path.basename(rec.document_file.name))


@login_required(login_url='/internships/login/')
def download_submission_attachment_view(request, attachment_id):
    att = get_object_or_404(
        SubmissionAttachment.objects.select_related('version__submission__enrollment', 'version__submission__project'),
        pk=attachment_id,
    )
    if not can_view_submission(request.user, att.version.submission):
        raise PermissionDenied('Not authorized to access this submission attachment.')
    if not att.file:
        raise Http404('File not available.')
    return FileResponse(att.file.open('rb'), as_attachment=True, filename=att.original_filename or os.path.basename(att.file.name))


@login_required(login_url='/internships/login/')
def download_certificate_pdf_view(request, certificate_number: str):
    cert = get_object_or_404(IssuedCertificate.objects.select_related('enrollment'), certificate_number=certificate_number)
    if not can_view_enrollment(request.user, cert.enrollment):
        raise PermissionDenied('Not authorized to download this certificate PDF.')
    if not cert.pdf_file:
        raise Http404('Certificate PDF not available.')
    return FileResponse(cert.pdf_file.open('rb'), as_attachment=True, filename=f'{cert.certificate_number}.pdf')
