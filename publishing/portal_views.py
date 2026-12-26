"""Authenticated Author, Reviewer, Editorial, Publisher Production, and Administrator Portal views (Spec v2)."""

from __future__ import annotations

import os
import uuid
from datetime import timedelta
from decimal import Decimal
from functools import wraps
from statistics import median

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Sum
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from accounts.profile_media import ProfilePhotoForm
from multition.addresses import main_url
from multition.form_ids import own_ids
from publishing.profiles import public_page_status
from accounts.access import allowed, can, can_anywhere
from accounts.audit import events_visible_to, log_audit_event
from accounts.email_verification import require_verified_email, send_verification_email
from accounts.models import AuditEvent, UserRoleAssignment
from accounts.permissions import require_action
from accounts.portals import PUBLISHING
from accounts.role_registry import roles_with
from payments import paystack as paystack_core
from payments.fees import attach_journal_fees, journal_fees
from chat.conversations import unread_total
from publishing.chat_rules import conversations
from publishing.access_rules import (
    HANDLE_PAPER,
    ISSUE_CERTIFICATES,
    MANAGE_FEES,
    OPEN_PAPER,
    PRODUCE_PAPER,
    RESOLVE_APPEAL,
    REVIEW_PAPERS,
    VIEW_FEES,
    VIEW_REPORTS,
    open_to_author,
)
from publishing.forms import (
    AIEditorialReviewForm,
    AssignReviewerForm,
    AuthorProfileForm,
    EditorialDecisionForm,
    IntegrityAllegationCaseForm,
    ManuscriptAppealForm,
    ManuscriptRevisionForm,
    ManuscriptSubmissionForm,
    PeerReviewSubmissionForm,
    PublicationProductionForm,
    PublishingFeeInvoiceForm,
    ResearchIntegrityForm,
    SimilarityEditorialReviewForm,
)
from publishing.models import (
    AIDetectionReport,
    EditorialDecisionRecord,
    ExternalProviderConfig,
    IntegrityAllegationCase,
    Journal,
    Manuscript,
    ManuscriptAppeal,
    ManuscriptAuthor,
    ManuscriptVersion,
    PeerReview,
    PublicationRecord,
    PublishingFeeInvoice,
    PublishingNotification,
    ReadingHelpConsent,
    ResearchIntegrityCheck,
    SimilarityReport,
    SupplementaryFile,
    VerificationReport,
)
from publishing.permissions import (
    can_edit_manuscript_as_author,
    editors_to_tell,
    enforce_editor,
    enforce_paper,
    get_or_create_author_profile,
    is_double_blind_masked_for_user,
    is_manuscript_author,
    is_publishing_reviewer,
    my_places,
    opens_as_author,
)
from publishing.services import orcid as orcid_client
from publishing.services.blinding import (
    BlindingRefused,
    Identity,
    make_review_copy,
    review_copy_name,
    review_copy_of,
)
from publishing.services.downloads import build_high_throughput_file_response
from publishing.services.lifecycle import (
    StatusChangedError,
    can_transition_status,
    transition_manuscript_status,
    verify_and_record_fee_webhook,
)
from publishing.services import fees, reading_help, review_rules
from publishing.services.notifications import notify_user
from publishing.services.payments import apply_discount_code as apply_invoice_discount_code
from publishing.services.payments import discount_key as invoice_discount_key
from publishing.services.payments import start_invoice_checkout
from payments.models import DiscountRedemption, PaymentCheckout
from publishing.services.publisher_engine import (
    finalize_official_publication_pdf,
    generate_publication_preview_pdf,
)
from publishing.services.crossref import is_connected as crossref_is_connected
from publishing.services.rate_limit import (
    check_rate_limit,
    rate_limit_exceeded_response,
)
from publishing.services.screening_providers import (
    attempt_crossref_doi_registration,
    record_manual_screening_or_waiver,
    reserve_doi_for_publication,
)
from publishing.services.verification_engine import (
    build_verification_report_pdf_bytes_cached,
)
from publishing.tasks import dispatch_verification_pipeline
from research.calls import call_of, journal_of, note_answer, open_call

LOGIN_URL = '/publishing/login/'


def _paginate(request, queryset, per_page: int = 20):
    paginator = Paginator(queryset, per_page)
    page_obj = paginator.get_page(request.GET.get('page'))
    params = request.GET.copy()
    params.pop('page', None)
    return page_obj, params.urlencode()


def _report_changed_paper(view):
    """When someone else was faster, say so and show the paper as it is now."""

    @wraps(view)
    def wrapped(request, *args, **kwargs):
        try:
            return view(request, *args, **kwargs)
        except StatusChangedError as error:
            messages.error(request, error.messages[0])
            return redirect(request.path)

    return wrapped


def _lock_draft(draft: Manuscript | None) -> None:
    """Inside the transaction that saves a draft: it must not have been sent in another tab meanwhile."""
    if draft is None:
        return
    current = Manuscript.objects.select_for_update().get(pk=draft.pk)
    # A paper that waits for its submission fee was sent too, although it still has the status of a draft.
    if current.status != Manuscript.Status.DRAFT or current.submission_held:
        raise StatusChangedError()


def _replace_authors(paper, rows) -> list[ManuscriptAuthor]:
    """The author list of a draft is written again on every save. Who said "not me" stays marked."""
    denied = {row.email.lower(): row.denied_at for row in paper.authors.filter(denied_at__isnull=False)}
    paper.authors.all().delete()
    return ManuscriptAuthor.objects.bulk_create([
        ManuscriptAuthor(manuscript=paper, denied_at=denied.get(row['email'].lower()), **row) for row in rows
    ])


def _posted_id(request, name: str) -> uuid.UUID:
    """The id of a record in a form. A damaged one is simply not found."""
    try:
        return uuid.UUID(request.POST.get(name, ''))
    except ValueError:
        raise Http404('Record not found.') from None


def _portal_nav_context(user) -> dict:
    is_editor, is_reviewer = can_anywhere(user, HANDLE_PAPER), is_publishing_reviewer(user)
    return {
        # For the menu only. Each page decides again, for the records it shows.
        'is_pub_editor': is_editor,
        'is_pub_reviewer': is_reviewer,
        'chat_unread': unread_total(PUBLISHING, user) if is_editor or is_reviewer else None,
        'is_pub_publisher': can_anywhere(user, PRODUCE_PAPER),
        'is_pub_admin': can_anywhere(user, VIEW_REPORTS),
        'issues_certificates': can_anywhere(user, ISSUE_CERTIFICATES),
        'my_places': my_places(user),
        'unread_pub_notifications': PublishingNotification.objects.filter(recipient=user, is_read=False).count(),
    }


def _parse_authors_lines(raw_text: str, submitting_user, profile) -> list[dict]:
    parsed = []
    for idx, line in enumerate((raw_text or '').splitlines(), start=1):
        s = line.strip()
        if not s:
            continue
        parts = [p.strip() for p in s.split('|')]
        full_name = parts[0] if len(parts) > 0 and parts[0] else (submitting_user.full_name or submitting_user.email)
        dept = parts[1] if len(parts) > 1 else ''
        affil = parts[2] if len(parts) > 2 and parts[2] else (profile.affiliation or 'Independent Researcher')
        city = parts[3] if len(parts) > 3 and parts[3] else (profile.city or 'Nairobi')
        country = parts[4] if len(parts) > 4 and parts[4] else (profile.country or 'Kenya')
        email = parts[5] if len(parts) > 5 and '@' in parts[5] else submitting_user.email
        orcid = parts[6] if len(parts) > 6 else ''
        corr_raw = (parts[7] if len(parts) > 7 else '').lower()
        is_corr = corr_raw in {'yes', 'true', '1', 'corresponding', '*'} or (idx == 1 and not corr_raw)
        credit_roles = parts[8][:240] if len(parts) > 8 else ''
        pub_email_raw = (parts[9] if len(parts) > 9 else '').lower()
        publish_email = pub_email_raw in {'yes', 'true', '1'} if pub_email_raw else is_corr
        is_submitting_email = email.lower() == (submitting_user.email or '').lower()
        parsed.append(
            {
                'order': idx,
                'full_name': full_name,
                'department': dept,
                'affiliation': affil,
                'city': city,
                'country': country,
                'email': email,
                'orcid': orcid,
                'credit_roles': credit_roles,
                'is_corresponding': is_corr,
                'publish_email': publish_email,
                'coauthor_confirmed': is_submitting_email,
                'confirmed_at': timezone.now() if is_submitting_email else None,
            }
        )

    if not parsed:
        parsed.append(
            {
                'order': 1,
                'full_name': submitting_user.full_name or submitting_user.email,
                'department': profile.department or '',
                'affiliation': profile.affiliation or 'Independent Researcher',
                'city': profile.city or 'Nairobi',
                'country': profile.country or 'Kenya',
                'email': submitting_user.email,
                'orcid': profile.orcid or '',
                'credit_roles': '',
                'is_corresponding': True,
                'publish_email': True,
                'coauthor_confirmed': True,
                'confirmed_at': timezone.now(),
            }
        )
    if not any(a['is_corresponding'] for a in parsed):
        parsed[0]['is_corresponding'] = True
        parsed[0]['publish_email'] = True
    return parsed


def _document_type(file_name: str) -> str:
    if file_name.lower().endswith('.pdf'):
        return 'application/pdf'
    return 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'


def _attach_review_copy(form, journal, people, submitter, title: str) -> bool:
    """Put a cleaned copy for blinded reviewers in the form, or tell the author why the file cannot be used."""
    data = form.cleaned_data
    own = data.get('anonymized_review_file')
    try:
        data['anonymized_review_file'] = make_review_copy(journal, data['manuscript_file'], own, Identity(people, submitter), title)
    except BlindingRefused as problem:
        form.add_error('anonymized_review_file' if own else 'manuscript_file', problem)
        return False
    return True


# =============================================================================
# AUTHOR PORTAL
# =============================================================================


@login_required(login_url='/publishing/login/')
def author_dashboard_view(request):
    profile = get_or_create_author_profile(request.user)
    manuscripts_qs = (
        Manuscript.objects.filter(open_to_author(request.user))
        .select_related('journal', 'template_version')
        .prefetch_related('versions__verification_reports')
    )
    notifications = PublishingNotification.objects.filter(recipient=request.user)[:12]
    if request.GET.get('mark_read') == '1':
        PublishingNotification.objects.filter(recipient=request.user, is_read=False).update(is_read=True)
        return redirect('publishing:author_dashboard')

    page_obj, pagination_query = _paginate(request, manuscripts_qs, per_page=20)
    ctx = {
        'profile': profile,
        'manuscripts': page_obj,
        'page_obj': page_obj,
        'pagination_query': pagination_query,
        'notifications': notifications,
        **_portal_nav_context(request.user),
    }
    return render(request, 'publishing/portal_author_dashboard.html', ctx)


@login_required(login_url='/publishing/login/')
def author_profile_view(request):
    profile = get_or_create_author_profile(request.user)
    if request.method == 'POST':
        form = AuthorProfileForm(request.POST, instance=profile)
        if form.is_valid():
            request.user.full_name = form.cleaned_data['full_name']
            request.user.save(update_fields=['full_name'])
            form.save()
            messages.success(request, 'Author profile updated successfully.')
            return redirect('publishing:author_profile')
    else:
        form = AuthorProfileForm(instance=profile, initial={'full_name': request.user.full_name})

    return render(
        request,
        'publishing/portal_author_profile.html',
        {
            'form': form,
            'profile': profile,
            'orcid_enabled': orcid_client.is_configured(),
            'photo_form': ProfilePhotoForm(),
            'public_status': public_page_status(request.user),
            **_portal_nav_context(request.user),
        },
    )


def _paper_sent_before(author, draft: Manuscript | None, form, *, charged: bool) -> Manuscript | None:
    """
    The paper that a second click would send again. Call it inside a transaction: the click that comes second
    waits for the first one. A new paper is only compared when the journal charges for sending it.
    """
    if draft is not None:
        current = Manuscript.objects.select_for_update().get(pk=draft.pk)
        return current if current.status != Manuscript.Status.DRAFT or current.submission_held else None
    if not charged:
        return None
    type(author)._base_manager.select_for_update().get(pk=author.pk)
    return (
        Manuscript.objects.filter(
            submitting_author=author,
            journal=form.cleaned_data['journal'],
            title__iexact=form.cleaned_data['title'],
            created_at__gte=timezone.now() - timedelta(minutes=10),
            versions__isnull=False,
        )
        .exclude(status=Manuscript.Status.WITHDRAWN)
        .first()
    )


