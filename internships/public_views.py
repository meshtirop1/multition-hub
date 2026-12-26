"""Public Internship Portal, Certificate Verification, Unified Authentication, and Fee Webhook views."""

from __future__ import annotations


from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout
from django.core.paginator import Paginator
from django.db.models import Case, IntegerField, Q, Value, When
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from accounts.audit import get_client_ip, log_audit_event
from accounts.email_verification import safe_next, send_verification_email
from accounts.models import User
from accounts.portals import INTERNSHIPS
from accounts.signin import (
    LOCKED_MESSAGE,
    may_try_password,
    password_accepted,
    password_refused,
    remember_device,
    second_step,
    start_second_step,
    typed_email,
)
from divisions.services import division_frame
from internships.forms import ApplicantRegistrationForm, IMSLoginForm
from internships.models import (
    CertificateVerificationLog,
    InternshipCategory,
    InternshipEnrollment,
    InternshipOpportunity,
    InternshipProfile,
    IssuedCertificate,
)
from internships.permissions import (
    can_open_opportunity,
    get_or_create_ims_profile,
    is_ims_coordinator,
    is_ims_recruitment_officer,
    is_ims_supervisor_or_mentor,
)
from internships.services.workflows import verify_and_record_application_fee_webhook
from multition.addresses import main_url
from multition.certificates.checks import check_page, refuse_too_many
from multition.certificates.numbers import clean_number
from multition.query_values import id_or_none
from payments.fees import attach_position_fees, open_position_fees, position_fee
from publishing.services.rate_limit import check_rate_limit, rate_limit_exceeded_response
from website.seo import list_page_seo, page_title, safe_jsonld, summary
from workspace.models import Department

POSITIONS_PER_PAGE = 20


def _smart_portal_redirect(user):
    if is_ims_coordinator(user):
        return redirect('internships:admin_dashboard')
    if is_ims_recruitment_officer(user):
        return redirect('internships:recruitment_dashboard')
    if is_ims_supervisor_or_mentor(user):
        return redirect('internships:supervisor_dashboard')
    if InternshipEnrollment.objects.filter(intern=user).exists():
        return redirect('internships:intern_dashboard')
    return redirect('internships:applicant_dashboard')


def _fee_sentence(fees: list[str]) -> str:
    """The application fees of the positions that are open today, in one sentence."""
    if not fees:
        return 'Each position shows its application fee before you apply.'
    if fees == ['no fee']:
        return 'Applying for the positions that are open now is free.'
    if len(fees) == 1:
        return f'The application fee is {fees[0]}.'
    return f'The application fee depends on the position: {", ".join(fees[:-1])} or {fees[-1]}.'


def internship_home_view(request):
    featured_opportunities = (
        InternshipOpportunity.objects.public()
        .select_related('department', 'program')
        .order_by('-created_at')[:6]
    )
    stats = {
        'open_opportunities': InternshipOpportunity.objects.public().count(),
        'departments': Department.objects.public().count(),
        'active_interns': InternshipEnrollment.objects.filter(
            status__in=[InternshipEnrollment.Status.ONBOARDING, InternshipEnrollment.Status.ACTIVE]
        ).count(),
        'certificates_issued': IssuedCertificate.objects.filter(status=IssuedCertificate.Status.VALID).count(),
    }
    fees = open_position_fees()
    faqs = [
        (
            'What is the internship application fee?',
            f'{_fee_sentence(fees)} The fee helps to pay for screening and interviews. You pay it when you send an '
            'application, and our recruiters receive the application once it is settled. It is not refunded when you '
            'are not chosen. We refund it when Multition cancels the position. If you cannot pay, ask us for a waiver '
            'before you pay.',
        ),
        (
            'Which kinds of internship are there?',
            'Three. A time-based internship lasts a fixed number of weeks or months. A project-based one ends when your work is approved. A hybrid one has both a length and work to hand in.',
        ),
        (
            'Do I need a separate account after I am accepted?',
            'No. You keep the same internship account, and your tasks and certificate appear in it.',
        ),
        (
            'How does somebody check my certificate?',
            'Each certificate has its own number and a QR code. Both lead to a page of this site that says if the certificate is real and still valid.',
        ),
    ]
    jsonld = safe_jsonld({
        '@context': 'https://schema.org',
        '@type': 'EducationalOccupationalProgram',
        'name': 'Multition Health Tech Internships',
        'provider': {'@type': 'Organization', 'name': 'Multition Health Tech'},
        'programType': 'Internship',
        'offers': [
            {'@type': 'Offer', 'price': price, 'priceCurrency': currency, 'description': 'Application processing fee'}
            for currency, price in (fee.split() for fee in fees if fee != 'no fee')
        ],
    })
    return render(
        request,
        'internships/public_home.html',
        {
            'featured_opportunities': attach_position_fees(featured_opportunities),
            'fee_sentence': _fee_sentence(fees),
            'stats': stats,
            'faqs': faqs,
            'page_seo': {
                'title': 'Internship programme and open positions | Multition',
                'description': 'Paid and unpaid internships at Multition: see the open positions, how to apply and how to check a certificate.',
                'jsonld_blocks': [jsonld],
            },
        },
    )