@login_required(login_url='/publishing/login/')
@_report_changed_paper
def manuscript_submit_view(request, manuscript_number: str | None = None):
    profile = get_or_create_author_profile(request.user)
    draft_instance: Manuscript | None = None
    if manuscript_number:
        draft_instance = get_object_or_404(Manuscript, manuscript_number=manuscript_number)
        if not can_edit_manuscript_as_author(request.user, draft_instance):
            raise PermissionDenied('Only the submitting or corresponding author may edit this draft.')
        if draft_instance.status != Manuscript.Status.DRAFT or draft_instance.submission_held:
            messages.info(request, 'This manuscript has already been submitted.')
            return redirect('publishing:manuscript_detail', manuscript_number=draft_instance.manuscript_number)

    # The form is sent to the same address, so the call is still there when the paper arrives.
    call = call_of(draft_instance) if draft_instance else open_call(request.GET.get('call', '').strip())
    initial_journal = journal_of(call)
    j_slug = request.GET.get('journal', '').strip()
    if j_slug and not draft_instance:
        initial_journal = Journal.objects.accepting_submissions().filter(slug=j_slug).first()

    if request.method == 'POST':
        is_draft_save = (request.POST.get('submission_mode') or request.POST.get('save_mode')) == 'draft'
        if not is_draft_save and not request.user.is_email_verified:
            # Keep the author's work: save it as a draft and ask them to confirm their email first.
            is_draft_save = True
            sent = send_verification_email(request.user, request, next_url=request.path)
            messages.warning(
                request,
                'Your manuscript was saved as a draft. Confirm your email address, then open the draft and submit it. '
                + (f'We sent the confirmation link to {request.user.email}.' if sent else f'Check {request.user.email} for the link.'),
            )
        if not is_draft_save:
            allowed, retry_after = check_rate_limit(
                request,
                scope='manuscript_submit',
                limit=15,
                window_seconds=3600,
            )
            if not allowed:
                return rate_limit_exceeded_response(
                    'Submission rate limit exceeded. Please wait before submitting another manuscript.',
                    retry_after,
                )

        form = ManuscriptSubmissionForm(
            request.POST,
            request.FILES,
            instance=draft_instance,
            is_draft=is_draft_save,
        )
        author_rows = _parse_authors_lines(
            form.cleaned_data.get('co_authors_lines', ''),
            request.user,
            profile,
        ) if form.is_valid() else []
        # A co-author who edits a draft does not take it over.
        submitter = draft_instance.submitting_author if draft_instance else request.user
        if form.is_valid() and (is_draft_save or _attach_review_copy(
            form, form.cleaned_data['journal'], author_rows, submitter, form.cleaned_data['title']
        )):
            if is_draft_save:
                with transaction.atomic():
                    _lock_draft(draft_instance)
                    ms: Manuscript = form.save(commit=False)
                    ms.submitting_author = submitter
                    ms.template_version = ms.journal.active_author_template
                    ms.status = Manuscript.Status.DRAFT
                    ms.authors_locked = False
                    ms.policy_version_accepted = ms.journal.policy_version
                    ms.save()
                    _replace_authors(ms, author_rows)
                    note_answer(ms, call, sent=False)
                    reading_help.save_consent(
                        ms, agreed=form.cleaned_data.get('reading_help_agreed', False), person=request.user, request=request
                    )
                messages.success(
                    request,
                    f'Draft {ms.manuscript_number} saved. You can resume and upload your manuscript file at any time.',
                )
                return redirect('publishing:resume_draft', manuscript_number=ms.manuscript_number)

            uploaded_file = form.cleaned_data['manuscript_file']
            ext = os.path.splitext(uploaded_file.name or '')[1].lower()
            fmt = ManuscriptVersion.FileFormat.PDF if ext == '.pdf' else ManuscriptVersion.FileFormat.DOCX
            was_draft = bool(draft_instance)

            with transaction.atomic():
                submission_fee = journal_fees(form.cleaned_data['journal']).submission
                sent_before = _paper_sent_before(request.user, draft_instance, form, charged=submission_fee is not None)
                if sent_before:
                    messages.info(request, 'This manuscript has already been submitted.')
                    return redirect('publishing:manuscript_detail', manuscript_number=sent_before.manuscript_number)
                _lock_draft(draft_instance)
                ms = form.save(commit=False)
                ms.submission_held = bool(submission_fee and not submission_fee.is_free)
                ms.submitting_author = submitter
                ms.template_version = ms.journal.active_author_template
                ms.authors_locked = True
                ms.policy_version_accepted = ms.journal.policy_version
                ms.submitted_at = timezone.now()
                ms.current_version_number = 1
                if was_draft:
                    ms.save()
                    if not ms.submission_held:
                        transition_manuscript_status(
                            ms,
                            Manuscript.Status.SUBMITTED,
                            actor=request.user,
                            reason='Draft finalized and submitted for automated verification.',
                        )
                else:
                    # A paper that waits for its fee stays a draft, so no editor can see it.
                    ms.status = Manuscript.Status.DRAFT if ms.submission_held else Manuscript.Status.SUBMITTED
                    ms.save()

                created_authors = _replace_authors(ms, author_rows)
                note_answer(ms, call, sent=True)
                reading_help.save_consent(
                    ms, agreed=form.cleaned_data.get('reading_help_agreed', False), person=request.user, request=request
                )

                version = ManuscriptVersion(
                    manuscript=ms,
                    version_number=1,
                    template_version=ms.template_version,
                    manuscript_file=uploaded_file,
                    file_format=fmt,
                    uploaded_by=request.user,
                )
                if form.cleaned_data['anonymized_review_file']:
                    version.keep_review_copy(form.cleaned_data['anonymized_review_file'])
                version.save()

                if form.cleaned_data.get('supplementary_file'):
                    SupplementaryFile.objects.create(
                        manuscript=ms,
                        version=version,
                        category=form.cleaned_data.get('supplementary_category')
                        or SupplementaryFile.FileCategory.APPENDIX,
                        title=form.cleaned_data.get('supplementary_title') or 'Supplementary Material',
                        file=form.cleaned_data['supplementary_file'],
                    )
                if submission_fee is not None:
                    fees.charge_submission(ms, submission_fee, actor=request.user, request=request)

            if not ms.submission_held:  # Otherwise ``fees.release_submission`` does all this later.
                log_audit_event(
                    action='publishing.manuscript.submitted',
                    resource_type='manuscript',
                    resource_id=ms.manuscript_number,
                    request=request,
                    metadata={
                        'journal': ms.journal.code,
                        'format': fmt,
                        'article_type': ms.article_type,
                        'policy_version': ms.policy_version_accepted,
                    },
                )
                notify_user(
                    recipient=request.user,
                    subject=f'Manuscript Received: {ms.manuscript_number}',
                    body=(
                        f'Your manuscript "{ms.title}" ({ms.article_type}) has been assigned ID {ms.manuscript_number} '
                        f'for {ms.journal.title}. Automated template verification and Stage 2 screening have been initiated.'
                    ),
                    event_type='manuscript_submitted',
                    manuscript=ms,
                )

            # Notify registered co-authors with their unique confirmation URL
            from accounts.models import User as AccountsUser

            told = set()  # One message for each address, however often it is in the list.
            for co_row in created_authors:
                if co_row.coauthor_confirmed or co_row.denied_at or co_row.email.lower() in told:
                    continue
                told.add(co_row.email.lower())
                co_user = AccountsUser.objects.filter(email__iexact=co_row.email).first()
                confirm_url = main_url(
                    request, reverse('publishing:coauthor_confirm', kwargs={'token': co_row.confirmation_token})
                )
                if co_user:
                    notify_user(
                        recipient=co_user,
                        subject=f'Confirm Co-Authorship: {ms.manuscript_number}',
                        body=(
                            f'You were listed as a co-author on "{ms.title}" ({ms.manuscript_number}) '
                            f'submitted to {ms.journal.title}.\n\n'
                            + (
                                f'Please confirm your authorship and CRediT role here:\n{confirm_url}'
                                if co_user.is_email_verified
                                # The message also shows in the account, which may not belong to this address.
                                else 'Sign in, confirm your email address, and open the paper from your author dashboard '
                                'to confirm your authorship and CRediT role.'
                            )
                        ),
                        event_type='coauthor_confirmation_requested',
                        manuscript=ms,
                    )

            if ms.submission_held:
                messages.info(
                    request,
                    f'Your paper is saved. Its checks start once the submission fee of {submission_fee} is settled below.',
                )
                return redirect('publishing:manuscript_detail', manuscript_number=ms.manuscript_number)

            # Trigger Stage 1 Verification & Stage 2 Screening after atomic commit
            dispatch_verification_pipeline(version)
            messages.success(
                request,
                f'Manuscript {ms.manuscript_number} submitted! Automated verification report is ready below.',
            )
            return redirect('publishing:manuscript_detail', manuscript_number=ms.manuscript_number)
    else:
        if draft_instance:
            existing_lines = []
            for a in draft_instance.authors.all():
                existing_lines.append(
                    f'{a.full_name} | {a.department} | {a.affiliation} | {a.city} | {a.country} | '
                    f'{a.email} | {a.orcid} | {"yes" if a.is_corresponding else "no"} | '
                    f'{a.credit_roles} | {"yes" if a.publish_email else "no"}'
                )
            form = ManuscriptSubmissionForm(
                instance=draft_instance,
                initial={'co_authors_lines': '\n'.join(existing_lines)},
            )
        else:
            default_author_line = (
                f'{request.user.full_name or request.user.email} | {profile.department or "Department"} | '
                f'{profile.affiliation or "Institution"} | {profile.city or "Nairobi"} | '
                f'{profile.country or "Kenya"} | {request.user.email} | {profile.orcid or ""} | yes | Conceptualization, Methodology | yes'
            )
            form = ManuscriptSubmissionForm(
                initial={
                    'journal': initial_journal,
                    'co_authors_lines': default_author_line,
                }
            )

    return render(
        request,
        'publishing/portal_submit_manuscript.html',
        {
            'form': form,
            'draft_instance': draft_instance,
            'research_call': call,
            'journals_with_fees': [
                journal for journal in attach_journal_fees(Journal.objects.accepting_submissions()) if journal.fees
            ],
            **_portal_nav_context(request.user),
        },
    )


@login_required(login_url='/publishing/login/')
@_report_changed_paper
def manuscript_detail_view(request, manuscript_number):
    ms = get_object_or_404(
        Manuscript.objects.select_related(
            'journal',
            'template_version',
            'submitting_author',
            'assigned_editor',
            'publication_record',
        ).prefetch_related(
            'authors',
            'versions__verification_reports',
            'versions__ai_reports',
            'versions__similarity_reports',
            'supplementary_files',
            'editorial_decisions',
            'peer_reviews__reviewer',
            'state_transitions__actor',
            'appeals__handled_by',
        ),
        manuscript_number=manuscript_number,
    )
    enforce_paper(request, OPEN_PAPER, ms, 'You do not have permission to access this manuscript.')

    is_author = opens_as_author(request.user, ms)
    can_edit_author = can_edit_manuscript_as_author(request.user, ms)
    is_editor = can(request.user, HANDLE_PAPER, ms)
    opens_by_role = is_editor or can(request.user, OPEN_PAPER, ms, by_role_only=True)
    masked_double_blind = is_double_blind_masked_for_user(request.user, ms)

    can_upload_revision = can_edit_author and ms.status in {
        Manuscript.Status.COMPLIANCE_REVISION,
        Manuscript.Status.MINOR_REVISION,
        Manuscript.Status.MAJOR_REVISION,
    }
    can_withdraw = can_edit_author and ms.status not in {
        Manuscript.Status.PUBLISHED,
        Manuscript.Status.RETRACTED,
        Manuscript.Status.WITHDRAWN,
    }
    can_appeal = can_edit_author and ms.status == Manuscript.Status.REJECTED

    pub_record = getattr(ms, 'publication_record', None)
    can_respond_proof = bool(
        can_edit_author
        and pub_record
        and pub_record.author_proof_status == PublicationRecord.AuthorProofStatus.PENDING_AUTHOR
    )

    revision_form = ManuscriptRevisionForm()
    appeal_form = ManuscriptAppealForm()

    # Fee invoices are for the authors and for roles that deal with fees, never for reviewers. Someone who also
    # edits the paper sees them only after the decision.
    show_fee_invoices = is_author or can(request.user, VIEW_FEES, ms)
    fee_invoices = list(ms.fee_invoices.all()) if show_fee_invoices else []
    if fee_invoices:
        applied = {
            r.target_key: r
            for r in DiscountRedemption.objects.select_related('code').filter(
                target_key__in=[invoice_discount_key(inv) for inv in fee_invoices]
            )
        }
        for inv in fee_invoices:
            inv.discount = applied.get(invoice_discount_key(inv))
    payment_mode = paystack_core.payment_mode()
    detail_url = reverse('publishing:manuscript_detail', kwargs={'manuscript_number': ms.manuscript_number})

    # Author returning from Paystack checkout: verify server-to-server before showing the invoice as paid.
    returned_ref = (request.GET.get('reference') or request.GET.get('trxref') or '').strip()
    if request.method == 'GET' and returned_ref and show_fee_invoices:
        if any(inv.paystack_reference == returned_ref for inv in fee_invoices) or PaymentCheckout.matches(
            flow='publishing', records=[inv.invoice_number for inv in fee_invoices], reference=returned_ref
        ):
            ok, msg = paystack_core.confirm_reference(returned_ref, request=request)
            (messages.success if ok else messages.info)(request, msg)
        return redirect(detail_url)

    if request.method == 'POST':
        action = request.POST.get('action', '')

        if action == 'stop_reading_help':
            # Every author may say no, also one who cannot change the paper.
            if not is_author:
                raise PermissionDenied('Only an author of this paper can do this.')
            if reading_help.take_back_consent(ms, person=request.user, request=request):
                messages.success(request, 'Nothing more of this paper is sent to Google for reading help. Stored answers are deleted.')
            return redirect(detail_url)

        if action == 'apply_discount_code':
            if not can_edit_author:
                raise PermissionDenied('Only the submitting or corresponding author can use a discount code.')
            invoice = get_object_or_404(PublishingFeeInvoice, pk=_posted_id(request, 'invoice_id'), manuscript=ms)
            ok, msg = apply_invoice_discount_code(
                invoice, request.POST.get('discount_code', ''), payer_user=request.user, request=request
            )
            (messages.success if ok else messages.error)(request, msg)
            return redirect(detail_url)

        if action in {'pay_invoice', 'sandbox_settle_invoice'}:
            if not can_edit_author:
                raise PermissionDenied('Only the submitting or corresponding author can pay this invoice.')
            invoice = get_object_or_404(PublishingFeeInvoice, pk=_posted_id(request, 'invoice_id'), manuscript=ms)

            if action == 'sandbox_settle_invoice':
                if not paystack_core.sandbox_enabled():
                    raise Http404('Sandbox payments are disabled on this server.')
                if not invoice.paystack_reference or not invoice.is_payable:
                    messages.error(request, 'Start a sandbox checkout first.')
                    return redirect(detail_url)
                ok, msg = paystack_core.simulate_sandbox_success(
                    invoice.paystack_reference, invoice.amount, invoice.currency, request=request
                )
                (messages.success if ok else messages.error)(request, f'Sandbox: {msg}')
                return redirect(detail_url)

            if not invoice.is_payable:
                messages.info(request, f'Invoice {invoice.invoice_number} has nothing to pay.')
                return redirect(detail_url)
            gate = require_verified_email(request, redirect_to=detail_url, action='pay this invoice')
            if gate:
                return gate
            if payment_mode == 'unavailable':
                messages.error(
                    request,
                    'Online payment is not available yet. Please contact the editorial office to arrange payment or a waiver.',
                )
                return redirect(detail_url)
            res = start_invoice_checkout(
                invoice,
                payer_email=request.user.email,
                callback_url=main_url(request, detail_url),
            )
            log_audit_event(
                action='publishing.fee.checkout_started',
                resource_type='fee_invoice',
                resource_id=invoice.invoice_number,
                actor=request.user,
                request=request,
                metadata={'mode': res.get('mode'), 'reference': res.get('reference', '')},
            )
            if res.get('mode') == 'live' and res.get('authorization_url'):
                return redirect(res['authorization_url'])
            if res.get('mode') == 'sandbox':
                messages.info(
                    request,
                    f'Local sandbox checkout created ({res["reference"]}). Use "Simulate Successful Payment"; no real money moves.',
                )
            else:
                messages.error(request, f'Could not start Paystack checkout: {res.get("error", "unknown error")}')
            return redirect(detail_url)

        if action == 'upload_revision':
            if not can_upload_revision:
                raise PermissionDenied('Revisions are not currently open for this manuscript.')
            allowed, retry_after = check_rate_limit(
                request,
                scope='manuscript_revision',
                limit=30,
                window_seconds=3600,
            )
            if not allowed:
                return rate_limit_exceeded_response(
                    'Revision upload rate limit exceeded. Please wait before uploading another revision.',
                    retry_after,
                )

            revision_form = ManuscriptRevisionForm(request.POST, request.FILES)
            if revision_form.is_valid() and _attach_review_copy(
                revision_form, ms.journal, ms.authors.all(), ms.submitting_author, ms.title
            ):
                uploaded_file = revision_form.cleaned_data['manuscript_file']
                ext = os.path.splitext(uploaded_file.name or '')[1].lower()
                fmt = ManuscriptVersion.FileFormat.PDF if ext == '.pdf' else ManuscriptVersion.FileFormat.DOCX
                with transaction.atomic():
                    locked_ms = Manuscript.objects.select_for_update().get(pk=ms.pk)
                    next_num = locked_ms.current_version_number + 1
                    version = ManuscriptVersion(
                        manuscript=locked_ms,
                        version_number=next_num,
                        template_version=locked_ms.template_version,
                        manuscript_file=uploaded_file,
                        tracked_changes_file=revision_form.cleaned_data.get('tracked_changes_file'),
                        file_format=fmt,
                        author_revision_notes=revision_form.cleaned_data['author_revision_notes'],
                        point_by_point_response=revision_form.cleaned_data['point_by_point_response'],
                        uploaded_by=request.user,
                    )
                    if revision_form.cleaned_data['anonymized_review_file']:
                        version.keep_review_copy(revision_form.cleaned_data['anonymized_review_file'])
                    version.save()
                    locked_ms.current_version_number = next_num
                    locked_ms.save(update_fields=['current_version_number', 'updated_at'])

                log_audit_event(
                    action='publishing.manuscript.revision_uploaded',
                    resource_type='manuscript',
                    resource_id=ms.manuscript_number,
                    request=request,
                    metadata={'version': next_num},
                )
                dispatch_verification_pipeline(version)
                messages.success(request, f'Revision v{next_num} uploaded and verified automatically.')
                return redirect('publishing:manuscript_detail', manuscript_number=ms.manuscript_number)

        elif action == 'withdraw_manuscript':
            if not can_withdraw:
                raise PermissionDenied('This manuscript cannot be withdrawn in its current state.')
            reason = (request.POST.get('withdrawal_reason') or '').strip()
            if len(reason) < 10:
                messages.error(request, 'Please provide a brief written withdrawal reason (at least 10 characters).')
                return redirect('publishing:manuscript_detail', manuscript_number=ms.manuscript_number)
            ms.withdrawal_reason = reason
            transition_manuscript_status(
                ms,
                Manuscript.Status.WITHDRAWN,
                actor=request.user,
                reason=f'Author withdrawal: {reason}',
                extra_update_fields=['withdrawal_reason'],
            )
            log_audit_event(
                action='publishing.manuscript.withdrawn',
                resource_type='manuscript',
                resource_id=ms.manuscript_number,
                request=request,
                metadata={'reason': reason[:200]},
            )
            for editor in editors_to_tell(ms):
                notify_user(
                    recipient=editor,
                    subject=f'Manuscript Withdrawn by Author: {ms.manuscript_number}',
                    body=f'Author withdrew manuscript {ms.manuscript_number} ("{ms.title}").\nReason: {reason}',
                    event_type='manuscript_withdrawn',
                    manuscript=ms,
                )
            messages.info(request, f'Manuscript {ms.manuscript_number} has been formally withdrawn.')
            return redirect('publishing:manuscript_detail', manuscript_number=ms.manuscript_number)

        elif action == 'submit_appeal':
            if not can_appeal:
                raise PermissionDenied('Appeals can only be submitted on rejected manuscripts by the submitting author.')
            appeal_form = ManuscriptAppealForm(request.POST)
            if appeal_form.is_valid():
                appeal: ManuscriptAppeal = appeal_form.save(commit=False)
                appeal.manuscript = ms
                appeal.submitted_by = request.user
                appeal.save()
                log_audit_event(
                    action='publishing.appeal.submitted',
                    resource_type='manuscript',
                    resource_id=ms.manuscript_number,
                    request=request,
                    metadata={'appeal_id': str(appeal.pk)},
                )
                messages.success(request, 'Formal appeal submitted for review by the Editor-in-Chief.')
                return redirect('publishing:manuscript_detail', manuscript_number=ms.manuscript_number)

        elif action == 'respond_author_proof':
            if not can_respond_proof or not pub_record:
                raise PermissionDenied('Author proofing is not currently awaiting your response.')
            choice = (request.POST.get('proof_decision') or '').strip()
            notes = (request.POST.get('proof_notes') or '').strip()
            if choice not in {'approve', 'request_corrections'}:
                messages.error(request, 'Choose whether you approve the proof or need corrections.')
                return redirect('publishing:manuscript_detail', manuscript_number=ms.manuscript_number)
            sci_change = request.POST.get('involves_scientific_change') == 'on'

            if choice == 'approve':
                pub_record.author_proof_status = PublicationRecord.AuthorProofStatus.APPROVED
                pub_record.author_proof_notes = notes or 'Author approved final proof.'
                pub_record.author_proof_requires_editor = False
                pub_record.author_proof_responded_at = timezone.now()
                pub_record.save(
                    update_fields=[
                        'author_proof_status',
                        'author_proof_notes',
                        'author_proof_requires_editor',
                        'author_proof_responded_at',
                        'updated_at',
                    ]
                )
                log_audit_event(
                    action='publishing.proof.author_approved',
                    resource_type='publication_record',
                    resource_id=pub_record.article_number,
                    request=request,
                )
                messages.success(request, 'Thank you! Your proof approval has been recorded for the Production team.')
            else:
                with transaction.atomic():
                    pub_record.author_proof_status = PublicationRecord.AuthorProofStatus.CORRECTIONS_REQUESTED
                    pub_record.author_proof_notes = notes or 'Author requested proof corrections.'
                    pub_record.author_proof_requires_editor = sci_change
                    pub_record.author_proof_responded_at = timezone.now()
                    pub_record.save(
                        update_fields=[
                            'author_proof_status',
                            'author_proof_notes',
                            'author_proof_requires_editor',
                            'author_proof_responded_at',
                            'updated_at',
                        ]
                    )
                    if sci_change and ms.status in {Manuscript.Status.IN_PRODUCTION, Manuscript.Status.PROOF_REVIEW}:
                        transition_manuscript_status(
                            ms,
                            Manuscript.Status.ACCEPTED,
                            actor=request.user,
                            reason='Author proof requested a scientific content change; returned to editor for sign-off.',
                        )
                log_audit_event(
                    action='publishing.proof.author_corrections_requested',
                    resource_type='publication_record',
                    resource_id=pub_record.article_number,
                    request=request,
                    metadata={'requires_editor': sci_change},
                )
                messages.info(
                    request,
                    'Proof corrections recorded.'
                    + (' Because a scientific change was flagged, the handling editor has been notified.' if sci_change else ''),
                )
            return redirect('publishing:manuscript_detail', manuscript_number=ms.manuscript_number)

    latest_version = ms.latest_version
    latest_v_report = ms.latest_verification_report
    latest_ai_report = ms.latest_ai_report if opens_by_role else None
    latest_sim_report = ms.latest_similarity_report if opens_by_role else None

    # The history names people: the author to a blinded reviewer, and in older rows a reviewer to the author.
    state_transitions = [] if masked_double_blind else list(ms.state_transitions.all()[:25])
    if not opens_by_role:
        for transition in state_transitions:
            if transition.to_status == Manuscript.Status.UNDER_REVIEW:
                transition.reason = ''

    visible_reviews = []
    # A reviewer forms their own opinion, so they do not read the other reviews.
    for rev in ms.peer_reviews.all() if is_author or opens_by_role else ():
        if rev.status != PeerReview.Status.COMPLETED:
            continue
        visible_reviews.append(
            {
                'round_number': rev.round_number,
                'recommendation': rev.get_recommendation_display(),
                'comments_to_author': rev.comments_to_author,
                'reviewer_label': (
                    str(rev.reviewer)
                    if (is_editor or ms.journal.review_model == Journal.ReviewModel.OPEN_REVIEW)
                    else f'Anonymous Peer Reviewer (Round {rev.round_number})'
                ),
                'confidential_to_editor': rev.confidential_comments_to_editor if is_editor else '',
            }
        )

    return render(
        request,
        'publishing/portal_manuscript_detail.html',
        {
            'manuscript': ms,
            'latest_version': latest_version,
            'latest_v_report': latest_v_report,
            'latest_ai_report': latest_ai_report,
            'latest_sim_report': latest_sim_report,
            'pub_record': pub_record,
            'visible_reviews': visible_reviews,
            # Letters, appeals and their history can name the authors.
            'state_transitions': [] if masked_double_blind else state_transitions,
            'editorial_decisions': [] if masked_double_blind else ms.editorial_decisions.all(),
            'can_handle_paper': is_editor,
            'can_produce_paper': can(request.user, PRODUCE_PAPER, ms),
            'appeals': [] if masked_double_blind else ms.appeals.all(),
            'is_author': is_author,
            'own_author_row': next(
                (
                    row for row in ms.authors.all()
                    if is_author and not row.denied_at and row.email.lower() == request.user.email.lower()
                    and ms.submitting_author_id != request.user.pk
                ),
                None,
            ),
            'can_edit_author': can_edit_author,
            'agreed_to_reading_help': is_author and ReadingHelpConsent.objects.filter(manuscript=ms).exists(),
            'can_upload_revision': can_upload_revision,
            'can_withdraw': can_withdraw,
            'can_appeal': can_appeal,
            'can_respond_proof': can_respond_proof,
            **own_ids(revision_form=revision_form, appeal_form=appeal_form),
            'masked_double_blind': masked_double_blind,
            'fee_invoices': fee_invoices,
            'show_fee_invoices': show_fee_invoices,
            'can_pay_invoices': can_edit_author,
            'payment_mode': payment_mode,
            **_portal_nav_context(request.user),
        },
    )