def opportunities_list_view(request):
    qs = InternshipOpportunity.objects.listed().select_related('department', 'program__division')

    q = (request.GET.get('q') or '').strip()
    dept_id = (request.GET.get('department') or '').strip()
    category = (request.GET.get('category') or '').strip()
    specialization = (request.GET.get('specialization') or '').strip()
    location = (request.GET.get('location') or '').strip()
    arrangement = (request.GET.get('arrangement') or '').strip()
    status_filter = (request.GET.get('status') or '').strip()
    duration = (request.GET.get('duration') or '').strip()

    if q:
        qs = qs.filter(
            Q(title__icontains=q)
            | Q(description__icontains=q)
            | Q(required_skills__icontains=q)
            | Q(technical_specialization__icontains=q)
            | Q(reference_number__icontains=q)
        )
    if dept_id:
        qs = qs.filter(department_id=id_or_none(Department, dept_id))
    if category:
        qs = qs.filter(category=category)
    if specialization:
        qs = qs.filter(technical_specialization__icontains=specialization)
    if location:
        qs = qs.filter(location__icontains=location)
    if arrangement:
        qs = qs.filter(work_arrangement=arrangement)
    if status_filter:
        qs = qs.filter(status=status_filter)
    if duration:
        qs = qs.filter(duration_label__icontains=duration)

    # Open positions first. Without the key, two positions of the same second could change places between pages.
    is_open = When(status=InternshipOpportunity.Status.PUBLISHED, then=Value(0))
    qs = qs.order_by(Case(is_open, default=Value(1), output_field=IntegerField()), '-created_at', 'pk')
    page = Paginator(qs, POSITIONS_PER_PAGE).get_page(request.GET.get('page'))
    page.object_list = attach_position_fees(page.object_list)
    params = request.GET.copy()
    params.pop('page', None)

    return render(
        request,
        'internships/public_opportunities.html',
        {
            'opportunities': page.object_list,
            'page_obj': page,
            'list_url': request.path,
            'pagination_query': params.urlencode(),
            'is_filtered': any((q, dept_id, category, specialization, location, arrangement, status_filter, duration)),
            'departments': Department.objects.public(),
            'categories': InternshipCategory.choices,
            'arrangements': InternshipOpportunity.WorkArrangement.choices,
            'statuses': [
                (InternshipOpportunity.Status.PUBLISHED, 'Open'),
                (InternshipOpportunity.Status.PAUSED, 'Paused'),
                (InternshipOpportunity.Status.CLOSED, 'Closed'),
            ],
            'filters': {
                'q': q,
                'department': dept_id,
                'category': category,
                'specialization': specialization,
                'location': location,
                'arrangement': arrangement,
                'status': status_filter,
                'duration': duration,
            },
            'page_seo': {
                **list_page_seo(request, page, 'Find an internship | Multition'),
                'description': 'Internships at Multition: the tasks, the skills, the place, the length and how to apply.',
            },
        },
    )