@login_required(login_url='/publishing/login/')
def author_download_proof_pdf_view(request, manuscript_number):
    """Allow authorized manuscript authors/publishers/admins to inspect the Author Proof PDF with audit logging."""
    ms = get_object_or_404(Manuscript.objects.select_related('journal', 'publication_record'), manuscript_number=manuscript_number)
    if not opens_as_author(request.user, ms):
        enforce_paper(request, PRODUCE_PAPER, ms, 'You do not have permission to access this author proof.')
    pub_record = getattr(ms, 'publication_record', None)
    if not pub_record or not (pub_record.preview_pdf_file or pub_record.final_pdf_file):
        raise Http404('Author proof PDF is not yet generated.')
    log_audit_event(
        action='publishing.confidential_file.accessed',
        resource_type='publication_proof',
        resource_id=pub_record.article_number,
        request=request,
        metadata={'manuscript': ms.manuscript_number},
    )
    pdf_field = pub_record.preview_pdf_file or pub_record.final_pdf_file
    return build_high_throughput_file_response(
        request,
        pdf_field,
        filename=f'{pub_record.journal.code}_{pub_record.article_number}_author_proof.pdf',
        content_type='application/pdf',
        as_attachment=False,
        is_public=False,
    )


@login_required(login_url='/publishing/login/')
def download_verification_report_pdf_view(request, report_id):
    report = get_object_or_404(
        VerificationReport.objects.select_related('manuscript_version__manuscript__journal', 'template_version'),
        pk=report_id,
    )
    ms = report.manuscript_version.manuscript
    enforce_paper(request, OPEN_PAPER, ms, 'You do not have permission to download this verification report.')
    log_audit_event(
        action='publishing.confidential_file.accessed',
        resource_type='verification_report',
        resource_id=str(report.pk),
        request=request,
        metadata={'manuscript': ms.manuscript_number},
    )
    pdf_bytes = build_verification_report_pdf_bytes_cached(report)
    resp = HttpResponse(pdf_bytes, content_type='application/pdf')
    resp['Content-Disposition'] = (
        f'attachment; filename="{ms.manuscript_number}_v{report.manuscript_version.version_number}_verification_report.pdf"'
    )
    resp['Cache-Control'] = 'private, no-store, max-age=0'
    resp['Pragma'] = 'no-cache'
    return resp


@login_required(login_url='/publishing/login/')
def download_manuscript_version_file_view(request, version_id):
    version = get_object_or_404(
        ManuscriptVersion.objects.select_related('manuscript__journal'),
        pk=version_id,
    )
    ms = version.manuscript
    enforce_paper(request, OPEN_PAPER, ms, 'Access denied to this manuscript file.')

    # Enforce strict Double-Blind protection for reviewers
    if is_double_blind_masked_for_user(request.user, ms):
        try:
            review_copy = review_copy_of(version)
        except (BlindingRefused, OSError):
            review_copy = None
        if review_copy:
            log_audit_event(
                action='publishing.confidential_file.accessed',
                resource_type='manuscript_version_blinded',
                resource_id=str(version.pk),
                request=request,
                metadata={'manuscript': ms.manuscript_number, 'version': version.version_number},
            )
            return build_high_throughput_file_response(
                request,
                review_copy,
                filename=review_copy_name(version, review_copy),
                content_type=_document_type(review_copy.name),
                as_attachment=True,
                is_public=False,
            )
        raise PermissionDenied(
            'This journal hides the authors from the reviewers, and this version has no anonymized copy that we could check. '
            'Please notify the handling editor.'
        )

    if not version.manuscript_file:
        raise Http404('Manuscript file not found.')

    log_audit_event(
        action='publishing.confidential_file.accessed',
        resource_type='manuscript_version',
        resource_id=str(version.pk),
        request=request,
        metadata={
            'manuscript': ms.manuscript_number,
            'version': version.version_number,
        },
    )
    return build_high_throughput_file_response(
        request,
        version.manuscript_file,
        filename=f'{ms.manuscript_number}_v{version.version_number}.{version.file_format}',
        content_type=_document_type(version.manuscript_file.name),
        as_attachment=True,
        is_public=False,
    )


# =============================================================================
# PEER REVIEWER PORTAL
# =============================================================================


@login_required(login_url='/publishing/login/')
def reviewer_dashboard_view(request):
    assignments_qs = (
        PeerReview.objects.filter(reviewer=request.user)
        .select_related('manuscript__journal', 'manuscript_version')
        .order_by('status', '-assigned_at')
    )
    page_obj, pagination_query = _paginate(request, assignments_qs, per_page=25)
    return render(
        request,
        'publishing/portal_reviewer_dashboard.html',
        {
            'assignments': page_obj,
            'page_obj': page_obj,
            'pagination_query': pagination_query,
            **_portal_nav_context(request.user),
        },
    )


@login_required(login_url='/publishing/login/')
def reviewer_evaluate_view(request, review_id):
    review = get_object_or_404(
        PeerReview.objects.select_related('manuscript__journal', 'manuscript_version'),
        pk=review_id,
        reviewer=request.user,
    )
    declines_late = (
        request.POST.get('action') == 'decline_invitation'
        and review.status in {PeerReview.Status.ASSIGNED, PeerReview.Status.ACCEPTED}
    )
    if not review.is_open and not declines_late:
        messages.info(request, 'This review is finished, so the paper is no longer open to you.')
        return redirect('publishing:reviewer_dashboard')
    ms = review.manuscript
    masked_double_blind = is_double_blind_masked_for_user(request.user, ms)
    asks_about_reading_help = reading_help.asks_in_the_review(review)

    if request.method == 'POST':
        action = request.POST.get('action', 'submit_review')
        if action == 'accept_invitation':
            coi_decl = (request.POST.get('coi_declaration_text') or '').strip()
            no_conflict = 'coi_confirmed_none' in request.POST
            if not no_conflict and not coi_decl:
                messages.error(request, 'Confirm you have no conflict of interest, or describe the conflict before accepting.')
                return redirect('publishing:reviewer_evaluate', review_id=review.pk)
            review.status = PeerReview.Status.ACCEPTED
            review.accepted_at = timezone.now()
            review.coi_confirmed_none = no_conflict
            review.coi_declaration_text = coi_decl
            review.save(update_fields=['status', 'accepted_at', 'coi_confirmed_none', 'coi_declaration_text'])
            log_audit_event(
                action='publishing.review.invitation_accepted',
                resource_type='peer_review',
                resource_id=str(review.pk),
                request=request,
                metadata={'manuscript': ms.manuscript_number},
            )
            messages.success(request, 'Review invitation accepted and COI declaration recorded.')
            return redirect('publishing:reviewer_evaluate', review_id=review.pk)

        if action == 'decline_invitation':
            decline_reason = (request.POST.get('declined_reason') or 'Unavailable to review within deadline.').strip()
            review.status = PeerReview.Status.DECLINED
            review.declined_reason = decline_reason
            review.save(update_fields=['status', 'declined_reason'])
            log_audit_event(
                action='publishing.review.invitation_declined',
                resource_type='peer_review',
                resource_id=str(review.pk),
                request=request,
                metadata={'manuscript': ms.manuscript_number, 'reason': decline_reason[:200]},
            )
            for editor in editors_to_tell(ms):
                notify_user(
                    recipient=editor,
                    subject=f'Peer Review Invitation Declined: {ms.manuscript_number}',
                    body=f'Reviewer {request.user} declined the invitation for {ms.manuscript_number}.\nReason: {decline_reason}',
                    event_type='peer_review_declined',
                    manuscript=ms,
                )
            messages.info(request, 'Review invitation declined. Thank you for letting the editorial office know.')
            return redirect('publishing:reviewer_dashboard')

        if review.status == PeerReview.Status.ASSIGNED:
            messages.error(request, 'Accept the invitation first and say whether you have a conflict of interest.')
            return redirect('publishing:reviewer_evaluate', review_id=review.pk)

        form = PeerReviewSubmissionForm(request.POST, instance=review, asks_about_reading_help=asks_about_reading_help)
        if form.is_valid():
            rev = form.save(commit=False)
            rev.status = PeerReview.Status.COMPLETED
            if not rev.accepted_at:
                rev.accepted_at = timezone.now()
            rev.completed_at = timezone.now()
            rev.save()

            log_audit_event(
                action='publishing.review.submitted',
                resource_type='peer_review',
                resource_id=str(rev.pk),
                request=request,
                metadata={'manuscript': ms.manuscript_number, 'recommendation': rev.recommendation},
            )
            for editor in editors_to_tell(ms):
                notify_user(
                    recipient=editor,
                    subject=f'Peer Review Submitted: {ms.manuscript_number}',
                    body=(
                        f'A peer reviewer has submitted a recommendation ({rev.get_recommendation_display()}) '
                        f'for manuscript {ms.manuscript_number} ("{ms.title}").'
                    ),
                    event_type='peer_review_completed',
                    manuscript=ms,
                )
            messages.success(request, 'Peer review submitted securely. Thank you for your scholarly evaluation.')
            return redirect('publishing:reviewer_dashboard')
    else:
        form = PeerReviewSubmissionForm(instance=review, asks_about_reading_help=asks_about_reading_help)

    # Strictly NEVER pass AI detection scores or fee records to peer reviewers (Spec v2 Sections 5 & 12)
    return render(
        request,
        'publishing/portal_reviewer_evaluate.html',
        {
            'review': review,
            'manuscript': ms,
            'masked_double_blind': masked_double_blind,
            'form': form,
            'reading_help': reading_help.box_for(review),
            **_portal_nav_context(request.user),
        },
    )


# =============================================================================
# EDITORIAL MANAGEMENT DESK (Spec v2: COI barrier, overrides, COPE, appeals)
# =============================================================================


@require_action(HANDLE_PAPER, login_url=LOGIN_URL, message='The editorial desk is for the editors of a journal.')
def editorial_desk_view(request):
    status_filter = (request.GET.get('status') or '').strip()
    journal_filter = (request.GET.get('journal') or '').strip()
    papers = allowed(request.user, HANDLE_PAPER, Manuscript.objects.exclude(status=Manuscript.Status.DRAFT))
    if journal_filter:
        papers = papers.filter(journal__slug=journal_filter)
    qs = (
        papers.select_related('journal', 'submitting_author', 'assigned_editor')
        .prefetch_related('versions__verification_reports')
        .annotate(review_count=Count('peer_reviews', distinct=True))
        .order_by('-updated_at', '-submitted_at')
    )
    if status_filter:
        qs = qs.filter(status=status_filter)

    status_counts = {
        row['status']: row['total'] for row in papers.order_by().values('status').annotate(total=Count('id'))
    }
    counts = {
        'total': sum(status_counts.values()),
        'compliance': status_counts.get(Manuscript.Status.COMPLIANCE_REVISION, 0),
        'assessment': status_counts.get(Manuscript.Status.EDITORIAL_ASSESSMENT, 0),
        'under_review': status_counts.get(Manuscript.Status.UNDER_REVIEW, 0),
        'accepted': status_counts.get(Manuscript.Status.ACCEPTED, 0),
        'published': status_counts.get(Manuscript.Status.PUBLISHED, 0),
    }
    page_obj, pagination_query = _paginate(request, qs, per_page=25)
    return render(
        request,
        'publishing/portal_editorial_desk.html',
        {
            'manuscripts': page_obj,
            'page_obj': page_obj,
            'pagination_query': pagination_query,
            'counts': counts,
            'status_filter': status_filter,
            'journal_filter': journal_filter,
            'status_choices': Manuscript.Status.choices,
            **_portal_nav_context(request.user),
        },
    )


@login_required(login_url=LOGIN_URL)
@_report_changed_paper
def editorial_manage_view(request, manuscript_number):
    ms = get_object_or_404(
        Manuscript.objects.select_related('journal', 'template_version', 'submitting_author', 'assigned_editor')
        .prefetch_related(
            'authors',
            'versions__verification_reports',
            'versions__ai_reports',
            'versions__similarity_reports',
            'peer_reviews__reviewer',
            'editorial_decisions__editor',
            'supplementary_files',
            'state_transitions__actor',
            'appeals__handled_by',
            'allegation_cases__assigned_to',
        ),
        manuscript_number=manuscript_number,
    )
    enforce_editor(request, ms)
    can_resolve_appeal = can(request.user, RESOLVE_APPEAL, ms)

    integrity, _ = ResearchIntegrityCheck.objects.get_or_create(manuscript=ms)
    latest_version = ms.latest_version
    latest_v_report = ms.latest_verification_report
    latest_ai_report = ms.latest_ai_report
    latest_sim_report = ms.latest_similarity_report

    decision_form = EditorialDecisionForm()
    assign_form = AssignReviewerForm()
    integrity_form = ResearchIntegrityForm(instance=integrity)
    ai_form = AIEditorialReviewForm(instance=latest_ai_report) if latest_ai_report else None
    sim_form = SimilarityEditorialReviewForm(instance=latest_sim_report) if latest_sim_report else None
    allegation_form = IntegrityAllegationCaseForm()

    if request.method == 'POST':
        action = request.POST.get('action', '')
        if action == 'assign_reviewer':
            assign_form = AssignReviewerForm(request.POST)
            if assign_form.is_valid():
                reviewer_user = assign_form.cleaned_data['reviewer']
                # Prevent assigning an author of the manuscript as peer reviewer
                if is_manuscript_author(reviewer_user, ms):
                    messages.error(request, 'Conflict of Interest: a manuscript author cannot be assigned as a peer reviewer.')
                    return redirect('publishing:editorial_manage', manuscript_number=ms.manuscript_number)
                if reviewer_user == request.user:
                    messages.error(request, 'You handle this paper, so you cannot review it as well. Choose someone else.')
                    return redirect('publishing:editorial_manage', manuscript_number=ms.manuscript_number)
                if ms.status not in Manuscript.UNDECIDED:
                    messages.error(request, 'This paper has been decided, so it needs no more reviewers.')
                    return redirect('publishing:editorial_manage', manuscript_number=ms.manuscript_number)

                due_date = assign_form.cleaned_data.get('due_date') or (
                    timezone.now().date() + timedelta(days=ms.journal.review_deadline_days or 14)
                )
                with transaction.atomic():
                    # Locked, so that nobody is invited to a paper that is decided or withdrawn at this moment.
                    if Manuscript.objects.select_for_update().get(pk=ms.pk).status != ms.status:
                        raise StatusChangedError()
                    _review, created = PeerReview.objects.get_or_create(
                        manuscript=ms,
                        reviewer=reviewer_user,
                        round_number=ms.current_version_number,
                        defaults={
                            'manuscript_version': latest_version,
                            'assigned_by': request.user,
                            'due_date': due_date,
                        },
                    )
                    if created and not ms.assigned_editor_id:
                        ms.assigned_editor = request.user
                        ms.save(update_fields=['assigned_editor', 'updated_at'])
                    if created and can_transition_status(ms.status, Manuscript.Status.UNDER_REVIEW):
                        transition_manuscript_status(
                            ms,
                            Manuscript.Status.UNDER_REVIEW,
                            actor=request.user,
                            version=latest_version,
                            # Authors read this history, so only the audit event names the reviewer.
                            reason=f'Assigned a peer reviewer for Round {ms.current_version_number}.',
                        )
                if created:
                    log_audit_event(
                        action='publishing.reviewer.assigned',
                        resource_type='manuscript',
                        resource_id=ms.manuscript_number,
                        request=request,
                        metadata={'reviewer': reviewer_user.email, 'due_date': str(due_date)},
                    )
                    notify_user(
                        recipient=reviewer_user,
                        subject=f'Peer Review Invitation: {ms.manuscript_number}',
                        body=(
                            f'You have been invited to review manuscript {ms.manuscript_number} ("{ms.title}") '
                            f'for {ms.journal.title} ({ms.journal.get_review_model_display()}). '
                            f'Due date: {due_date}.'
                        ),
                        event_type='reviewer_assigned',
                        manuscript=ms,
                    )
                    messages.success(request, f'Assigned {reviewer_user} as peer reviewer for Round {ms.current_version_number}.')
                else:
                    messages.info(request, f'{reviewer_user} is already assigned to this review round.')
                return redirect('publishing:editorial_manage', manuscript_number=ms.manuscript_number)

        elif action == 'override_blocking' and latest_v_report:
            override_reason = (request.POST.get('override_reason') or '').strip()
            if len(override_reason) < 10:
                messages.error(request, 'A written editorial justification (at least 10 characters) is required to override blocking verification rules.')
                return redirect('publishing:editorial_manage', manuscript_number=ms.manuscript_number)
            latest_v_report.editorial_override_reason = override_reason
            latest_v_report.overridden_by = request.user
            latest_v_report.overridden_at = timezone.now()
            with transaction.atomic():
                latest_v_report.save(update_fields=['editorial_override_reason', 'overridden_by', 'overridden_at'])
                if ms.status == Manuscript.Status.COMPLIANCE_REVISION:
                    transition_manuscript_status(
                        ms,
                        Manuscript.Status.EDITORIAL_ASSESSMENT,
                        actor=request.user,
                        version=latest_version,
                        reason=f'Editor override of blocking formatting checks: {override_reason}',
                    )
            log_audit_event(
                action='publishing.verification.blocking_overridden',
                resource_type='manuscript',
                resource_id=ms.manuscript_number,
                request=request,
                metadata={'reason': override_reason[:200]},
            )
            messages.success(request, 'Blocking verification failure overridden with recorded editorial justification.')
            return redirect('publishing:editorial_manage', manuscript_number=ms.manuscript_number)

        elif action == 'manual_screening':
            kind = (request.POST.get('screening_kind') or '').strip()
            mode = (request.POST.get('screening_mode') or 'manual_report').strip()
            provider_label = (request.POST.get('provider_label') or '').strip()
            notes = (request.POST.get('screening_notes') or '').strip()
            raw_score = (request.POST.get('manual_score_pct') or '').strip()
            score_dec = None
            if raw_score:
                try:
                    score_dec = Decimal(str(round(float(raw_score), 2)))
                except Exception:
                    score_dec = None

            target_report = latest_ai_report if kind == 'ai' else latest_sim_report
            if not target_report:
                messages.error(request, 'No screening report exists on the latest version to update.')
            elif mode == 'waived' and len(notes) < 8:
                messages.error(request, 'A written waiver justification (at least 8 characters) is required.')
            else:
                record_manual_screening_or_waiver(
                    report=target_report,
                    actor=request.user,
                    mode=mode,
                    score_pct=score_dec,
                    provider_label=provider_label,
                    notes=notes,
                )
                log_audit_event(
                    action=f'publishing.screening.{kind}_{mode}',
                    resource_type='manuscript',
                    resource_id=ms.manuscript_number,
                    request=request,
                    metadata={'mode': mode, 'score': str(score_dec) if score_dec is not None else ''},
                )
                messages.success(request, f'Recorded {mode.replace("_", " ")} for {kind.upper()} screening report.')
            return redirect('publishing:editorial_manage', manuscript_number=ms.manuscript_number)

        elif action == 'create_allegation_case':
            allegation_form = IntegrityAllegationCaseForm(request.POST)
            if allegation_form.is_valid():
                case: IntegrityAllegationCase = allegation_form.save(commit=False)
                case.manuscript = ms
                case.opened_by = request.user
                case.assigned_to = request.user
                case.save()
                log_audit_event(
                    action='publishing.cope_case.opened',
                    resource_type='integrity_allegation_case',
                    resource_id=case.case_number,
                    request=request,
                    metadata={'manuscript': ms.manuscript_number, 'category': case.category},
                )
                messages.success(request, f'COPE integrity allegation case {case.case_number} opened.')
                return redirect('publishing:editorial_manage', manuscript_number=ms.manuscript_number)

        elif action == 'update_allegation_case':
            case_id = _posted_id(request, 'case_id')
            case = get_object_or_404(IntegrityAllegationCase, pk=case_id, manuscript=ms)
            new_status = request.POST.get('case_status', case.status)
            res_summary = (request.POST.get('outcome_notes') or request.POST.get('resolution_summary') or '').strip()
            valid_statuses = {c[0] for c in IntegrityAllegationCase.Status.choices}
            if new_status in valid_statuses:
                case.status = new_status
                if res_summary:
                    case.outcome_notes = res_summary
                if new_status in {
                    IntegrityAllegationCase.Status.RESOLVED_CLEARED,
                    IntegrityAllegationCase.Status.RESOLVED_CORRECTION,
                    IntegrityAllegationCase.Status.RESOLVED_RETRACTION,
                }:
                    case.resolved_at = timezone.now()
                case.save()
                log_audit_event(
                    action='publishing.cope_case.updated',
                    resource_type='integrity_allegation_case',
                    resource_id=case.case_number,
                    request=request,
                    metadata={'status': case.status},
                )
                messages.success(request, f'Case {case.case_number} updated to {case.get_status_display()}.')
            return redirect('publishing:editorial_manage', manuscript_number=ms.manuscript_number)

        elif action == 'accept_denied_authorship':
            if not can_resolve_appeal:
                raise PermissionDenied('Only an editor-in-chief of this journal may settle who wrote a paper.')
            row = get_object_or_404(
                ms.authors, pk=_posted_id(request, 'author_id'), denied_at__isnull=False, denial_accepted_at__isnull=True
            )
            ms.authors.filter(email__iexact=row.email, denied_at__isnull=False).update(
                denial_accepted_at=timezone.now(), denial_accepted_by=request.user
            )
            log_audit_event(
                action='publishing.coauthor.denial_accepted',
                resource_type='manuscript',
                resource_id=ms.manuscript_number,
                request=request,
                metadata={'coauthor_email': row.email},
            )
            messages.success(request, f'{row.full_name} no longer counts as an author of this paper.')
            return redirect('publishing:editorial_manage', manuscript_number=ms.manuscript_number)

        elif action == 'resolve_appeal':
            if not can_resolve_appeal:
                raise PermissionDenied('Only an editor-in-chief of this journal may resolve appeals.')
            appeal_id = _posted_id(request, 'appeal_id')
            appeal = get_object_or_404(ManuscriptAppeal, pk=appeal_id, manuscript=ms)
            if appeal.resolved_at:
                messages.info(request, 'This appeal has already been decided.')
                return redirect('publishing:editorial_manage', manuscript_number=ms.manuscript_number)
            rejection = ms.editorial_decisions.filter(
                decision__in=(EditorialDecisionRecord.Decision.REJECT, EditorialDecisionRecord.Decision.DESK_REJECT)
            ).order_by('-created_at').first()
            if rejection and rejection.editor_id == request.user.pk and not request.user.is_superuser:
                messages.error(request, 'You rejected this paper, so someone else decides the appeal.')
                return redirect('publishing:editorial_manage', manuscript_number=ms.manuscript_number)
            outcome = (request.POST.get('appeal_outcome') or '').strip()
            res_notes = (request.POST.get('resolution_notes') or '').strip()
            valid_outcomes = {
                ManuscriptAppeal.Status.UPHELD_REJECTION,
                ManuscriptAppeal.Status.REOPENED_ASSESSMENT,
                ManuscriptAppeal.Status.REOPENED_REVIEW,
            }
            if outcome in valid_outcomes:
                with transaction.atomic():
                    if ManuscriptAppeal.objects.select_for_update().get(pk=appeal.pk).resolved_at:
                        raise StatusChangedError()
                    appeal.status = outcome
                    appeal.resolution_notes = res_notes or f'Appeal resolved ({appeal.get_status_display()}) by Editor-in-Chief.'
                    appeal.handled_by = request.user
                    appeal.resolved_at = timezone.now()
                    appeal.save()
                    if outcome == ManuscriptAppeal.Status.REOPENED_ASSESSMENT and ms.status == Manuscript.Status.REJECTED:
                        transition_manuscript_status(
                            ms,
                            Manuscript.Status.EDITORIAL_ASSESSMENT,
                            actor=request.user,
                            reason=f'Appeal reopened for editorial assessment by Editor-in-Chief: {appeal.resolution_notes}',
                        )
                    elif outcome == ManuscriptAppeal.Status.REOPENED_REVIEW and ms.status == Manuscript.Status.REJECTED:
                        transition_manuscript_status(
                            ms,
                            Manuscript.Status.UNDER_REVIEW,
                            actor=request.user,
                            reason=f'Appeal reopened for independent peer review by Editor-in-Chief: {appeal.resolution_notes}',
                        )
                log_audit_event(
                    action='publishing.appeal.resolved',
                    resource_type='manuscript',
                    resource_id=ms.manuscript_number,
                    request=request,
                    metadata={'outcome': outcome},
                )
                notify_user(
                    recipient=ms.submitting_author,
                    subject=f'Appeal Decision ({appeal.get_status_display()}): {ms.manuscript_number}',
                    body=f'Your appeal for {ms.manuscript_number} has been resolved: {appeal.get_status_display()}.\n\nNotes:\n{appeal.resolution_notes}',
                    event_type='appeal_resolved',
                    manuscript=ms,
                )
                messages.success(request, f'Appeal marked as {appeal.get_status_display()}.')
            return redirect('publishing:editorial_manage', manuscript_number=ms.manuscript_number)

        elif action == 'save_integrity':
            integrity_form = ResearchIntegrityForm(request.POST, instance=integrity)
            if integrity_form.is_valid():
                obj = integrity_form.save(commit=False)
                obj.updated_by = request.user
                obj.save()
                log_audit_event(
                    action='publishing.integrity.updated',
                    resource_type='manuscript',
                    resource_id=ms.manuscript_number,
                    request=request,
                )
                messages.success(request, 'Research integrity verification checklist saved.')
                return redirect('publishing:editorial_manage', manuscript_number=ms.manuscript_number)

        elif action == 'review_ai' and latest_ai_report:
            ai_form = AIEditorialReviewForm(request.POST, instance=latest_ai_report)
            if ai_form.is_valid():
                rep = ai_form.save(commit=False)
                rep.reviewed_by = request.user
                rep.reviewed_at = timezone.now()
                rep.save()
                log_audit_event(
                    action='publishing.ai_report.reviewed',
                    resource_type='ai_detection_report',
                    resource_id=str(rep.pk),
                    request=request,
                    metadata={'classification': rep.editorial_classification},
                )
                messages.success(request, 'Human editorial assessment recorded for AI screening report.')
                return redirect('publishing:editorial_manage', manuscript_number=ms.manuscript_number)

        elif action == 'review_similarity' and latest_sim_report:
            sim_form = SimilarityEditorialReviewForm(request.POST, instance=latest_sim_report)
            if sim_form.is_valid():
                rep = sim_form.save(commit=False)
                rep.reviewed_by = request.user
                rep.reviewed_at = timezone.now()
                rep.save()
                log_audit_event(
                    action='publishing.similarity_report.reviewed',
                    resource_type='similarity_report',
                    resource_id=str(rep.pk),
                    request=request,
                    metadata={'assessment': rep.editorial_assessment},
                )
                messages.success(request, 'Editorial assessment recorded for text similarity report.')
                return redirect('publishing:editorial_manage', manuscript_number=ms.manuscript_number)

        elif action == 'rerun_verification' and latest_version:
            dispatch_verification_pipeline(latest_version)
            messages.success(request, f'Re-ran automated verification and Stage 2 screening on v{latest_version.version_number}.')
            return redirect('publishing:editorial_manage', manuscript_number=ms.manuscript_number)

        elif action == 'record_decision':
            decision_form = EditorialDecisionForm(request.POST)
            if request.POST.get('seen_status') != ms.status:
                raise StatusChangedError()
            if decision_form.is_valid():
                rec: EditorialDecisionRecord = decision_form.save(commit=False)
                status_map = {
                    EditorialDecisionRecord.Decision.SEND_TO_REVIEW: Manuscript.Status.UNDER_REVIEW,
                    EditorialDecisionRecord.Decision.RETURN_COMPLIANCE: Manuscript.Status.COMPLIANCE_REVISION,
                    EditorialDecisionRecord.Decision.MINOR_REVISION: Manuscript.Status.MINOR_REVISION,
                    EditorialDecisionRecord.Decision.MAJOR_REVISION: Manuscript.Status.MAJOR_REVISION,
                    EditorialDecisionRecord.Decision.ACCEPT: Manuscript.Status.ACCEPTED,
                    EditorialDecisionRecord.Decision.DESK_REJECT: Manuscript.Status.REJECTED,
                    EditorialDecisionRecord.Decision.REJECT: Manuscript.Status.REJECTED,
                }
                target_status = status_map[rec.decision]
                exception_reason = (request.POST.get('review_exception_reason') or '').strip()
                try:
                    ms.assigned_editor = request.user
                    rec.manuscript = ms
                    rec.manuscript_version = latest_version
                    rec.editor = request.user
                    rec.round_number = ms.current_version_number
                    with transaction.atomic():
                        exception_used = (
                            target_status == Manuscript.Status.ACCEPTED
                            and ms.status in Manuscript.UNDECIDED
                            and review_rules.missing_reviews(ms, deciding_editor=request.user) > 0
                        )
                        changed = transition_manuscript_status(
                            ms,
                            target_status,
                            actor=request.user,
                            version=latest_version,
                            reason=f'Editorial decision: {rec.get_decision_display()}',
                            extra_update_fields=['assigned_editor'],
                            review_exception_reason=exception_reason,
                        )
                        if changed is None:
                            raise ValidationError(f'The paper is already in this state: {ms.get_status_display()}.')
                        rec.review_exception_reason = exception_reason if exception_used else ''
                        rec.save()
                except ValidationError as exc:
                    for message in exc.messages:
                        messages.error(request, message)
                    return redirect('publishing:editorial_manage', manuscript_number=ms.manuscript_number)

                log_audit_event(
                    action='publishing.editorial.decision',
                    resource_type='manuscript',
                    resource_id=ms.manuscript_number,
                    request=request,
                    metadata={'decision': rec.decision},
                )
                notify_user(
                    recipient=ms.submitting_author,
                    subject=f'Editorial Decision ({rec.get_decision_display()}): {ms.manuscript_number}',
                    body=(
                        f'An editorial decision has been recorded for "{ms.title}" ({ms.manuscript_number}):\n\n'
                        f'Decision: {rec.get_decision_display()}\n\n'
                        f'Editorial Letter:\n{rec.decision_letter}'
                    ),
                    event_type='editorial_decision',
                    manuscript=ms,
                )
                messages.success(request, f'Editorial decision "{rec.get_decision_display()}" recorded and author notified.')
                return redirect('publishing:editorial_manage', manuscript_number=ms.manuscript_number)

    # Strictly NEVER pass fee invoices to editorial views (Spec v2 Section 12)
    return render(
        request,
        'publishing/portal_editorial_manage.html',
        {
            'manuscript': ms,
            'latest_version': latest_version,
            'latest_v_report': latest_v_report,
            'latest_ai_report': latest_ai_report,
            'latest_sim_report': latest_sim_report,
            'integrity': integrity,
            **own_ids(decision_form=decision_form, assign_form=assign_form, integrity_form=integrity_form, ai_form=ai_form, sim_form=sim_form, allegation_form=allegation_form),
            'allegation_cases': ms.allegation_cases.all(),
            'allegation_status_choices': IntegrityAllegationCase.Status.choices,
            'denied_authors': [row for row in ms.authors.all() if row.denied_at and not row.denial_accepted_at],
            # Leaves out the reviews this editor may not talk about, see publishing/chat_rules.py.
            'open_chats': set(conversations(request.user).filter(manuscript=ms).values_list('pk', flat=True)),
            'appeals': ms.appeals.all(),
            'appeal_outcome_choices': [
                (ManuscriptAppeal.Status.REOPENED_ASSESSMENT, ManuscriptAppeal.Status.REOPENED_ASSESSMENT.label),
                (ManuscriptAppeal.Status.REOPENED_REVIEW, ManuscriptAppeal.Status.REOPENED_REVIEW.label),
                (ManuscriptAppeal.Status.UPHELD_REJECTION, ManuscriptAppeal.Status.UPHELD_REJECTION.label),
            ],
            'state_transitions': ms.state_transitions.all()[:25],
            'reviews_done': review_rules.completed_reviews(ms, deciding_editor=request.user),
            'reviews_missing': review_rules.missing_reviews(ms, deciding_editor=request.user),
            'can_accept_without_reviews': review_rules.may_accept_without_reviews(request.user, ms),
            'can_resolve_appeal': can_resolve_appeal,
            'can_produce_paper': can(request.user, PRODUCE_PAPER, ms),
            **_portal_nav_context(request.user),
        },
    )