def opportunity_detail_view(request, slug: str):
    opportunity = get_object_or_404(
        InternshipOpportunity.objects.select_related('department', 'program__division', 'assigned_recruitment_officer', 'default_supervisor'),
        slug=slug,
    )
    if not can_open_opportunity(request.user, opportunity):
        raise Http404('This opportunity is not available.')
    invite_code = (request.GET.get('code') or '').strip()
    invite_valid = True
    if opportunity.visibility == InternshipOpportunity.Visibility.INVITATION_ONLY:
        invite_valid = bool(
            (invite_code and opportunity.invitation_code and invite_code == opportunity.invitation_code)
            or (request.user.is_authenticated and is_ims_recruitment_officer(request.user))
        )

    # Only open, public opportunities are offered to search engines (Google for Jobs included).
    indexable = (
        opportunity.status == InternshipOpportunity.Status.PUBLISHED
        and opportunity.visibility == InternshipOpportunity.Visibility.PUBLIC
        and opportunity.is_in_public_division
    )
    request.robots = '' if indexable else 'noindex, follow'  # SeoHeadersMiddleware says the same in a header.
    jsonld_blocks = []
    if indexable:
        posting = {
            '@context': 'https://schema.org',
            '@type': 'JobPosting',
            'title': opportunity.title,
            'description': opportunity.description,
            'employmentType': 'INTERN',
            'hiringOrganization': {
                '@type': 'Organization',
                'name': 'Multition Health Tech',
                'sameAs': main_url(request, '/'),
            },
            'url': main_url(request, request.path),
            'directApply': True,
            'jobLocation': {
                '@type': 'Place',
                'address': {'@type': 'PostalAddress', 'addressLocality': 'Nairobi', 'addressCountry': 'KE'},
            },
        }
        division = opportunity.program.division if opportunity.program else None
        if division is not None and division.is_regulated:
            posting['industry'] = 'Health technology'
        if opportunity.department_id:
            posting['occupationalCategory'] = opportunity.department.name
        if opportunity.open_date:
            posting['datePosted'] = opportunity.open_date.isoformat()
        else:
            posting['datePosted'] = opportunity.created_at.date().isoformat()
        if opportunity.close_date:
            posting['validThrough'] = opportunity.close_date.isoformat()
        if 'remote' in (opportunity.location or '').lower():
            posting['jobLocationType'] = 'TELECOMMUTE'
            posting['applicantLocationRequirements'] = {'@type': 'Country', 'name': 'Kenya'}
        jsonld_blocks.append(safe_jsonld(posting))

    return render(
        request,
        'internships/public_opportunity_detail.html',
        {
            **division_frame(opportunity.program.division_id if opportunity.program_id else None),
            'opportunity': opportunity,
            'fee': position_fee(opportunity),
            'invite_valid': invite_valid,
            'invite_code': invite_code,
            'page_seo': {
                'title': page_title(opportunity.title, 'Internship at Multition', 'Internship', always=True),
                'description': summary(opportunity.description),
                'jsonld_blocks': jsonld_blocks,
                'robots': request.robots,
            },
        },
    )


def verify_certificate_lookup_view(request):
    cert_num = clean_number(request.GET.get('certificate_number'))
    if cert_num:
        return redirect(check_page(cert_num, 'internships:verify_certificate_detail'))
    return render(
        request,
        'internships/public_verify_certificate.html',
        {
            'certificate': None,
            'queried_number': '',
            'page_seo': {
                'title': 'Verify Internship Certificate | Multition',
                'description': 'Type the number of a Multition internship certificate to see if it is real and still valid.',
            },
        },
    )