# =============================================================================
# PUBLISHER PRODUCTION & BRANDING STUDIO (Design #2 + Spec v2 Proofing/DOI/Parity)
# =============================================================================


@require_action(PRODUCE_PAPER, login_url=LOGIN_URL, message='The production studio is for the production team of a journal.')
def production_studio_view(request):
    journal_filter = (request.GET.get('journal') or '').strip()
    queue = allowed(request.user, PRODUCE_PAPER, Manuscript.objects.all()).select_related(
        'journal', 'submitting_author', 'publication_record'
    )
    if journal_filter:
        queue = queue.filter(journal__slug=journal_filter)
    page_obj, pagination_query = _paginate(request, queue, per_page=25)
    return render(
        request,
        'publishing/portal_production_studio.html',
        {
            'manuscripts': page_obj,
            'page_obj': page_obj,
            'pagination_query': pagination_query,
            **_portal_nav_context(request.user),
        },
    )


PROOF_CLEARED_STATUSES = {
    PublicationRecord.AuthorProofStatus.APPROVED,
    PublicationRecord.AuthorProofStatus.WAIVED,
}


def _proof_gate_message(pub_record) -> str:
    status = pub_record.author_proof_status
    if status == PublicationRecord.AuthorProofStatus.CORRECTIONS_REQUESTED:
        return 'The author asked for proof corrections. Apply them and send a new proof, or record a waiver, before approving or publishing.'
    if status == PublicationRecord.AuthorProofStatus.PENDING_AUTHOR:
        return 'The author has not answered the proof yet. Wait for their approval, or record a waiver, before approving or publishing.'
    return 'Send the proof to the author (or record a waiver) before approving or publishing.'


@login_required(login_url=LOGIN_URL)
@_report_changed_paper
def production_manage_view(request, manuscript_number):
    ms = get_object_or_404(
        Manuscript.objects.select_related('journal', 'submitting_author').prefetch_related('authors', 'versions'),
        manuscript_number=manuscript_number,
    )
    enforce_paper(
        request, PRODUCE_PAPER, ms, 'Only the production team of this journal can open this page, once the paper is accepted.'
    )

    pub_record, created = PublicationRecord.get_or_create_for_manuscript(ms)
    if created and ms.status == Manuscript.Status.ACCEPTED:
        transition_manuscript_status(
            ms,
            Manuscript.Status.IN_PRODUCTION,
            actor=request.user,
            reason='Entered Publisher Production Studio.',
        )

    form = PublicationProductionForm(instance=pub_record, journal=ms.journal)

    if request.method == 'POST':
        action = request.POST.get('action', '')
        if pub_record.has_only_old_pdf and action in {'generate_preview', 'send_author_proof', 'approve_proof'}:
            messages.error(
                request, 'This paper came from the research desk with its own PDF. There is no manuscript file to make a new PDF from.'
            )
            return redirect('publishing:production_manage', manuscript_number=ms.manuscript_number)
        if action in {'generate_preview', 'approve_proof', 'publish_official'}:
            allowed, retry_after = check_rate_limit(
                request,
                scope='production_pdf',
                limit=30,
                window_seconds=3600,
            )
            if not allowed:
                return rate_limit_exceeded_response(
                    'Production PDF generation rate limit exceeded. Please wait before retrying.',
                    retry_after,
                )

        if action in {'save_metadata', 'generate_preview'}:
            form = PublicationProductionForm(request.POST, instance=pub_record, journal=ms.journal)
            if form.is_valid():
                pub_record = form.save()
                if action == 'generate_preview':
                    generate_publication_preview_pdf(pub_record)
                    if ms.status in {Manuscript.Status.ACCEPTED, Manuscript.Status.IN_PRODUCTION}:
                        transition_manuscript_status(
                            ms,
                            Manuscript.Status.PROOF_REVIEW,
                            actor=request.user,
                            reason='Branded publication preview PDF generated with source-vs-output parity check.',
                        )
                    log_audit_event(
                        action='publishing.production.preview_generated',
                        resource_type='publication_record',
                        resource_id=pub_record.article_number,
                        request=request,
                    )
                    messages.success(request, 'Official Branded Preview PDF generated and Source-vs-Output Parity check updated.')
                else:
                    if pub_record.notice_type == PublicationRecord.NoticeType.RETRACTION and pub_record.is_published:
                        if ms.status == Manuscript.Status.PUBLISHED:
                            transition_manuscript_status(
                                ms,
                                Manuscript.Status.RETRACTED,
                                actor=request.user,
                                reason=f'Formal retraction notice issued: {pub_record.notice_text[:200]}',
                            )
                        pub_record.version_number += 1
                        pub_record.save(update_fields=['version_number'])
                        finalize_official_publication_pdf(
                            pub_record,
                            request.user,
                            change_summary=f'Retraction Notice: {pub_record.notice_text}',
                        )
                    elif pub_record.notice_type == PublicationRecord.NoticeType.CORRECTION and pub_record.is_published:
                        pub_record.version_number += 1
                        pub_record.save(update_fields=['version_number'])
                        finalize_official_publication_pdf(
                            pub_record,
                            request.user,
                            change_summary=f'Correction Notice: {pub_record.notice_text}',
                        )
                    messages.success(request, 'Publication metadata saved and archival version snapshot preserved.')
                return redirect('publishing:production_manage', manuscript_number=ms.manuscript_number)

        elif action == 'reserve_doi':
            res = reserve_doi_for_publication(pub_record)
            log_audit_event(
                action='publishing.doi.reserved',
                resource_type='publication_record',
                resource_id=pub_record.article_number,
                request=request,
                metadata=res,
            )
            if res.get('reserved'):
                messages.success(request, f'DOI reserved prior to final render: {res.get("doi")} (status: {pub_record.get_doi_status_display()}).')
            else:
                messages.warning(request, res.get('reason', 'Unable to reserve DOI.'))
            return redirect('publishing:production_manage', manuscript_number=ms.manuscript_number)

        elif action == 'send_author_proof':
            if not pub_record.preview_pdf_file:
                generate_publication_preview_pdf(pub_record)
            pub_record.author_proof_status = PublicationRecord.AuthorProofStatus.PENDING_AUTHOR
            pub_record.author_proof_deadline = timezone.now().date() + timedelta(days=7)
            pub_record.save(update_fields=['author_proof_status', 'author_proof_deadline', 'updated_at'])
            log_audit_event(
                action='publishing.proof.sent_to_author',
                resource_type='publication_record',
                resource_id=pub_record.article_number,
                request=request,
            )
            notify_user(
                recipient=ms.submitting_author,
                subject=f'Author Proof Ready for Review: {ms.manuscript_number}',
                body=(
                    f'Your branded publication proof for "{ms.title}" ({pub_record.article_number}) is ready.\n\n'
                    f'Please sign in to your manuscript portal to inspect the proof PDF and either approve it or submit '
                    f'typographical corrections by {pub_record.author_proof_deadline.strftime("%d %b %Y")}.'
                ),
                event_type='author_proof_sent',
                manuscript=ms,
            )
            messages.success(request, 'Author proof dispatched to the submitting author with a 7-day proofing deadline.')
            return redirect('publishing:production_manage', manuscript_number=ms.manuscript_number)

        elif action == 'waive_author_proof':
            reason = (request.POST.get('proof_waiver_reason') or '').strip()
            if len(reason) < 8:
                messages.error(request, 'Provide a recorded waiver reason (at least 8 characters) to waive author proofing.')
                return redirect('publishing:production_manage', manuscript_number=ms.manuscript_number)
            pub_record.author_proof_status = PublicationRecord.AuthorProofStatus.WAIVED
            pub_record.author_proof_waiver_reason = reason
            pub_record.save(update_fields=['author_proof_status', 'author_proof_waiver_reason', 'updated_at'])
            log_audit_event(
                action='publishing.proof.waived',
                resource_type='publication_record',
                resource_id=pub_record.article_number,
                request=request,
                metadata={'reason': reason[:200]},
            )
            messages.info(request, 'Author proofing waived with recorded publisher justification.')
            return redirect('publishing:production_manage', manuscript_number=ms.manuscript_number)

        elif action == 'log_production_edit':
            edit_summary = (request.POST.get('edit_summary') or '').strip()
            if edit_summary:
                entries = list(pub_record.production_edit_log_json or [])
                entries.append({
                    'timestamp': timezone.now().isoformat(),
                    'editor': request.user.email,
                    'summary': edit_summary[:400],
                })
                pub_record.production_edit_log_json = entries
                pub_record.save(update_fields=['production_edit_log_json', 'updated_at'])
                log_audit_event(
                    action='publishing.production.edit_logged',
                    resource_type='publication_record',
                    resource_id=pub_record.article_number,
                    request=request,
                    metadata={'summary': edit_summary[:200]},
                )
                messages.success(request, 'Production copyedit/layout change logged.')
            return redirect('publishing:production_manage', manuscript_number=ms.manuscript_number)

        elif action == 'approve_proof':
            if pub_record.author_proof_status not in PROOF_CLEARED_STATUSES:
                messages.error(request, _proof_gate_message(pub_record))
                return redirect('publishing:production_manage', manuscript_number=ms.manuscript_number)
            finalize_official_publication_pdf(
                pub_record,
                request.user,
                change_summary='Publisher proof approved and locked prior to official release.',
            )
            log_audit_event(
                action='publishing.production.proof_approved',
                resource_type='publication_record',
                resource_id=pub_record.article_number,
                request=request,
            )
            messages.success(request, 'Final branded PDF proof approved, parity-checked, and archived for official release.')
            return redirect('publishing:production_manage', manuscript_number=ms.manuscript_number)

        elif action == 'register_doi':
            result = attempt_crossref_doi_registration(pub_record)
            log_audit_event(
                action='publishing.doi.attempt',
                resource_type='publication_record',
                resource_id=pub_record.article_number,
                request=request,
                metadata={'status': result.get('status')},
            )
            if result.get('status') == 'submitted':
                system = 'the Crossref TEST system' if result.get('test_system') else 'Crossref'
                messages.success(
                    request,
                    f'Metadata for {result.get("doi")} sent to {system}. Crossref usually confirms within minutes; '
                    'the status updates automatically.',
                )
            elif result.get('status') == 'failed':
                messages.error(request, f'Crossref deposit failed: {result.get("error")}')
            else:
                messages.warning(
                    request,
                    f'DOI remains {pub_record.get_doi_status_display()}: {result.get("reason") or result.get("error")}',
                )
            return redirect('publishing:production_manage', manuscript_number=ms.manuscript_number)

        elif action == 'publish_official':
            if pub_record.is_published or ms.status in {Manuscript.Status.PUBLISHED, Manuscript.Status.RETRACTED}:
                messages.info(request, f'Article {pub_record.article_number} has already been released; nothing was republished.')
                return redirect('publishing:production_manage', manuscript_number=ms.manuscript_number)
            if pub_record.author_proof_status not in PROOF_CLEARED_STATUSES:
                messages.error(request, _proof_gate_message(pub_record))
                return redirect('publishing:production_manage', manuscript_number=ms.manuscript_number)
            if ms.has_open_authorship_question:
                messages.error(
                    request, 'Somebody on the author list says they did not write this paper. An editor-in-chief settles that first.'
                )
                return redirect('publishing:production_manage', manuscript_number=ms.manuscript_number)
            if not pub_record.final_pdf_file:
                if fees.publication_is_held(ms):
                    log_audit_event(
                        action='publishing.fee.publication_blocked',
                        resource_type='manuscript',
                        resource_id=ms.manuscript_number,
                        outcome=AuditEvent.Outcome.DENIED,
                        request=request,
                    )
                    messages.error(request, fees.PUBLICATION_HOLD)
                    return redirect('publishing:production_manage', manuscript_number=ms.manuscript_number)
                finalize_official_publication_pdf(
                    pub_record,
                    request.user,
                    change_summary='Initial official public archival release.',
                )
            already_published = False
            try:
                with transaction.atomic():
                    locked_ms = (
                        Manuscript.objects.select_for_update(of=('self',))
                        .select_related('journal', 'submitting_author')
                        .get(pk=ms.pk)
                    )
                    locked_pub = (
                        PublicationRecord.objects.select_for_update(of=('self',))
                        .select_related('journal')
                        .get(pk=pub_record.pk)
                    )
                    if locked_pub.is_published or locked_ms.status in {Manuscript.Status.PUBLISHED, Manuscript.Status.RETRACTED}:
                        already_published = True
                    else:
                        if locked_ms.status != ms.status:
                            raise StatusChangedError()
                        if locked_pub.author_proof_status not in PROOF_CLEARED_STATUSES:
                            raise ValidationError(_proof_gate_message(locked_pub))
                        if locked_ms.has_open_authorship_question:
                            raise ValidationError(
                                'Somebody on the author list says they did not write this paper. An editor-in-chief settles that first.'
                            )
                        fees.require_no_publication_hold(locked_ms)
                        if not locked_pub.publication_date:
                            locked_pub.publication_date = timezone.now().date()
                        locked_pub.manuscript = locked_ms
                        locked_pub.is_published = True
                        locked_pub.published_at = timezone.now()
                        locked_pub.save(update_fields=['publication_date', 'is_published', 'published_at', 'updated_at'])

                        locked_ms.published_at = locked_pub.published_at
                        transition_manuscript_status(
                            locked_ms,
                            Manuscript.Status.PUBLISHED,
                            actor=request.user,
                            reason=f'Officially published as {locked_pub.article_number}.',
                            extra_update_fields=['published_at'],
                        )
                        ms, pub_record = locked_ms, locked_pub
            except ValidationError as exc:
                if getattr(exc, 'code', None) == 'publication_hold' or fees.PUBLICATION_HOLD in exc.messages:
                    log_audit_event(
                        action='publishing.fee.publication_blocked',
                        resource_type='manuscript',
                        resource_id=ms.manuscript_number,
                        outcome=AuditEvent.Outcome.DENIED,
                        request=request,
                    )
                for msg in exc.messages:
                    messages.error(request, msg)
                return redirect('publishing:production_manage', manuscript_number=ms.manuscript_number)
            if already_published:
                messages.info(request, f'Article {pub_record.article_number} has already been released; nothing was republished.')
                return redirect('publishing:production_manage', manuscript_number=ms.manuscript_number)
            cache.delete_many(['pub:home_stats:v1', 'pub:repo_years:v1'])

            if ms.journal.doi_prefix and crossref_is_connected():
                deposit = attempt_crossref_doi_registration(pub_record)
                log_audit_event(
                    action='publishing.doi.attempt',
                    resource_type='publication_record',
                    resource_id=pub_record.article_number,
                    request=request,
                    metadata={'status': deposit.get('status'), 'trigger': 'publish_official'},
                )

            log_audit_event(
                action='publishing.article.published',
                resource_type='publication_record',
                resource_id=pub_record.article_number,
                request=request,
                metadata={'journal': ms.journal.code, 'doi_status': pub_record.doi_status},
            )
            notify_user(
                recipient=ms.submitting_author,
                subject=f'Officially Published: {ms.title} ({pub_record.article_number})',
                body=(
                    f'Congratulations! Your manuscript "{ms.title}" ({ms.manuscript_number}) has been officially published '
                    f'in {ms.journal.title}, Vol. {pub_record.volume}, Issue {pub_record.issue} (Article {pub_record.article_number}).\n\n'
                    f'DOI Status: {pub_record.display_doi}\n'
                    'Your branded official PDF is now live in the searchable public research repository.'
                ),
                event_type='article_published',
                manuscript=ms,
            )
            messages.success(request, f'Article {pub_record.article_number} is now officially published in the public repository!')
            return redirect('publishing:production_manage', manuscript_number=ms.manuscript_number)

    return render(
        request,
        'publishing/portal_production_manage.html',
        {
            'manuscript': ms,
            'pub_record': pub_record,
            'version_history': pub_record.version_history.all(),
            'publication_hold': '' if pub_record.is_published or not fees.publication_is_held(ms) else fees.PUBLICATION_HOLD,
            'form': form,
            **_portal_nav_context(request.user),
        },
    )