def verify_certificate_detail_view(request, certificate_number: str):
    if refused := refuse_too_many(request):
        return refused

    queried = clean_number(certificate_number)
    cert = (
        IssuedCertificate.objects.select_related('enrollment', 'template')
        .filter(certificate_number__iexact=queried)
        .first()
    )
    result_status = cert.status if cert else 'not_found'
    CertificateVerificationLog.objects.create(
        certificate=cert,
        queried_number=queried[:64],
        result_status=result_status,
        ip_address=get_client_ip(request),
    )

    request.robots = 'noindex, nofollow'  # It names a person. Only who has the number should find it.
    return render(
        request,
        'internships/public_verify_certificate.html',
        {
            'certificate': cert,
            'queried_number': queried,
            'page_seo': {
                'title': f'Certificate Verification: {queried} | Multition',
                'robots': request.robots,
                'description': f'Official online verification record for Multition Health Tech certificate {queried}.',
            },
        },
    )


def applicant_register_view(request):
    if request.user.is_authenticated:
        return _smart_portal_redirect(request.user)

    allowed, retry_after = check_rate_limit(request, scope='ims_register', limit=15, window_seconds=900)
    if request.method == 'POST' and not allowed:
        return rate_limit_exceeded_response('Registration rate limit reached. Please try again shortly.', retry_after)

    if request.method == 'POST':
        form = ApplicantRegistrationForm(request.POST)
        if form.is_valid():
            user = User.objects.create_user(
                email=form.cleaned_data['email'],
                password=form.cleaned_data['password1'],
                full_name=form.cleaned_data['full_name'],
                email_verified=False,
                portal=INTERNSHIPS,
            )
            InternshipProfile.objects.create(
                user=user,
                phone=form.cleaned_data.get('phone', ''),
                country=form.cleaned_data.get('country', ''),
                institution=form.cleaned_data.get('institution', ''),
            )
            login(request, user)
            log_audit_event(
                action='internships.applicant.registered',
                resource_type='user',
                resource_id=str(user.pk),
                actor=user,
                request=request,
            )
            next_url = safe_next(request, request.POST.get('next') or request.GET.get('next') or '')
            send_verification_email(
                user,
                request,
                next_url=next_url or '/internships/portal/applicant/',
                force=True,
            )
            messages.success(
                request,
                f'Account created. We sent a confirmation link to {user.email}: confirm it before submitting an application.',
            )
            return redirect(next_url or 'internships:applicant_dashboard')
    else:
        form = ApplicantRegistrationForm()

    return render(
        request,
        'internships/auth_register.html',
        {'form': form, 'next': request.GET.get('next', '')},
    )


def finish_ims_login(request, user, next_url):
    get_or_create_ims_profile(user)
    next_url = safe_next(request, next_url)
    return redirect(next_url) if next_url else _smart_portal_redirect(user)


def ims_login_mfa_view(request):
    return second_step(request, login_page='internships:login', finish=finish_ims_login)


def ims_login_view(request):
    if request.user.is_authenticated:
        return _smart_portal_redirect(request.user)

    next_url = request.POST.get('next') or request.GET.get('next') or ''
    if request.method == 'POST':
        email = typed_email(request)
        if not may_try_password(request, email):
            return rate_limit_exceeded_response(LOCKED_MESSAGE, settings.LOGIN_LOCKOUT_SECONDS)
        form = IMSLoginForm(request, request.POST)
        if form.is_valid():
            password_accepted(request)
            user = form.get_user()
            if user.has_totp_enrolled:
                return start_second_step(request, user, next_url, 'internships:login_mfa')
            login(request, user)
            return remember_device(request, finish_ims_login(request, user, next_url), user)
        password_refused(request, email)
    else:
        form = IMSLoginForm(request)

    return render(
        request,
        'internships/auth_login.html',
        {'form': form, 'next': next_url},
    )


def ims_logout_view(request):
    # Sign-out only happens on a CSRF-protected POST, so another site cannot sign people out with a plain link.
    if request.method == 'POST':
        logout(request)
        messages.info(request, 'You have signed out of the Multition Internship Portal.')
    return redirect('internships:home')


@csrf_exempt
@require_POST
def application_fee_webhook_view(request):
    """HMAC-SHA256 signed repeat-safe payment webhook for internship application fees."""
    sig = request.META.get('HTTP_X_IMS_SIGNATURE', '')
    res = verify_and_record_application_fee_webhook(request.body, sig)
    return JsonResponse(res, status=res.get('status_code', 400))