@login_required(login_url=LOGIN_URL)
def production_download_preview_pdf_view(request, manuscript_number):
    ms = get_object_or_404(Manuscript, manuscript_number=manuscript_number)
    enforce_paper(request, PRODUCE_PAPER, ms, 'Only the production team of this journal can open this file.')
    pub_record = get_object_or_404(PublicationRecord.objects.select_related('journal'), manuscript=ms)
    pdf_field = pub_record.final_pdf_file or pub_record.preview_pdf_file
    if not pdf_field:
        raise Http404('No preview PDF has been generated yet.')
    log_audit_event(
        action='publishing.confidential_file.accessed',
        resource_type='publication_preview',
        resource_id=pub_record.article_number,
        request=request,
    )
    return build_high_throughput_file_response(
        request,
        pdf_field,
        filename=f'{pub_record.journal.code}_{pub_record.article_number}_preview.pdf',
        content_type='application/pdf',
        as_attachment=False,
        is_public=False,
    )


# =============================================================================
# ADMINISTRATOR PUBLISHING OVERVIEW DASHBOARD (Spec v2 Analytics + Fees)
# =============================================================================


@require_action(VIEW_REPORTS, login_url=LOGIN_URL, message='The publishing overview is for administrators and division managers.')
def publishing_admin_dashboard_view(request):
    user = request.user
    manages_fees = can_anywhere(user, MANAGE_FEES)
    billable_papers = allowed(user, MANAGE_FEES, Manuscript.objects.all())
    invoices = allowed(user, MANAGE_FEES, PublishingFeeInvoice.objects.select_related('manuscript__submitting_author'))
    fee_form = PublishingFeeInvoiceForm(manuscripts=billable_papers)
    if request.method == 'POST':
        if not manages_fees:
            raise PermissionDenied('You do not manage the fees of any journal.')
        action = request.POST.get('action', '')
        if action == 'create_fee_invoice':
            fee_form = PublishingFeeInvoiceForm(request.POST, manuscripts=billable_papers)
            if fee_form.is_valid():
                data = fee_form.cleaned_data
                try:
                    inv = fees.issue_by_hand(
                        data['manuscript'], fee_type=data['fee_type'], amount=data['amount'], currency=data['currency'],
                        actor=request.user, request=request,
                    )
                except ValidationError as exc:
                    messages.error(request, ' '.join(exc.messages))
                    return redirect('publishing:admin_dashboard')
                log_audit_event(
                    action='publishing.fee.invoice_created',
                    resource_type='fee_invoice',
                    resource_id=inv.invoice_number,
                    request=request,
                )
                if inv.is_payable and inv.manuscript.submitting_author:
                    pay_link = main_url(
                        request, reverse('publishing:manuscript_detail', kwargs={'manuscript_number': inv.manuscript.manuscript_number})
                    )
                    notify_user(
                        inv.manuscript.submitting_author,
                        subject=f'Invoice {inv.invoice_number}: {inv.get_fee_type_display()} for {inv.manuscript.manuscript_number}',
                        body=(
                            f'An invoice has been issued for your manuscript "{inv.manuscript.title}".\n\n'
                            f'Invoice: {inv.invoice_number}\n'
                            f'Fee: {inv.get_fee_type_display()}\n'
                            f'Amount due: {inv.currency} {inv.amount}\n\n'
                            f'View and pay it securely from your manuscript page:\n{pay_link}\n\n'
                            'If you are eligible for a waiver, reply to the editorial office before paying.'
                        ),
                        event_type='fee_invoice_issued',
                        manuscript=inv.manuscript,
                    )
                messages.success(request, f'Fee invoice {inv.invoice_number} created and the author was notified.')
                return redirect('publishing:admin_dashboard')
        elif action == 'waive_fee_invoice':
            inv = get_object_or_404(invoices, pk=_posted_id(request, 'invoice_id'))
            try:
                fees.waive(inv, reason=request.POST.get('waiver_reason', ''), actor=request.user, request=request)
                messages.success(request, f'Invoice {inv.invoice_number} marked as Waived.')
            except ValidationError as exc:
                messages.error(request, ' '.join(exc.messages))
            return redirect('publishing:admin_dashboard')
        elif action == 'record_fee_payment':
            inv = get_object_or_404(invoices, pk=_posted_id(request, 'invoice_id'))
            try:
                fees.record_outside_payment(
                    inv, reference=request.POST.get('payment_reference', ''), actor=request.user, request=request
                )
                messages.success(request, f'Invoice {inv.invoice_number} marked as Paid.')
            except ValidationError as exc:
                messages.error(request, ' '.join(exc.messages))
            return redirect('publishing:admin_dashboard')
        elif action == 'refund_fee_invoice':
            inv = get_object_or_404(invoices, pk=_posted_id(request, 'invoice_id'))
            try:
                outcome = fees.refund(inv, reason=request.POST.get('refund_reason', ''), actor=request.user, request=request)
            except ValidationError as exc:
                messages.error(request, ' '.join(exc.messages))
                return redirect('publishing:admin_dashboard')
            messages.success(request, f'Invoice {inv.invoice_number} refunded ({outcome.refund_reference}). The author was notified.')
            return redirect('publishing:admin_dashboard')

    def reported(model):
        return allowed(user, VIEW_REPORTS, model.objects.all())

    papers = reported(Manuscript)
    status_counts = {
        row['status']: row['total'] for row in papers.order_by().values('status').annotate(total=Count('id'))
    }
    accepted_total = (
        status_counts.get(Manuscript.Status.ACCEPTED, 0)
        + status_counts.get(Manuscript.Status.IN_PRODUCTION, 0)
        + status_counts.get(Manuscript.Status.PROOF_REVIEW, 0)
        + status_counts.get(Manuscript.Status.PUBLISHED, 0)
    )
    rejected_total = status_counts.get(Manuscript.Status.REJECTED, 0)
    decided_total = accepted_total + rejected_total
    acceptance_rate_pct = round((accepted_total / decided_total) * 100.0, 1) if decided_total > 0 else None

    # Overdue peer reviews
    today = timezone.now().date()
    overdue_reviews_count = reported(PeerReview).open().filter(due_date__lt=today).count()

    # Median days from submission to first terminal/revision editorial decision
    decision_days: list[float] = []
    for dec in reported(EditorialDecisionRecord).select_related('manuscript').only('created_at', 'manuscript__submitted_at')[:500]:
        if dec.manuscript and dec.manuscript.submitted_at:
            delta = (dec.created_at - dec.manuscript.submitted_at).total_seconds() / 86400.0
            if delta >= 0:
                decision_days.append(round(delta, 1))
    median_days_to_decision = round(float(median(decision_days)), 1) if decision_days else None

    # Failed screening jobs & total estimated screening spend
    failed_screening_jobs = (
        reported(AIDetectionReport).filter(connection_status=AIDetectionReport.ConnectionStatus.ERROR).count()
        + reported(SimilarityReport).filter(connection_status=SimilarityReport.ConnectionStatus.ERROR).count()
    )
    ai_spend = reported(AIDetectionReport).aggregate(s=Sum('estimated_cost_usd'))['s'] or Decimal('0.0000')
    sim_spend = reported(SimilarityReport).aggregate(s=Sum('estimated_cost_usd'))['s'] or Decimal('0.0000')
    total_screening_spend_usd = round(ai_spend + sim_spend, 4)

    # Editorial board / reviewer authored share % (Spec v2 Section 11 transparency metric)
    total_submitted_non_draft = sum(v for k, v in status_counts.items() if k != Manuscript.Status.DRAFT)
    board = UserRoleAssignment.objects.live().filter(role__slug__in=roles_with(HANDLE_PAPER) | roles_with(REVIEW_PAPERS))
    board_authored_count = (
        papers.exclude(status=Manuscript.Status.DRAFT).filter(submitting_author__in=board.values('user')).count()
    )
    board_authored_share_pct = (
        round((board_authored_count / total_submitted_non_draft) * 100.0, 1)
        if total_submitted_non_draft > 0
        else 0.0
    )

    open_cope_cases = reported(IntegrityAllegationCase).filter(
        status__in=[IntegrityAllegationCase.Status.OPEN, IntegrityAllegationCase.Status.UNDER_INVESTIGATION]
    ).count()
    pending_appeals = reported(ManuscriptAppeal).filter(status=ManuscriptAppeal.Status.OPEN).count()

    overview = {
        'total_submissions': sum(status_counts.values()),
        'awaiting_verification': status_counts.get(Manuscript.Status.SUBMITTED, 0) + status_counts.get(Manuscript.Status.VERIFYING, 0),
        'compliance_corrections': status_counts.get(Manuscript.Status.COMPLIANCE_REVISION, 0),
        'awaiting_editorial': status_counts.get(Manuscript.Status.EDITORIAL_ASSESSMENT, 0),
        'under_peer_review': status_counts.get(Manuscript.Status.UNDER_REVIEW, 0),
        'accepted': status_counts.get(Manuscript.Status.ACCEPTED, 0) + status_counts.get(Manuscript.Status.IN_PRODUCTION, 0) + status_counts.get(Manuscript.Status.PROOF_REVIEW, 0),
        'rejected': rejected_total,
        'published': reported(PublicationRecord).filter(is_published=True).count(),
        'overdue_reviews_count': overdue_reviews_count,
        'median_days_to_decision': median_days_to_decision,
        'acceptance_rate_pct': acceptance_rate_pct,
        'failed_screening_jobs': failed_screening_jobs,
        'total_screening_spend_usd': total_screening_spend_usd,
        'board_authored_share_pct': board_authored_share_pct,
        'open_cope_cases': open_cope_cases,
        'pending_appeals': pending_appeals,
    }
    # The audit trail and the provider settings cover every journal, so they need the role for the whole group.
    sees_whole_group = can(user, VIEW_REPORTS)
    audit_logs = events_visible_to(user).filter(action__startswith='publishing.')
    return render(
        request,
        'publishing/portal_admin_dashboard.html',
        {
            'overview': overview,
            'journals': allowed(user, VIEW_REPORTS, Journal.objects.prefetch_related('author_templates', 'brand_templates')),
            'sees_whole_group': sees_whole_group,
            'providers': ExternalProviderConfig.objects.all() if sees_whole_group else [],
            'audit_logs': audit_logs[:25] if sees_whole_group else [],
            'manages_fees': manages_fees,
            'fee_invoices': invoices[:30] if manages_fees else [],
            'fee_form': fee_form,
            **_portal_nav_context(request.user),
        },
    )


# =============================================================================
# SIGNED, REPEAT-SAFE PAYMENT WEBHOOK ENDPOINT (Spec v2 Section 12)
# =============================================================================


@csrf_exempt
def fee_webhook_view(request):
    """Receive HMAC-SHA256 signed payment/refund webhooks and process idempotently by event_id."""
    if request.method != 'POST':
        return JsonResponse({'error': 'Method not allowed'}, status=405)

    secret = getattr(settings, 'PUBLISHING_FEE_WEBHOOK_SECRET', '') or os.environ.get('PUBLISHING_FEE_WEBHOOK_SECRET', '')
    sig = request.META.get('HTTP_X_PUBLISHING_SIGNATURE', '')
    invoice, was_duplicate, msg = verify_and_record_fee_webhook(request.body, sig, secret)
    if invoice is None:
        status_code = 401 if 'signature' in msg.lower() or 'secret' in msg.lower() else 400
        return JsonResponse({'ok': False, 'message': msg}, status=status_code)

    if not was_duplicate:
        log_audit_event(
            action='publishing.fee.webhook_applied',
            resource_type='fee_invoice',
            resource_id=invoice.invoice_number,
            request=request,
            metadata={'status': invoice.status, 'event_id': invoice.webhook_event_id},
        )
    return JsonResponse(
        {
            'ok': True,
            'duplicate': was_duplicate,
            'invoice_number': invoice.invoice_number,
            'status': invoice.status,
            'message': msg,
        },
        status=200,
    )
